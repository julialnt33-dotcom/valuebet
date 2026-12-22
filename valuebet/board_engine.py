"""Moteur « tous les paris » : les deux volets du site et la page « À jouer ».

Volet 1 — Meilleures cotes (statistiques) : la meilleure cote parmi Betclic / Winamax / Unibet comparée à la
  probabilité estimée par les statistiques : Pinnacle sans marge (référence la plus précise du marché) mélangé
  au modèle de buts Dixon-Coles quand le pari se calcule à partir du score.
Volet 2 — Erreurs des bookmakers : chaque cote d'un bookmaker comparée au reste du marché (les autres
  bookmakers sans leur marge, Pinnacle compté double). Une cote nettement au-dessus de TOUS les autres
  (+30 % ou plus) est signalée « cote boostée probable » : c'est presque toujours une cote trop haute.
À jouer — les paris des deux volets qui gardent un avantage net une fois l'incertitude retirée, avec une mise
  en % de bankroll (Kelly fractionné : plus l'avantage est grand et sûr, plus la mise est haute, plafonnée).
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median

import numpy as np

from .boards import EXCLUSIVE, PLAYER_MARKETS, Quote

TARGETS = {"betclic": "Betclic", "winamax": "Winamax", "unibet-fr": "Unibet"}
SHARP = "ps3838"
NAMES = {**TARGETS, SHARP: "Pinnacle", "pmu": "PMU"}
# Marge supposée quand elle ne peut pas être mesurée (paris non exclusifs : buteurs, scores exacts…)
ASSUMED_MARGIN = {"player": 0.18, "score": 0.15, "other": 0.08}
BOOST_RATIO = 1.30          # +30 % au-dessus de la meilleure cote des autres bookmakers
MAX_ODDS_ERRORS = 20        # au-delà, les bookmakers fixent des cotes de principe (scores fantaisistes…)
MAX_DISPERSION = 1.30       # les autres bookmakers doivent s'accorder (cote max / cote min) pour servir de référence
BIAS_MAX = 1.12            # écart habituel toléré entre un bookmaker et les autres sur un type de pari
PER_MATCH = 3               # « À jouer » : paris au plus par match (2 jusqu'au 22 décembre 2026, demande de l'utilisateur)
MAX_AGE_H = 8               # au-delà, une cote n'est plus présentée comme jouable
SAME_TIME_H = 2             # pour comparer deux bookmakers, leurs cotes doivent avoir été relevées à < 2 h d'écart


@dataclass
class Bet:
    event: str
    match: str
    league: str
    start: str
    market: str
    label: str
    book: str
    odds: float
    prob: float                     # probabilité retenue
    fair_odds: float
    value: float                    # prob × cote − 1
    value_low: float                # même calcul avec la probabilité basse (incertitude retirée)
    confidence: str
    sources: dict = field(default_factory=dict)   # {pinnacle, modèle, marché} → probabilités
    others: dict = field(default_factory=dict)    # cotes des autres bookmakers
    above_market: float = 0.0       # cote / meilleure cote des autres − 1
    market_edge: float = 0.0        # cote × probabilité du reste du marché − 1
    boost: bool = False
    kind: str = ""                  # "stats" ou "marché"
    om_edge: float | None = None    # cote × probabilité d'OddsMaker − 1 (vérification indépendante des erreurs)
    stake_pct: float = 0.0
    why: list = field(default_factory=list)
    fetched_at: str = ""
    period: str = "FULL_TIME"
    line: str = ""
    outcome: str = ""
    cat: str = ""                   # type de pari pour l'apprentissage (source · famille)
    trust: float = 1.0              # multiplicateur de mise appris (×0,5 à ×1,5)
    prob_raw: float = 0.0           # probabilité avant la correction apprise
    margin: float | None = None     # marge du bookmaker sur ce pari (somme des 1/cote des issues − 1)
    open_odds: float | None = None  # première cote vue chez ce bookmaker
    pin_open: float | None = None   # probabilité Pinnacle à la première cote vue
    pin_move: float | None = None   # évolution de la probabilité Pinnacle depuis (points de %)
    liquidity: str = ""             # type de marché et de championnat (efficience)
    interest: float = 0.0           # indice d'intérêt 0-100 (le plus intéressant du jour = 100)

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["book_name"] = NAMES.get(self.book, self.book)
        d["others"] = {NAMES.get(b, b): o for b, o in sorted(self.others.items(), key=lambda kv: -kv[1])}
        return d


def _family(market: str, outcome: str) -> str:
    if market in PLAYER_MARKETS:
        return "player"
    if market in ("CORRECT_SCORE", "EXACT_TOTAL_GOALS", "HOME_EXACT_GOALS", "AWAY_EXACT_GOALS", "WINNING_MARGIN",
                  "HALF_TIME_FULL_TIME", "RESULT_OVER_UNDER", "RESULT_BOTH_TEAMS_TO_SCORE"):
        return "score"
    return "other"


_NV_CACHE: list = [None, None]


def _power_k(inv: list[float]) -> float:
    """Exposant k tel que Σ inv_i^k = 1 (méthode « power »), par Newton : 4 à 6 itérations au lieu de 40."""
    k = 1.0
    for _ in range(30):
        pw = [x ** k for x in inv]
        f = sum(pw) - 1
        if abs(f) < 1e-12:
            break
        d = sum(p * math.log(x) for p, x in zip(pw, inv))
        if d >= 0:
            break
        k_new = min(3.0, max(1.0, k - f / d))
        if abs(k_new - k) < 1e-12:
            break
        k = k_new
    return k


def no_vig(quotes: list[Quote]) -> dict[tuple, dict[str, float]]:
    """Probabilités sans marge, par bookmaker, pour les marchés exclusifs complets.
    Le résultat est gardé pour la même liste de cotes : un passage l'utilise plusieurs fois (calcul, suivi)."""
    if _NV_CACHE[0] is quotes:
        return _NV_CACHE[1]
    groups = defaultdict(list)
    for q in quotes:
        if q.market in EXCLUSIVE:
            groups[q.group].append(q)
    out: dict[tuple, dict[str, float]] = defaultdict(dict)
    for g, qs in groups.items():
        if len(qs) < 2:
            continue
        inv = [1 / q.odds for q in qs]
        s = sum(inv)
        if not 1.0 <= s <= 1.4:            # marché incomplet ou incohérent : pas de retrait de marge
            continue
        # méthode « power » : p_i = (1/cote_i)^k avec Σ p_i = 1. Elle retire plus de marge aux grosses cotes,
        # comme le font les bookmakers (biais favori / outsider), là où la division simple les surestime.
        k = _power_k(inv)
        for q, x in zip(qs, inv):
            out[q.sel][q.book] = x ** k
    _NV_CACHE[0], _NV_CACHE[1] = quotes, out
    return out


OM_ERROR_TOL = 0.08     # une « erreur » que nos cotes jugent au moins 8 % sous leur prix juste est écartée (sans Pinnacle)


# ------------------------------------------------------------------ modèle de buts
def model_prob(market: str, period: str, line: str, outcome: str, m: np.ndarray) -> float | None:
    """Probabilité d'une issue à partir de la matrice des scores (temps réglementaire uniquement)."""
    if period != "FULL_TIME" or m is None:
        return None
    n = m.shape[0]
    i, j = np.indices(m.shape)
    tot = i + j
    ph, pd, pa = m[i > j].sum(), m[i == j].sum(), m[i < j].sum()
    L = float(line) if line not in ("", None) else None
    half = L is not None and abs(L * 2 - round(L * 2)) < 1e-9 and round(L * 2) % 2 == 1
    if market == "MATCH_RESULT":
        return {"HOME": ph, "DRAW": pd, "AWAY": pa}.get(outcome)
    if market == "DOUBLE_CHANCE":
        return {"HOME_DRAW": ph + pd, "DRAW_AWAY": pd + pa, "HOME_AWAY": ph + pa}.get(outcome)
    if market == "DRAW_NO_BET" and ph + pa > 0:
        return {"HOME": ph / (ph + pa), "AWAY": pa / (ph + pa)}.get(outcome)
    if market == "BOTH_TEAMS_TO_SCORE":
        y = m[(i >= 1) & (j >= 1)].sum()
        return {"YES": y, "NO": 1 - y}.get(outcome)
    if market in ("OVER_UNDER", "HOME_OVER_UNDER", "AWAY_OVER_UNDER") and half:
        g = tot if market == "OVER_UNDER" else (i if market == "HOME_OVER_UNDER" else j)
        over = m[g > L].sum()
        return {"OVER": over, "UNDER": 1 - over}.get(outcome)
    if market == "HOME_CLEAN_SHEET":
        p = m[j == 0].sum()
        return {"YES": p, "NO": 1 - p}.get(outcome)
    if market == "AWAY_CLEAN_SHEET":
        p = m[i == 0].sum()
        return {"YES": p, "NO": 1 - p}.get(outcome)
    if market == "HOME_WIN_TO_NIL":
        p = m[(i > j) & (j == 0)].sum()
        return {"YES": p, "NO": 1 - p}.get(outcome)
    if market == "AWAY_WIN_TO_NIL":
        p = m[(j > i) & (i == 0)].sum()
        return {"YES": p, "NO": 1 - p}.get(outcome)
    if market == "CORRECT_SCORE" and outcome.startswith("s:"):
        h, a = (int(x) for x in outcome[2:].split("-"))
        return float(m[h, a]) if h < n and a < n else None
    if market in ("EXACT_TOTAL_GOALS", "HOME_EXACT_GOALS", "AWAY_EXACT_GOALS") and outcome.startswith("n:"):
        txt = outcome[2:]
        k = re.search(r"\d+", txt)
        if not k:
            return None
        k = int(k.group())
        g = tot if market == "EXACT_TOTAL_GOALS" else (i if market == "HOME_EXACT_GOALS" else j)
        return float(m[g >= k].sum()) if ("plus" in txt or "+" in txt or " ou " in txt) else float(m[g == k].sum())
    if market in ("RESULT_OVER_UNDER",) and outcome.startswith("rt:"):
        res, side, ln = outcome[3:].split("|")
        L2 = float(ln) if ln else None
        if L2 is None or round(L2 * 2) % 2 != 1:
            return None
        rmask = {"HOME": i > j, "DRAW": i == j, "AWAY": i < j}.get(res)
        tmask = tot > L2 if side == "OVER" else tot < L2
        return float(m[rmask & tmask].sum()) if rmask is not None else None
    if market == "RESULT_BOTH_TEAMS_TO_SCORE" and outcome.startswith("rb:"):
        res, b = outcome[3:].split("|")
        rmask = {"HOME": i > j, "DRAW": i == j, "AWAY": i < j}.get(res)
        y = (i >= 1) & (j >= 1)
        bmask = y if b in ("True", "true", "YES") else ~y
        return float(m[rmask & bmask].sum()) if rmask is not None else None
    return None


def _oclass(outcome: str) -> str:
    """Classe d'issue pour mesurer les écarts habituels : OUI / NON / 1 / N / 2… ; joueurs et scores regroupés."""
    return outcome.split(":")[0] if ":" in outcome else outcome


def market_bias(by_sel: dict) -> dict[tuple, float]:
    """Écart HABITUEL (médiane sur tous les matchs) entre la cote d'un bookmaker et celle des autres, par type
    de pari et type d'issue. Un écart systématique (ex. ×2 sur tous les matchs) signale un pari défini
    autrement chez ce bookmaker, pas une erreur ponctuelle."""
    ratios = defaultdict(list)
    for sel, books in by_sel.items():
        for book, q in books.items():
            if book not in TARGETS or q.odds > MAX_ODDS_ERRORS:
                continue
            oth = [o.odds for b, o in books.items() if b != book and b in TARGETS]
            if oth:
                ratios[(book, sel[1], sel[2], _oclass(sel[4]))].append(q.odds / median(oth))
    return {k: median(v) for k, v in ratios.items() if len(v) >= 4}


def _bucket(odds: float) -> int:
    """Niveau de cote : les écarts habituels entre bookmakers ne sont pas les mêmes sur un favori et un outsider
    (ex. Winamax paie souvent bien mieux les buteurs improbables, défenseurs compris)."""
    return 0 if odds < 2 else 1 if odds < 3.5 else 2 if odds < 7 else 3


def market_noise(by_sel: dict) -> tuple[dict, dict]:
    """Dispersion habituelle des cotes entre bookmakers.

    Renvoie ({(book, marché, période, issue): (médiane, écart)}, {(marché, période, issue): écart}) en log des
    rapports « cote du bookmaker / médiane des autres ». Sur un pari où les bookmakers divergent toujours
    beaucoup (ex. « gagne sans encaisser »), un écart de +40 % est banal ; sur le 1N2, il est exceptionnel."""
    per_book, per_mkt = defaultdict(list), defaultdict(list)
    for sel, books in by_sel.items():
        for book, q in books.items():
            if book not in TARGETS or q.odds > MAX_ODDS_ERRORS:
                continue
            oth = [o.odds for b, o in books.items() if b != book and b in TARGETS]
            if oth:
                x, bk = math.log(q.odds / median(oth)), _bucket(median(oth))
                per_book[(book, sel[1], sel[2], _oclass(sel[4]), bk)].append(x)
                per_mkt[(sel[1], sel[2], _oclass(sel[4]), bk)].append(x)

    def mad(v):
        m = median(v)
        return m, 1.4826 * median(abs(x - m) for x in v)
    return ({k: mad(v) for k, v in per_book.items() if len(v) >= 6},
            {k: mad(v)[1] for k, v in per_mkt.items() if len(v) >= 8})


# ------------------------------------------------------------------ calcul principal
def _kelly(p: float, o: float, frac: float) -> float:
    return max(0.0, (p * o - 1) / (o - 1)) * frac if o > 1 else 0.0


def evaluate(quotes: list[Quote], events: dict, matrices: dict, now: datetime, cfg: dict) -> dict:
    """Renvoie {'stats': [...], 'errors': [...], 'play': [...]} (listes de Bet triées)."""
    w_sharp, w_model, w_cons = cfg.get("w_sharp", 0.6), cfg.get("w_model", 0.15), cfg.get("w_cons", 0.25)
    latest: dict[tuple, Quote] = {}
    for q in quotes:
        k = q.sel + (q.book,)
        if k not in latest or q.fetched_at > latest[k].fetched_at:
            latest[k] = q
    quotes = list(latest.values())
    nv = no_vig(quotes)
    by_sel = defaultdict(dict)
    for q in quotes:
        by_sel[q.sel][q.book] = q

    bias = market_bias(by_sel)
    noise_book, noise_mkt = market_noise(by_sel)
    overround, n_out = defaultdict(float), defaultdict(int)   # marge de chaque bookmaker, pari par pari (principe 3)
    for q in quotes:
        if q.market not in PLAYER_MARKETS:
            overround[q.group] += 1 / q.odds
            n_out[q.group] += 1
    opening = cfg.get("open") or {}                  # premières cotes vues (principe 6)
    # prix Pinnacle sans marge par match, et distribution des scores reconstruite (implied.py)
    sharp_ev = defaultdict(dict)
    for sel, books in nv.items():
        if SHARP in books:
            sharp_ev[sel[0]][sel[1:]] = books[SHARP]
    sharp_err = {}                                   # matchs suivis par la bourse (`bourse.blend`) : imprécision de son 1N2
    for q in quotes:
        if q.book == SHARP and q.err and q.market == "MATCH_RESULT":
            sharp_err[q.event] = max(q.err, sharp_err.get(q.event, 0.0))
    imps = cfg.get("implied") or {}
    stats, errors = [], []
    for sel, books in by_sel.items():
        ev = events.get(sel[0])
        if not ev or ev["start"] <= now:
            continue
        match = f"{ev['home']} – {ev['away']}"
        fam = _family(sel[1], sel[4])
        sharp_q = books.get(SHARP)
        p_sharp = nv.get(sel, {}).get(SHARP)
        p_der = None
        if p_sharp is None and sharp_ev.get(sel[0]):
            from .implied import derived
            p_der = derived(imps.get(sel[0]), sharp_ev[sel[0]], *sel[1:])
        mobj, w_om = matrices.get(sel[0]), None
        if mobj is not None and hasattr(mobj, "prob"):
            # OddsMaker : toutes les mi-temps, handicaps, écarts, tirs… corrigé et pondéré par son propre bilan
            p_model = mobj.prob(sel[1], sel[2], sel[3], sel[4], ev["home"], ev["away"])
            if cfg.get("om") is not None:
                p_model, w_om = cfg["om"].adjust(sel[1], sel[2], p_model)
        else:
            p_model = model_prob(sel[1], sel[2], sel[3], sel[4], mobj)
        for book, q in books.items():
            if book not in TARGETS:
                continue
            if abs(math.log(bias.get((book, sel[1], sel[2], _oclass(sel[4])), 1.0))) > math.log(BIAS_MAX):
                continue        # ce bookmaker ne définit pas ce pari comme les autres : comparaison impossible
            age_h = (now - datetime.fromisoformat(q.fetched_at)).total_seconds() / 3600
            if age_h > MAX_AGE_H:
                continue
            fresh_others = {b: o for b, o in books.items() if b != book and
                            abs((datetime.fromisoformat(o.fetched_at) - datetime.fromisoformat(q.fetched_at)).total_seconds()) <= SAME_TIME_H * 3600}
            # référence « marché » sans ce bookmaker : no-vig des autres (Pinnacle compte double)
            pts, wts = [], []
            for b, o in fresh_others.items():
                pnv = nv.get(sel, {}).get(b)
                if pnv is not None:
                    pts.append(pnv)
                    wts.append(2.0 if b == SHARP else 1.0)
            p_cons = sum(p * w for p, w in zip(pts, wts)) / sum(wts) if pts else None
            n_ref = len(pts)
            if p_cons is None and len(fresh_others) >= 2:
                raw = median(1 / o.odds for o in fresh_others.values())
                p_cons, n_ref = raw * (1 - ASSUMED_MARGIN[fam]), len(fresh_others)
            others = {b: o.odds for b, o in fresh_others.items()}
            if len(others) >= 2 and max(others.values()) / min(others.values()) > MAX_DISPERSION * (1.1 if fam == "player" else 1.0):
                # les autres ne décrivent pas le même pari (libellés différents) ou ne s'accordent pas : pas de référence fiable
                p_cons, n_ref = None, 0
            if p_model is not None:
                ref = p_sharp if p_sharp is not None else p_der if p_der is not None else p_cons
                if ref is not None and not (0.6 <= p_model / max(ref, 1e-6) <= 1.6):
                    p_model = None          # le modèle n'est pas fiable sur ce pari : il est écarté
            best_other = max((o for b, o in others.items() if b in TARGETS or b == SHARP), default=None)
            above = q.odds / best_other - 1 if best_other else 0.0

            # probabilité retenue : Pinnacle (direct ou dérivé), modèle, marché, mélangés en log-cotes
            # (moyenne des logits pondérée : meilleure que la moyenne simple pour combiner des prévisions)
            parts = [(p_sharp, w_sharp, "Pinnacle"), (p_der, w_sharp * 0.85, "Pinnacle dérivé"),
                     (p_model, w_model, "modèle"), (p_cons, w_cons, "marché")]
            parts = [(min(max(x, 1e-4), 1 - 1e-4), w, n) for x, w, n in parts if x is not None]
            if w_om is not None and p_model is not None and len(parts) > 1:
                # poids appris par OddsMaker pour ce type de pari : part du modèle face au reste (Pinnacle, marché)
                rest = sum(w for _, w, n in parts if n != "modèle")
                wm = rest * w_om / max(1e-6, 1 - w_om)
                parts = [(x, wm if n == "modèle" else w, n) for x, w, n in parts if n != "modèle" or wm > 1e-6]
            if not parts:
                continue
            # un poids appris peut valoir 0 (ex. « marché » quand Pinnacle est là) : seul, l'avis compte quand même
            parts = [x for x in parts if x[1] > 0] or [(x, 1.0, n) for x, _, n in parts]
            ws = sum(w for _, w, _ in parts)
            z = sum(w * math.log(x / (1 - x)) for x, w, _ in parts) / ws
            p = 1 / (1 + math.exp(-z))
            spread = max(x for x, _, _ in parts) - min(x for x, _, _ in parts) if len(parts) > 1 else 0.0
            ref_sharp = p_sharp if p_sharp is not None else p_der
            live = sharp_err.get(sel[0])            # prix de la bourse : son imprécision est connue
            base = 0.012 if live is None else 0.006 + (sharp_q.err if sharp_q is not None else live)
            sigma = base + 0.5 * spread + (0.02 if ref_sharp is None else 0.008 if p_sharp is None else 0) \
                + (0.02 if len(parts) == 1 else 0) + (0.015 if fam == "player" else 0)
            if fam == "player" and (ev["start"] - now).total_seconds() > 3 * 3600:
                sigma += 0.08 * p        # compositions pas encore connues : le joueur peut ne pas jouer
            sigma *= min(1.0, math.sqrt(max(p, 0.02) / 0.5)) if p < 0.5 else 1.0
            okey = (sel[1], sel[2], _oclass(sel[4]), _bucket(median(others.values())) if others else 1)
            if ref_sharp is None and p_model is None:
                # seule référence : les autres bookmakers. Leur désaccord habituel sur ce pari est une incertitude.
                sigma += p * min(0.25, noise_mkt.get(okey, 0.08))
            op = opening.get(sel, {})
            pin_open = op.get("pin")
            pin_move = (p_sharp - pin_open) if (p_sharp is not None and pin_open is not None) else None
            value, value_low = p * q.odds - 1, (p - sigma) * q.odds - 1
            pts_conf = (40 if p_sharp is not None else 30 if p_der is not None else 0) + (20 if n_ref >= 2 else 0) + (15 if p_model is not None else 0) \
                + (15 if spread < 0.03 else 0) + (10 if age_h < 2 else 0)
            if q.odds > 8:
                pts_conf -= 20          # grosse cote : une petite erreur de probabilité change tout
            if pin_move is not None and abs(pin_move) >= 0.01:
                pts_conf += 10 if pin_move > 0 else -10   # le marché sharp va dans le sens du pari, ou contre
            conf = "élevée" if pts_conf >= 75 else "moyenne" if pts_conf >= 45 else "faible"
            nb = noise_book.get((book,) + okey)
            z = (math.log(q.odds / median(others.values())) - nb[0]) / max(nb[1], 0.03) if nb and others else None
            # boost / erreur : nettement au-dessus de la meilleure autre cote ET inhabituel pour ce bookmaker sur ce pari
            boost = best_other is not None and q.odds >= BOOST_RATIO * best_other and len(fresh_others) >= 2 \
                and (z is None or z >= 3) and (ref_sharp is None or q.odds * ref_sharp > 1.02)
            why = []
            if p_sharp is not None:
                why.append(f"{'Prix du marché en direct (bourse Smarkets et Pinnacle)' if live is not None else 'Pinnacle sans marge'} : {p_sharp:.1%}")
            if p_der is not None:
                why.append(f"{'Prix du marché' if live is not None else 'Pinnacle, prix'} reconstitué à partir de ses autres cotes : {p_der:.1%}")
            if p_model is not None:
                why.append(f"{'OddsMaker (nos cotes)' if hasattr(mobj, 'prob') else 'Modèle de buts'} : {p_model:.1%}"
                           + (f", poids {w_om:.0%}" if w_om is not None else ""))
            if p_cons is not None:
                why.append(f"Autres bookmakers ({n_ref}) : {p_cons:.1%}")
            if boost:
                why.append(f"Cote {above:+.0%} au-dessus de la meilleure cote ailleurs : cote boostée ou erreur probable")
            b = Bet(event=sel[0], match=match, league=ev["league"], start=ev["start"].isoformat(), market=sel[1],
                    label=q.label, book=book, odds=q.odds, prob=p, fair_odds=1 / p, value=value, value_low=value_low,
                    confidence=conf, sources={"Pinnacle": p_sharp, "Pinnacle dérivé": p_der, "modèle": p_model, "marché": p_cons},
                    others=others,
                    above_market=above, boost=boost, fetched_at=q.fetched_at, why=why,
                    period=sel[2], line=sel[3], outcome=sel[4],
                    market_edge=(q.odds * p_cons - 1) if p_cons is not None else 0.0,
                    margin=(overround[q.group] - 1) if n_out[q.group] >= 2 and 1.0 <= overround[q.group] <= 1.6 else None,
                    open_odds=op.get(book), pin_open=pin_open, pin_move=pin_move,
                    liquidity=" · ".join(liquidity(ev["league"], sel[1])))
            if pin_move is not None and abs(pin_move) >= 0.01:
                b.why.append(f"Marché depuis l'ouverture : {pin_open:.1%} → {p_sharp:.1%} "
                             f"({'le marché va dans le sens du pari' if pin_move > 0 else 'le marché va contre le pari'})")
            if cfg.get("learner") is not None:
                cfg["learner"].adjust(b)
            if (ref_sharp is not None or p_model is not None) and conf != "faible":
                stats.append(b)
            # une « erreur » que Pinnacle contredit (la cote reste sous son prix juste) n'en est pas une :
            # ce sont les autres bookmakers qui paient mal ce pari
            # même contrôle par nos propres cotes (OddsMaker), indépendantes de tous les bookmakers : utile surtout
            # quand Pinnacle ne cote pas le pari. Seulement sur les types de paris où OddsMaker n'est pas coupé par
            # son auto-contrôle (sinon p_model vaut None), et avec une marge, car il est moins précis que Pinnacle.
            om_edge = q.odds * p_model - 1 if p_model is not None and hasattr(mobj, "prob") else None
            if p_cons is not None and n_ref >= 2 and q.odds <= MAX_ODDS_ERRORS \
                    and (ref_sharp is None or q.odds * ref_sharp > 1.0) \
                    and (ref_sharp is not None or om_edge is None or om_edge > -OM_ERROR_TOL):
                eb = Bet(**{**b.__dict__, "why": list(why), "sources": dict(b.sources)})
                eb.kind = "marché"
                eb.market_edge = q.odds * p_cons - 1
                eb.om_edge = om_edge
                if om_edge is not None:
                    eb.why.append(f"Nos cotes (OddsMaker) : {'confirment' if om_edge > 0 else 'ne confirment pas'}"
                                  f" ({om_edge:+.0%} par rapport à notre cote juste {1 / p_model:.2f})")
                errors.append(eb)

    # Volet 1 : une ligne par pari, au meilleur prix des 3 bookmakers ; seulement les cotes qui paient plus que
    # leur prix juste (avantage ≥ 1 %) et qui ne sont pas des quasi-certitudes (cote ≥ 1,15)
    best = {}
    for b in stats:
        if b.value < 0.01 or b.odds < 1.15:
            continue
        k = (b.event, b.label)
        if k not in best or b.odds > best[k].odds:
            best[k] = b
    stats = list(best.values())
    lf = getattr(cfg.get("learner"), "league_factor", None)
    raw = {id(b): interest_raw(b) * (lf(b.league) if lf else 1.0) for b in stats}
    top = max(raw.values(), default=0.0)
    for b in stats:
        b.kind = "stats"
        b.interest = round(100 * raw[id(b)] / top, 1) if top > 0 else 0.0
    stats.sort(key=lambda b: (-b.interest, -_score(b)))     # à intérêt nul : du moins risqué au plus risqué
    # erreurs : d'abord les boosts, puis l'avantage pondéré par la chance de gagner (une erreur à cote 3 est plus
    # exploitable et plus sûre qu'un buteur improbable à cote 20 avec le même écart)
    # une erreur confirmée par nos cotes passe devant, une erreur qu'elles ne confirment pas recule
    errors.sort(key=lambda b: (-b.boost, -b.market_edge * math.sqrt(max(b.sources.get("marché") or b.prob, 0.01))
                               * (1.0 if b.om_edge is None else 1.25 if b.om_edge > 0 else 0.75)))

    # À jouer : avantage net même avec l'incertitude retirée
    frac, cap, day_cap = cfg.get("kelly", 0.25), cfg.get("max_stake", 0.025), cfg.get("max_day", 0.10)
    pool = {}
    for b in stats + errors:
        # avantage minimum croissant avec la cote : sur les grosses cotes, l'erreur d'estimation et la variance
        # sont plus fortes (+0,8 point par point de cote au-delà de 2, plafonné à 10 %)
        need = min(0.10, cfg.get("min_value", 0.03) + 0.008 * max(0.0, b.odds - 2))
        if b.value < need or b.value_low <= 0 or b.confidence == "faible" \
                or b.prob < cfg.get("min_prob", 0.05) or b.odds > cfg.get("max_odds", 15):
            continue
        k = (b.event, b.label, b.book)
        if k not in pool or b.value_low > pool[k].value_low:
            pool[k] = b
    play, per_match, total = [], defaultdict(list), cfg.get("day_used", 0.0)
    for b in sorted(pool.values(), key=lambda b: -_score(b)):
        g = _corr_group(b.market, b.outcome)
        if len(per_match[b.event]) >= PER_MATCH or g in per_match[b.event] or "score" in per_match[b.event] \
                or (per_match[b.event] and g == "score") or any(p.event == b.event and p.label == b.label for p in play):
            continue        # au plus PER_MATCH paris par match, jamais deux paris qui dépendent du même événement
        stake = min(cap, _kelly(p_low(b), b.odds, frac) * b.trust)
        known = (b.event, b.label) in cfg.get("already", set())     # déjà conseillé : sa mise est déjà comptée
        if not known:
            stake = min(stake, day_cap - total)
        if stake < 0.002:
            continue
        b.stake_pct, total = round(stake, 4), total + (0 if known else stake)
        per_match[b.event].append(g)
        play.append(b)
    return {"stats": stats, "errors": errors, "play": play}


def _corr_group(market: str, outcome: str) -> str:
    """Famille de dépendance : deux paris de la même famille sur un match gagnent ou perdent souvent ensemble."""
    if market in PLAYER_MARKETS:
        return "joueur:" + outcome
    if _family(market, outcome) == "score":
        return "score"
    if market in ("MATCH_RESULT", "DOUBLE_CHANCE", "DRAW_NO_BET", "HALF_TIME_RESULT") or "HANDICAP" in market \
            or "WIN" in market:
        return "résultat"
    return "buts"


TOP_LEAGUES = {"soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a", "soccer_france_ligue_one",
               "soccer_germany_bundesliga", "soccer_uefa_champs_league"}
MAIN_MARKETS = {"MATCH_RESULT", "OVER_UNDER", "ASIAN_HANDICAP", "DOUBLE_CHANCE", "DRAW_NO_BET", "BOTH_TEAMS_TO_SCORE",
                "HOME_OVER_UNDER", "AWAY_OVER_UNDER"}
# fiabilité de la référence selon le marché : très liquide (prix Pinnacle très sûr) -> 1 ; marché joueur -> 0,75
LIQ = {("grand", "principal"): 1.0, ("grand", "secondaire"): 0.9, ("grand", "joueur"): 0.8,
       ("secondaire", "principal"): 0.92, ("secondaire", "secondaire"): 0.82, ("secondaire", "joueur"): 0.72}


def liquidity(league: str, market: str) -> tuple[str, str]:
    return ("grand" if league in TOP_LEAGUES else "secondaire",
            "joueur" if market in PLAYER_MARKETS else "principal" if market in MAIN_MARKETS else "secondaire")


def interest_raw(b: Bet) -> float:
    """Indice d'intérêt (avant mise à l'échelle) : croissance attendue de la bankroll (Kelly/4), multipliée par
    la part de l'avantage qui résiste à l'incertitude, la fiabilité apprise du type de pari, le mouvement de Pinnacle
    et la solidité du marché. Une grosse cote n'y gagne rien par elle-même."""
    p = p_low(b)                       # chance prudente : l'incertitude pèse d'autant plus que la cote est haute
    f = _kelly(p, b.odds, 0.25)
    if f <= 0:
        return 0.0
    g = p * math.log1p(f * (b.odds - 1)) + (1 - p) * math.log1p(-f)
    mv = 1.0 + max(-0.3, min(0.3, 10 * b.pin_move)) if b.pin_move is not None else 1.0
    lg, mk = liquidity(b.league, b.market)
    return max(0.0, g) * b.trust * mv * LIQ.get((lg, mk), 0.85)


def _score(b: Bet) -> float:
    """Croissance espérée de la bankroll à Kelly/4 avec la probabilité prudente (classement « sûr et rentable »)."""
    p = p_low(b)
    f = _kelly(p, b.odds, 0.25)
    if f <= 0:
        return b.value_low - 1
    return p * math.log1p(f * (b.odds - 1)) + (1 - p) * math.log1p(-f)


def p_low(b: Bet) -> float:
    """Probabilité prudente : probabilité retenue moins son incertitude."""
    return max(1e-4, b.prob - (b.value - b.value_low) / b.odds)
