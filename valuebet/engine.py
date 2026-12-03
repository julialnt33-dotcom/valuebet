"""Moteur d'évaluation : probabilité estimée, cote juste, value, confiance, arguments chiffrés.

Probabilité estimée = mélange pondéré de deux sources indépendantes :
  - « marché sharp » : cotes Pinnacle débarrassées de leur marge (méthode power) ;
  - « modèle » : Dixon-Coles entraîné sur l'historique de la compétition.
Le poids du sharp (WEIGHT_SHARP, 0,75 par défaut) est recalibré par le module d'apprentissage
selon la log loss réellement mesurée sur des matchs joués après chaque prédiction.

Les arguments affichés sont construits uniquement à partir des nombres calculés ici : aucun texte
n'est inventé par un modèle de langage.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from .config import LEAGUES, book_name, settings
from .markets import LABELS, SelKey, complement_group, fair_odds_from_matrix
from .models.dixon_coles import DixonColes
from .models.margin import fair_probs, overround
from .staking import kelly_fraction, log_growth

CONF_WEIGHT = {"élevée": 1.0, "moyenne": 0.7, "faible": 0.3}


@dataclass
class Candidate:
    event_id: str
    league: str
    home: str
    away: str
    commence_time: datetime
    key: SelKey
    odds: float
    odds_fetched_at: datetime
    odds_initial: float | None
    prob: float
    prob_model: float | None
    prob_sharp: float | None
    prob_book_raw: float
    prob_book_norm: float | None
    book_margin: float | None
    fair_odds: float
    value: float
    value_low: float
    score: float
    confidence: str
    confidence_points: int
    data_quality: str
    n_matches: int
    exploitable: bool
    reasons_excluded: list[str]
    arguments: list[str]
    lam_mu: tuple[float, float] | None = None
    rank_errors: int | None = None
    rank_value: int | None = None
    stake: float = 0.0
    recommended: bool = False
    prob_consensus: float | None = None
    n_consensus_books: int = 0
    reference: str = "aucune"
    decision: str = ""
    bookmaker: str = "betclic_fr"
    other_books: dict = field(default_factory=dict)   # {bookmaker: cote} pour la même sélection
    best_price: bool = True                           # meilleure cote parmi les bookmakers cibles
    stake_pct: float = 0.0
    extra: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return self.key.label(self.home, self.away)

    @property
    def book_label(self) -> str:
        return book_name(self.bookmaker)

    @property
    def market_label(self) -> str:
        return LABELS.get(self.key.market, self.key.market)

    @property
    def risk(self) -> str:
        if self.prob >= 0.55 and self.confidence == "élevée":
            return "faible"
        if self.prob < 0.30 or self.confidence == "faible" or self.odds > 4:
            return "élevé"
        return "modéré"


def _group_fair(book: dict[SelKey, tuple[float, datetime]], key: SelKey) -> tuple[float | None, float | None]:
    """Probabilité corrigée de la marge pour `key` et marge du marché, si toutes les issues sont cotées."""
    group = complement_group(key)
    if len(group) < 2 or any(g not in book for g in group):
        return None, None
    prices = [book[g][0] for g in group]
    try:
        probs = fair_probs(prices, "power")
    except ValueError:
        return None, None
    return probs[group.index(key)], overround(prices)


def _derived_from_h2h(book: dict[SelKey, tuple[float, datetime]], key: SelKey) -> float | None:
    """Double chance et Draw No Bet déduits du 1N2 sans marge (quand le bookmaker ne cote pas ces marchés)."""
    if key.market not in ("dc", "dnb"):
        return None
    p, _ = None, None
    trio = [SelKey("h2h", s) for s in ("home", "draw", "away")]
    if any(t not in book for t in trio):
        return None
    try:
        ph, pd_, pa = fair_probs([book[t][0] for t in trio], "power")
    except ValueError:
        return None
    if key.market == "dnb":
        return (ph if key.selection == "home" else pa) / (ph + pa)
    return {"1X": ph + pd_, "X2": pd_ + pa, "12": ph + pa}[key.selection]


def _pct(x: float | None) -> str:
    return "n/d" if x is None else f"{x * 100:.1f} %".replace(".", ",")


def _n(x: float, d: int = 2) -> str:
    return f"{x:.{d}f}".replace(".", ",")


def evaluate_event(event: dict, model: DixonColes | None, model_teams: tuple[str, str] | None,
                   now: datetime, weight_sharp: float | None = None, league_penalty: int = 0) -> list[Candidate]:
    """event : id, league, home, away, commence_time, books={bookmaker: {SelKey: (cote, fetched_at)}},
    initial={SelKey: première cote Betclic}."""
    ws = settings.weight_sharp if weight_sharp is None else weight_sharp
    sharp = event["books"].get(settings.sharp_book, {})
    kickoff = event["commence_time"]
    tier = LEAGUES.get(event["league"], {}).get("tier", 2)

    matrix, lam_mu, n_h, n_a = None, None, 0, 0
    if model is not None and model_teams is not None:
        mh, ma = model_teams
        matrix = model.score_matrix(mh, ma)
        lam_mu = model.rates(mh, ma)
        n_h, n_a = model.n_matches.get(mh, 0), model.n_matches.get(ma, 0)
    n_min = min(n_h, n_a) if matrix is not None else 0

    out = []
    targets = [b for b in settings.target_books if event["books"].get(b)]
    french = settings.comparison_books()
    for book in targets:
        out += _evaluate_book(event, book, sharp, french, matrix, lam_mu, n_h, n_a, n_min, model, tier, ws,
                              league_penalty, kickoff, now)
    # Comparaison entre bookmakers : chaque ligne connaît les cotes des autres et sait si elle est la meilleure
    by_sel: dict = {}
    for c in out:
        by_sel.setdefault(c.key, []).append(c)
    for group in by_sel.values():
        best = max(c.odds for c in group)
        for c in group:
            c.other_books = {o.bookmaker: o.odds for o in group if o is not c}
            c.best_price = c.odds >= best - 1e-9
    return out


def _evaluate_book(event, book, sharp, french, matrix, lam_mu, n_h, n_a, n_min, model, tier, ws,
                   league_penalty, kickoff, now) -> list[Candidate]:
    target = event["books"].get(book, {})
    others = [b for k, b in event["books"].items() if k in french and k != book]
    bname = book_name(book)
    out = []
    for key, (price, fetched) in target.items():
        reasons = []
        p_sharp, sharp_margin = _group_fair(sharp, key) if sharp else (None, None)
        if p_sharp is None and sharp:
            p_sharp = _derived_from_h2h(sharp, key)
        p_book_norm, book_margin = _group_fair(target, key)
        cons = [p for p in (_group_fair(b, key)[0] for b in others) if p is not None]
        p_cons = sum(cons) / len(cons) if cons else None
        reference = "Pinnacle" if p_sharp is not None else "aucune"
        if p_sharp is None and p_cons is not None and len(cons) >= 2:
            # Secours : consensus des autres bookmakers français, moins fiable que Pinnacle
            p_sharp, reference = p_cons, f"consensus de {len(cons)} bookmakers"
        p_model = None
        if matrix is not None:
            fo = fair_odds_from_matrix(key, matrix)
            p_model = 1.0 / fo if np.isfinite(fo) else None

        if p_sharp is None and p_model is None:
            continue  # aucune estimation indépendante : on ne produit rien plutôt que d'inventer
        if p_sharp is not None and p_model is not None:
            prob = ws * p_sharp + (1 - ws) * p_model
            gap = abs(p_sharp - p_model)
        else:
            prob = p_sharp if p_sharp is not None else p_model
            gap = None

        # ----------------------------------------------------------- confiance
        pts = 0
        pts += (40 if reference == "Pinnacle" else 25) if p_sharp is not None else 0
        pts += 15 if p_model is not None else 0
        if gap is not None:
            pts += 20 if gap < 0.03 else 10 if gap < 0.06 else -15
        pts += 10 if n_min >= 30 else 5 if n_min >= settings.min_team_matches else 0
        pts += 10 if tier == 1 else 0
        pts -= 10 if price > 6 else 0
        age_min = (now - fetched).total_seconds() / 60
        pts -= 10 if age_min > settings.max_odds_age_min / 2 else 0
        pts -= 15 if (book_margin is not None and book_margin < 0) else 0  # incohérence interne du bookmaker
        pts -= league_penalty  # appris : compétition où les recommandations passées ont perdu contre la clôture
        conf = "élevée" if pts >= 75 else "moyenne" if pts >= 50 else "faible"
        value = prob * price - 1
        if p_sharp is None and value > 0.15:
            conf = "faible"  # grosse value vue par le seul modèle : très souvent une erreur du modèle
        if p_sharp is None and conf == "élevée":
            conf = "moyenne"

        # Incertitude : écart-type approximatif de la probabilité estimée
        sigma = (0.015 if p_sharp is not None else 0.045) + (gap / 2 if gap else 0) + (0.01 if n_min < 15 else 0)
        sigma *= np.sqrt(max(prob * (1 - prob), 0.05) / 0.25)
        value_low = (prob - sigma) * price - 1

        # ----------------------------------------------------- exploitabilité
        if kickoff <= now:
            reasons.append("match commencé")
        if age_min > settings.max_odds_age_min:
            reasons.append(f"cote non vérifiée depuis {int(age_min)} min")
        exploitable = not reasons

        dq_pts = (2 if p_sharp is not None else 0) + (1 if n_min >= settings.min_team_matches else 0) + \
                 (1 if n_min >= 30 else 0) + (1 if tier == 1 else 0)
        dq = "bonne" if dq_pts >= 4 else "moyenne" if dq_pts >= 2 else "faible"

        # Score de classement « meilleur compromis » : croissance log. espérée de la bankroll
        # avec une probabilité prudente (prob − sigma) et un quart de Kelly, pondérée par la confiance
        p_low = max(0.0, prob - sigma)
        f = kelly_fraction(p_low, price) * 0.25
        score = log_growth(p_low, price, f) * 1000 * CONF_WEIGHT[conf]
        if score <= 0:
            # Pas d'avantage prudent : on garde un classement utile (rapport probabilité / cote,
            # pénalisé par l'incertitude) mais toujours négatif, donc derrière toute vraie opportunité
            score = min(-1e-6, value_low * (0.5 + prob) * 100 * CONF_WEIGHT[conf])

        # ------------------------------------------------------------ arguments
        args = []
        if reference == "Pinnacle":
            args.append(f"Pinnacle (marché de référence) sans sa marge de {_pct(sharp_margin)} : "
                        f"{_pct(p_sharp)}, soit une cote juste de {_n(1 / p_sharp)}")
        elif p_sharp is not None:
            args.append(f"Pinnacle indisponible : référence = {reference} sans marge, {_pct(p_sharp)}")
        if p_cons is not None and reference == "Pinnacle":
            args.append(f"Autres bookmakers français ({len(cons)}) sans leur marge : {_pct(p_cons)} en moyenne")
        if p_model is not None and lam_mu:
            args.append(f"Modèle Dixon-Coles : {_pct(p_model)} (buts attendus {_n(lam_mu[0])} pour "
                        f"{event['home']} contre {_n(lam_mu[1])} pour {event['away']})")
            args.append(f"Historique utilisé : {n_h} matchs pour {event['home']}, {n_a} pour {event['away']}")
        elif model is None:
            args.append("Pas de modèle statistique pour cette compétition : estimation fondée sur le marché seul")
        else:
            args.append("Équipes non reconnues dans l'historique : modèle non utilisé")
        if league_penalty:
            args.append(f"Compétition pénalisée de {league_penalty} points de confiance : les recommandations "
                        "passées y ont perdu contre la cote de clôture")
        if gap is not None:
            args.append(f"Écart entre modèle et marché de référence : {gap * 100:.1f} points".replace(".", ","))
        args.append(f"{bname} {_n(price)} : probabilité implicite brute {_pct(1 / price)}"
                    + (f", corrigée de la marge {_pct(p_book_norm)} (marge du marché {_pct(book_margin)})"
                       if p_book_norm is not None else ""))
        args.append(f"Probabilité retenue {_pct(prob)} → cote juste {_n(1 / prob)}, value {value * 100:+.1f} %"
                    .replace(".", ","))
        if book_margin is not None and book_margin < 0:
            args.append(f"Alerte cohérence : la somme des probabilités {bname} de ce marché est inférieure à 100 %. "
                        f"Erreur de cotation probable ou cote obsolète : vérifier sur {bname} avant tout pari")

        out.append(Candidate(
            event_id=event["id"], league=event["league"], home=event["home"], away=event["away"],
            commence_time=kickoff, key=key, odds=price, odds_fetched_at=fetched,
            odds_initial=event.get("initial", {}).get(book, {}).get(key), prob=prob, prob_model=p_model, prob_sharp=p_sharp,
            prob_book_raw=1 / price, prob_book_norm=p_book_norm, book_margin=book_margin, fair_odds=1 / prob,
            value=value, value_low=value_low, score=score, confidence=conf, confidence_points=pts,
            data_quality=dq, n_matches=n_h + n_a, exploitable=exploitable, reasons_excluded=reasons,
            arguments=args, lam_mu=lam_mu, prob_consensus=p_cons, n_consensus_books=len(cons),
            reference=reference, bookmaker=book))
    return out
