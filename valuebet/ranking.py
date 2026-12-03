"""Les trois volets : top 30 des erreurs, top 30 des meilleures cotes, top 15 des sélections avec mises."""
from __future__ import annotations

from collections import Counter

from .config import settings
from .engine import Candidate
from .staking import cap_exposure, stake

NO_SELECTION_MSG = "Aucune sélection suffisamment intéressante aujourd'hui"


def top_errors(cands: list[Candidate], n: int = 30) -> list[Candidate]:
    """Volet « erreurs des bookmakers » : cotes Betclic, Winamax ou Unibet les plus au-dessus de leur
    cote juste (value décroissante). Une ligne par bookmaker : c'est l'erreur de CE bookmaker.
    Toujours 30 lignes quand il y a assez de cotes : une value négative signifie que le bookmaker paie
    moins que la cote juste (pas d'erreur exploitable) ; l'interface le signale en rouge.
    Seules les cotes comparables à un marché de référence (Pinnacle ou consensus) sont classées :
    un écart vu par le seul modèle n'est pas une erreur démontrée."""
    pool = [c for c in cands if c.exploitable and c.prob_sharp is not None]
    pool.sort(key=lambda c: -c.value)
    for i, c in enumerate(pool[:n], 1):
        c.rank_errors = i
    return pool[:n]


def top_value(cands: list[Candidate], n: int = 30) -> list[Candidate]:
    """Volet 2 : meilleur compromis probabilité / cote / espérance / fiabilité.
    Le score est la croissance logarithmique espérée de la bankroll calculée avec une probabilité
    prudente : une value modérée sur une issue probable et fiable passe devant une value
    spectaculaire mais incertaine."""
    # Une seule ligne par pari : celle du bookmaker qui paie le mieux (comparaison des cotes)
    pool = [c for c in cands if c.exploitable and c.prob_sharp is not None and c.best_price]
    seen, uniq = set(), []
    for c in sorted(pool, key=lambda c: -c.score):
        k = (c.event_id, c.key)
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    pool = uniq
    for i, c in enumerate(pool[:n], 1):
        c.rank_value = i
    return pool[:n]


def eligible(c: Candidate, cfg=None) -> bool:
    """Même filtre que la sélection, pour un pari pris isolément (analyse immédiate à réception d'une cote)."""
    cfg = cfg or settings
    return (c.best_price and c.exploitable and c.value > 0 and c.confidence != "faible" and c.value >= cfg.min_value
            and c.value_low > 0 and c.prob >= cfg.min_prob and c.odds <= cfg.max_odds)


def build_selections(cands: list[Candidate], bankroll: float | None = None, cfg=None) -> list[Candidate]:
    """Volet 3 : sélection cohérente de 0 à 15 paris.
    - filtres de qualité (confiance, value minimale et prudente positive, probabilité, cote max) ;
    - un seul pari par match (les marchés d'un même match sont fortement corrélés) ;
    - diversification : plafond par compétition et par type de marché ;
    - mises par Kelly fractionné, plafonnées par pari et par jour. Jamais de rattrapage des pertes."""
    cfg = cfg or settings
    bankroll = bankroll if bankroll is not None else cfg.bankroll
    eligible = []
    from .config import book_name
    for c in cands:  # journal des décisions : chaque rejet garde sa raison
        if not c.best_price:
            best = max(c.other_books.items(), key=lambda kv: kv[1]) if c.other_books else None
            c.decision = (f"non retenu ici : meilleure cote chez {book_name(best[0])} ({best[1]:.2f})".replace(".", ",")
                          if best else "non retenu : meilleure cote ailleurs")
        elif not c.exploitable:
            c.decision = "rejeté : " + ", ".join(c.reasons_excluded)
        elif c.value <= 0:
            c.decision = f"rejeté : pas de value ({c.value * 100:+.1f} %)".replace(".", ",")
        elif c.confidence == "faible":
            c.decision = "rejeté : confiance faible"
        elif c.value < cfg.min_value:
            c.decision = f"rejeté : value {c.value * 100:.1f} % sous le minimum de {cfg.min_value * 100:.0f} %".replace(".", ",")
        elif c.value_low <= 0:
            c.decision = "rejeté : value prudente négative (incertitude trop forte)"
        elif c.prob < cfg.min_prob:
            c.decision = f"rejeté : probabilité {c.prob * 100:.0f} % sous le minimum de {cfg.min_prob * 100:.0f} %"
        elif c.odds > cfg.max_odds:
            c.decision = f"rejeté : cote {c.odds:g} au-dessus du maximum de {cfg.max_odds:g}".replace(".", ",")
        else:
            eligible.append(c)
    eligible.sort(key=lambda c: -c.score)
    chosen, used_events = [], set()
    per_league, per_market = Counter(), Counter()
    max_per_market = max(3, cfg.max_selections // 2)
    for c in eligible:
        if len(chosen) >= cfg.max_selections:
            c.decision = f"rejeté : limite de {cfg.max_selections} sélections atteinte"
            continue
        if any(o.event_id == c.event_id and o.key == c.key for o in chosen):
            c.decision = "non retenu ici : même pari déjà retenu chez un autre bookmaker à cote égale"
            continue
        if c.event_id in used_events:
            c.decision = "rejeté : un pari mieux classé existe déjà sur ce match (paris corrélés)"
            continue
        if per_league[c.league] >= cfg.max_per_league:
            c.decision = "rejeté : plafond de sélections pour cette compétition atteint"
            continue
        if per_market[c.key.market] >= max_per_market:
            c.decision = "rejeté : plafond de sélections pour ce type de marché atteint (diversification)"
            continue
        chosen.append(c)
        used_events.add(c.event_id)
        per_league[c.league] += 1
        per_market[c.key.market] += 1
    stakes = [stake(c.prob, c.odds, bankroll, c.confidence, cfg.staking, cfg.kelly_fraction, cfg.max_stake_pct)
              for c in chosen]
    stakes = cap_exposure(stakes, bankroll, cfg.max_daily_exposure_pct)
    final = []
    for c, s in zip(chosen, stakes):
        if s >= 0.5:  # une mise inférieure à 50 centimes n'a pas de sens pratique
            c.stake, c.recommended = s, True
            c.stake_pct = s / bankroll if bankroll else 0.0
            c.decision = (f"retenu chez {c.book_label} : mise {c.stake_pct * 100:.1f} % de la bankroll "
                          f"({s:.2f} €), confiance {c.confidence}").replace(".", ",")
            final.append(c)
        else:
            c.decision = "rejeté : mise inférieure à 0,50 € après plafonnement de l'exposition"
    return final
