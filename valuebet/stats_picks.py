"""« Selon les stats » : les cotes les plus intéressantes du jour d'après les seules statistiques des équipes.

On compare chaque cote proposée par Betclic, Winamax ou Unibet à la probabilité d'OddsMaker (modèle construit sur
les buts et les tirs des équipes, sans regarder aucun bookmaker). Les écarts ENTRE bookmakers ne comptent pas.

Le piège des grosses cotes : sur une cote à 15, la chance estimée est petite (≈ 7 %) et une erreur d'un point du
modèle y fait déjà +15 % d'« avantage ». Plus la cote est haute, plus un gros écart apparaît par simple
imprécision. Pour en tenir compte :
  1. la probabilité du modèle est d'abord rendue prudente : on retire au logit une marge d'erreur du modèle
     (`SIGMA`, plus large pour les types de paris qu'il connaît moins bien). Un point d'erreur pèse alors bien plus
     sur une petite probabilité que sur une grande, ce qui pénalise naturellement les grosses cotes ;
  2. au-delà de la cote 4, l'avantage prudent exigé monte (4 % jusqu'à 4, puis +1 point par point de cote,
     jusqu'à 15) ; au-delà de 15, jamais ;
  3. un avantage de plus de 35 % est écarté : à ce niveau, c'est le modèle qui ignore quelque chose ;
  4. le classement se fait sur la croissance attendue de la bankroll (Kelly/4 avec la probabilité prudente), qui
     favorise un avantage solide sur une cote raisonnable plutôt qu'un gros écart sur un outsider.

Pinnacle est affiché à côté, pour information seulement : il n'entre ni dans le choix ni dans le classement.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .board_engine import SHARP, TARGETS
from .learning import UNSETTLEABLE, verifiable
from .oddsmaker.tracker import group

MAX_ODDS = 15.0
MIN_PROB = 0.06            # ≈ cote juste 16 : en dessous, le modèle n'est pas assez précis pour conclure
MAX_AGE_H = 24            # la cote du matin reste visible le jour du match (âge affiché), au lieu de disparaître après 8 h
STALE_H = 8
# Marge d'erreur du modèle, en logit, par famille de paris (d'après le test sur le passé : précis sur les buts,
# moins sur le résultat ; les paris sans historique de cotes restent plus prudents).
SIGMA = {"buts": 0.15, "résultat": 0.18, "handicaps et écarts": 0.20, "scores et combinés": 0.25,
         "déroulé du match": 0.22, "tirs": 0.25}
TOP = 20                   # nombre de paris classés dans l'onglet (demande de l'utilisateur, 9 décembre 2026 : une vingtaine)
MAX_PER_FAMILY = 8         # pas plus de 8 paris d'une même famille (résultat, buts, handicaps…) : des paris de tous types
MAX_PER_MATCH = 5          # plusieurs paris par match, sans laisser un seul match remplir la liste
MAX_WILD_PER_MATCH = 2
ELO_EXTRA = 0.05           # modèle Elo (coupes d'Europe) moins précis qu'OddsMaker : marge d'erreur élargie
# le modèle Elo n'a été validé que sur le résultat du match : buts, scores et mi-temps restent à OddsMaker seul
ELO_FAMILIES = ("résultat", "handicaps et écarts")
# Au-delà de +35 % d'avantage, l'écart vient presque toujours de ce que les stats ignorent (blessures, effectif
# changé, vrai niveau d'un promu) et non d'une erreur du bookmaker : ces paris sont écartés.
MAX_EDGE = 0.35
WILD_MAX = 2.0             # au-delà de +200 %, ce n'est même plus testé (erreur de données certaine)
# Paris sur les tirs : définitions des lignes pas encore vérifiées chez les bookmakers français, écartés ici.
EXCLUDED = ("tirs",)
# Match sans aucun prix Pinnacle (compétitions lues seulement sur Unibet, notamment) : nos statistiques n'y sont jugées
# que si leur 1N2 reste proche de celui des bookmakers (marge retirée). Un gros écart sur le résultat signale presque
# toujours un problème du modèle (équipe mal reconnue, effectif décimé, rotation de coupe), pas une erreur du marché :
# tous les paris dérivés du match paraîtraient alors rentables à tort.
COHERENCE = 0.12
# Paris joueurs : au-delà de la cote 5, les résultats réels sont loin des chances annoncées (cote 6,5 et plus : la moitié
# des paris gagnés que les cotes laissaient attendre), ils ne sont plus proposés dans Stats.
PLAYER_MAX_ODDS = 5.0
LAST_INCOHERENT: set = set()      # matchs écartés par ce garde-fou au dernier classement (affiché dans « matchs analysés »)


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def need(odds: float) -> float:
    """Avantage prudent minimum exigé selon la cote."""
    return 0.04 + max(0.0, odds - 4.0) * 0.01


def _growth(p: float, odds: float) -> float:
    f = max(0.0, (p * odds - 1) / (odds - 1)) * 0.25
    if f <= 0:
        return -1.0
    return p * math.log1p(f * (odds - 1)) + (1 - p) * math.log1p(-f)


def match_day(events: dict, now: datetime) -> tuple[dict, str | None]:
    """Matchs du jour (heure de Paris) pas encore commencés. Quand il n'en reste plus, ceux du prochain jour de match."""
    paris = ZoneInfo("Europe/Paris")
    day = lambda d: d.replace(tzinfo=timezone.utc).astimezone(paris).date()
    left = {k: e for k, e in events.items() if e["start"] > now + timedelta(minutes=5)}
    if not left:
        return {}, None
    d = min(day(e["start"]) for e in left.values())
    return {k: e for k, e in left.items() if day(e["start"]) == d}, d.isoformat()


def picks(quotes: list, events: dict, mps: dict, applier, now: datetime, sharp_ref=None, limit: int = TOP) -> list[dict]:
    """Les `limit` meilleures cotes du jour selon OddsMaker, du plus au moins intéressant (`rank` : 1 = le meilleur),
    puis les écarts énormes (`wild`), sans rang.

    Un match peut avoir plusieurs paris, mais un seul par idée : « handicap +1,5 », « +2 » et « +3 » pour la même équipe
    sont le même pari plus ou moins prudent, on garde la variante la plus intéressante. Une liste de moins de 30 paris
    n'est jamais complétée par des paris sans avantage solide. `sharp_ref(sel)` donne, si possible, la probabilité Pinnacle
    (directe ou reconstituée) d'un pari, affichée pour information."""
    cands = _unique(sorted(candidates(quotes, events, mps, applier, now, sharp_ref), key=lambda c: -c["score"]))
    wild = [c for c in cands if c["wild"] and c["solid"]]
    solid = [c for c in cands if c["solid"] and not c["wild"]]
    weak = sorted((c for c in cands if not c["solid"] and not c["wild"]), key=lambda c: -c["value_low"])
    out = _choose(solid + weak, limit, MAX_PER_MATCH, MAX_PER_FAMILY)       # les sûrs d'abord, complétés par les probables
    for i, c in enumerate(out, 1):
        c["rank"] = i
    return out + _choose(wild, 15, MAX_WILD_PER_MATCH)      # écarts > 35 % : liste à part, suivie pour vérification


def candidates(quotes: list, events: dict, mps: dict, applier, now: datetime, sharp_ref=None, per_book: bool = False,
               max_age_h: float = MAX_AGE_H) -> list[dict]:
    """Tous les paris des matchs du jour avec un avantage selon nos statistiques (chance, chance prudente, « sûr »),
    à la meilleure cote, ou à la cote de chaque bookmaker si `per_book` (combinés, avec `max_age_h` pour les matchs
    des jours suivants)."""
    best = {}
    for q in quotes:
        if q.book not in TARGETS or q.odds <= 1.05 or q.odds > MAX_ODDS:
            continue
        e = events.get(q.event)
        mp = mps.get(q.event)
        if e is None or mp is None or e["start"] <= now + timedelta(minutes=5):
            continue
        try:
            if now - datetime.fromisoformat(q.fetched_at) > timedelta(hours=max_age_h):
                continue
        except (TypeError, ValueError):
            continue
        if q.market in UNSETTLEABLE:          # ordre des buts inconnu : pari impossible à vérifier, jamais proposé
            continue
        if not verifiable(q.market, q.period, e["league"]):     # mi-temps d'une coupe sans score à la pause
            continue
        k = (q.sel, q.book) if per_book else q.sel          # par bookmaker : pour les combinés, joués chez un seul
        if k not in best or q.odds > best[k].odds:
            best[k] = q

    unchecked = _incoherent(quotes, events, mps, sharp_ref)
    if not per_book:
        LAST_INCOHERENT.clear()
        LAST_INCOHERENT.update(unchecked)
    cands = []
    for sel, q in best.items():
        if q.event in unchecked:
            continue
        e, mp = events[q.event], mps[q.event]
        p = mp.prob(q.market, q.period, q.line, q.outcome, e["home"], e["away"])
        if p is None or not MIN_PROB <= p <= 0.97:
            continue
        is_elo = hasattr(mp, "elo")       # coupe d'Europe : modèle Elo, sans les corrections apprises par OddsMaker
        p_adj, _ = applier.adjust(q.market, q.period, p) if applier is not None and not is_elo else (p, None)
        if p_adj is None:          # type de pari où le modèle a été coupé par son auto-contrôle
            continue
        g = group(q.market, q.period)
        if g.split(" · ")[0] in EXCLUDED:
            continue
        if is_elo and (g.split(" · ")[0] not in ELO_FAMILIES or "mi-temps" in g or not getattr(mp, "elo_ok", True)):
            continue
        sigma = SIGMA.get(g.split(" · ")[0], 0.22) + (0.03 if "mi-temps" in g else 0.0) + (ELO_EXTRA if is_elo else 0.0)
        p_low = _sig(_logit(p_adj) - sigma)
        value, value_low = q.odds * p_adj - 1, q.odds * p_low - 1
        if value <= 0 or value > WILD_MAX:
            continue
        solid = value_low >= need(q.odds)        # sinon : avantage probable mais incertain, sert seulement à compléter la liste
        ref = sharp_ref(sel) if sharp_ref else None
        cands.append({
            "same": (q.event, round(float(p), 6)), "wild": bool(value > MAX_EDGE), "market": q.market, "period": q.period, "line": q.line, "outcome": q.outcome,
            "event": q.event, "match": f"{e['home']} – {e['away']}", "league": e["league"],
            "start": e["start"].isoformat(), "label": q.label, "book": q.book, "book_name": TARGETS[q.book],
            "odds": q.odds, "prob": round(p_adj, 4), "prob_low": round(p_low, 4), "fair_odds": round(1 / p_adj, 2),
            "value": round(value, 4), "value_low": round(value_low, 4), "type": g, "fetched_at": q.fetched_at,
            "model": "Elo ClubElo" if is_elo else "OddsMaker",
            "elo": list(mp.elo) if is_elo else None,
            "pinnacle": round(ref, 4) if ref else None,
            "market_agrees": bool(q.odds * ref > 1.0) if ref else None,      # bool : un booléen numpy deviendrait du texte
            "score": _growth(p_low, q.odds),
            "stale": now - datetime.fromisoformat(q.fetched_at) > timedelta(hours=STALE_H),
            "solid": solid,
        })

    return cands


def _incoherent(quotes: list, events: dict, mps: dict, sharp_ref=None) -> set:
    """Matchs sans prix Pinnacle dont le 1N2 du modèle s'écarte de plus de COHERENCE de celui des bookmakers (1N2 complet
    d'au moins un bookmaker). Les matchs des compétitions lues sur Unibet ont toujours ce 1N2 (page de la compétition)."""
    from .board_engine import no_vig
    nv = no_vig(quotes)
    market = {}
    for sel, books in nv.items():
        if sel[1] == "MATCH_RESULT" and sel[2] == "FULL_TIME":
            vals = [p for b, p in books.items() if b in TARGETS]
            if vals:
                market.setdefault(sel[0], {})[sel[4]] = sum(vals) / len(vals)
    out = set()
    for eid in {q.event for q in quotes if q.event in mps and q.event in events}:
        if sharp_ref and sharp_ref((eid, "MATCH_RESULT", "FULL_TIME", "", "HOME")):
            continue                    # Pinnacle connu : il sert déjà de garde-fou (étiquette de désaccord)
        m, e = market.get(eid, {}), events[eid]
        if len(m) < 3:
            continue
        for o, pm in m.items():
            p = mps[eid].prob("MATCH_RESULT", "FULL_TIME", "", o, e["home"], e["away"])
            if p is None or abs(p - pm) > COHERENCE:
                out.add(eid)
                break
    return out


def _idea(c: dict) -> tuple:
    """Même idée de pari : même match, même période, même sens, quelle que soit la ligne ou la forme du handicap."""
    m = "HANDICAP" if c["market"] in ("ASIAN_HANDICAP", "EUROPEAN_HANDICAP") else c["market"]
    free = c["outcome"] if c["outcome"] in ("HOME", "DRAW", "AWAY", "OVER", "UNDER", "YES", "NO") else ""
    return c["event"], m, c["period"], free


def _unique(cands: list[dict]) -> list[dict]:
    """Deux paris d'un même match auxquels le modèle donne exactement la même chance sont un seul pari sous deux noms
    (« n'encaisse pas » = « adversaire moins de 0,5 but », « nul » = « écart de buts : nul ») : on garde le mieux classé."""
    out, seen = [], set()
    for c in cands:
        k = c.pop("same")
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out


def _choose(cands: list[dict], limit: int, per_match: int, per_family: int = 99) -> list[dict]:
    """Premiers de la liste triée, un par idée, `per_match` au plus par match et `per_family` par famille de paris."""
    out, n, f, seen = [], defaultdict(int), defaultdict(int), set()
    for c in cands:
        fam = c["type"].split(" · ")[0]
        if n[c["event"]] >= per_match or f[fam] >= per_family or _idea(c) in seen:
            continue
        seen.add(_idea(c))
        n[c["event"]] += 1
        f[fam] += 1
        out.append(c)
        if len(out) >= limit:
            break
    return out


def player_ok(p: dict) -> bool:
    """Un pari joueur n'entre dans Stats que s'il est vraiment intéressant (demande de l'utilisateur, 16 décembre 2026 :
    aucun buteur plutôt que des buteurs perdants) : avantage prudent suffisant une fois les chances recalées sur les
    résultats réels, cote d'au plus PLAYER_MAX_ODDS, et pas une cote très au-dessus des autres bookmakers."""
    return (p.get("verdict") == "rentable" and p.get("odds", 99) <= PLAYER_MAX_ODDS and not p.get("odd_one")
            and p.get("value_low", -1) >= need(p["odds"]))


def top(team: list[dict], players: list[dict], limit: int = TOP, strict_players: bool = True) -> list[dict]:
    """Le classement de l'onglet Stats : paris d'équipe et paris joueurs ensemble, classés sur l'avantage prudent (la chance
    ramenée au bas de sa fourchette). Les paris sûrs d'abord, puis les probables pour atteindre une vingtaine, jamais un
    pari que nos statistiques jugent perdant. 5 au plus par match et 8 par famille, pour avoir des paris de tous types.
    `strict_players=False` : ancienne règle (rentables et limites), pour reconstituer les jours d'avant le 14 décembre."""
    items = [dict(c, of="team") for c in team if not c.get("wild")]
    ok = player_ok if strict_players else (lambda p: p.get("verdict") in ("rentable", "limite"))
    items += [dict(p, of="player", solid=p["verdict"] == "rentable", type="buteurs et passeurs") for p in players if ok(p)]
    items.sort(key=lambda c: (not c["solid"], -c["value_low"]))
    out, n, f = [], defaultdict(int), defaultdict(int)
    for c in items:
        fam = c["type"].split(" · ")[0]
        if n[c["event"]] >= MAX_PER_MATCH or f[fam] >= MAX_PER_FAMILY:
            continue
        n[c["event"]] += 1
        f[fam] += 1
        out.append(c)
        if len(out) >= limit:
            break
    for i, c in enumerate(out, 1):
        c["rank"] = i
    return out
