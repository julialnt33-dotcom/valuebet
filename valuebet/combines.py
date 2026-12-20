"""Combinés du jour (onglet « Combinés », demande de l'utilisateur du 14 décembre 2026 ; choix par le prix depuis le 20 décembre).

Ce qui rend un combiné intéressant, ou non :
- Sur des matchs différents, la cote d'un combiné est le produit des cotes et sa chance le produit des chances. Son retour attendu
  est donc le produit des retours : trois sélections qui rendent 87 % chacune ne rendent que 66 % ensemble.
- Avant le 20 décembre, les sélections venaient des paris « sûrs » selon nos seules statistiques. Elles étaient prises en moyenne
  13 % sous le juste prix du marché ; leur bon bilan (+29 € sur 23 combinés) tenait surtout à deux jours, les 19 et 20 décembre.
  La même règle, rejouée sur 7 665 matchs passés, perd 13 % par sélection.
- Les sélections sont donc maintenant celles que le bookmaker paie le mieux (`prix.candidates` : cote × chance du marché), une par
  match, toutes chez le même bookmaker. Sur 15 jours de cotes de décembre, les deux meilleures du jour rendent ensemble 91 %
  (médiane), contre 64 % pour deux sélections prises au hasard (80 % chacune).
- Un combiné n'est proposé que si son retour attendu reste au-dessus de COMBO_FLOOR. Au-dessus de 1, il a un vrai avantage : mise d'un
  quart de Kelly, 1 % de bankroll au plus. En dessous, c'est un combiné pour le plaisir, au prix le plus doux du jour : petite mise.

- Horizon : les 3 prochains jours de match (dans les 7 jours). Chaque sélection affiche la cote sous laquelle elle ne vaut plus le
  coup et l'âge de sa cote : à vérifier dans l'appli.
- Variété : les mêmes matchs ne reviennent pas plus de 2 fois, un match pas plus de 3 fois.
- « Aussi chez » : la cote totale du même combiné chez les autres bookmakers, quand ils ont chaque sélection.
- Les bonus combinés des bookmakers (Combo Booster, Multi+, Multi Max) ne sont pas comptés : ils démarrent à 3 à
  5 sélections, sont en partie tirés au sort ou payés en paris gratuits, et leurs conditions changent.

My Match (plusieurs paris sur un même match) : les bookmakers les chiffrent à la demande, leur cote n'est pas relevée. L'outil
calcule la vraie chance commune sur la grille des scores du marché (deux paris liés ne se multiplient pas : une équipe qui gagne
marque souvent plus) et donne la cote à partir de laquelle le jouer. Quand le bookmaker vend la même association comme un pari
ordinaire (« résultat et total », « résultat et les deux marquent »), sa vraie cote est jugée directement.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import combinations
from zoneinfo import ZoneInfo

import numpy as np

from . import db
from .board_engine import TARGETS

MAX_LEGS = 6           # aucune limite demandée : c'est le retour attendu (COMBO_FLOOR) qui arrête les combinés trop longs
POOL = 12              # meilleures sélections par bookmaker essayées (12 parmi 6 sélections au plus : 2 500 combinés)
SHOW = 6               # combinés affichés
PER_LEG = 2            # une même sélection dans 2 combinés affichés au plus (variété)
PER_SIZE = 3           # au plus 3 combinés du même nombre de sélections
KELLY, MAX_STAKE, FUN_STAKE = 0.25, 0.01, 0.0025
LEG_FLOOR, LEG_ODDS = 0.93, (1.25, 4.0)      # retour attendu minimum et cotes d'une sélection
COMBO_FLOOR, COMBO_MIN = 0.88, 1.9           # retour attendu et cote totale minimum d'un combiné
BIG_ODDS, BIG_FLOOR = 8.0, 0.82              # un combiné « grosse cote » est ajouté, au prix le plus doux possible

MATCH_DAYS, WITHIN_DAYS = 3, 7       # horizon : les 3 prochains jours de match, dans les 7 jours
MAX_AGE_H = 24                       # cotes des jours suivants : relevées depuis moins de 24 h, marché stable depuis (`bourse.fresh`)
SAME_SET, PER_EVENT = 2, 3           # variété : mêmes matchs 2 fois au plus, un match dans 3 combinés au plus

LEAGUE_ORDER = ["soccer_uefa_champs_league", "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
                "soccer_france_ligue_one", "soccer_germany_bundesliga", "soccer_uefa_europa_league",
                "soccer_spain_copa_del_rey"]
MAX_MYMATCH, MYMATCH_MATCHES = 4, 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_combos (id TEXT PRIMARY KEY, day TEXT, book TEXT, odds REAL, prob REAL, prob_low REAL,
  stake_pct REAL, legs TEXT, first_at TEXT, last_start TEXT, result REAL, payout REAL, settled_at TEXT);
"""


def horizon(events: dict, now: datetime, days: int = MATCH_DAYS, within: int = WITHIN_DAYS) -> dict:
    """Matchs pas encore commencés des `days` prochains jours de match (heure de Paris), dans les `within` jours."""
    paris = ZoneInfo("Europe/Paris")
    day = lambda d: d.replace(tzinfo=timezone.utc).astimezone(paris).date()
    left = {k: e for k, e in events.items() if now + timedelta(minutes=5) < e["start"] <= now + timedelta(days=within)}
    keep = set(sorted({day(e["start"]) for e in left.values()})[:days])
    return {k: e for k, e in left.items() if day(e["start"]) in keep}


def growth(p: float, odds: float) -> tuple[float, float]:
    """Croissance attendue du logarithme de la bankroll avec la mise de Kelly, et cette mise."""
    b = odds - 1
    if b <= 0:
        return 0.0, 0.0
    f = (p * odds - 1) / b
    if f <= 0:
        return 0.0, 0.0
    f = min(f, 0.95)
    return p * math.log1p(f * b) + (1 - p) * math.log1p(-f), f


def _leg(c: dict) -> dict:
    out = {k: c.get(k) for k in ("event", "match", "league", "start", "label", "market", "period", "line", "outcome", "odds",
                                 "prob", "prob_low", "pinnacle", "type", "ref", "fetched_at", "ret", "min_odds")}
    out["value_low"] = round(c["ret"] - 1, 4)
    return out


def build(cands: list[dict], now: datetime) -> list[dict]:
    """Les combinés les mieux payés, à partir des paris de chaque bookmaker au plus près de leur juste prix
    (`prix.candidates(per_book=True)`). Classement : retour attendu, en variant les matchs et le nombre de sélections."""
    by_book = defaultdict(list)
    for c in cands:
        if c["book"] in TARGETS and c["ret"] >= LEG_FLOOR and LEG_ODDS[0] <= c["odds"] <= LEG_ODDS[1]:
            by_book[c["book"]].append(c)
    found = []
    for book, L in by_book.items():
        best, per_event = [], defaultdict(int)
        for c in sorted(L, key=lambda c: -c["ret"]):          # la mieux payée d'abord ; 2 par match au plus
            if per_event[c["event"]] < 2:
                per_event[c["event"]] += 1
                best.append(c)
            if len(best) >= POOL:
                break
        for n in range(2, MAX_LEGS + 1):
            for legs in combinations(best, n):
                if len({c["event"] for c in legs}) < n:
                    continue
                ret, odds = math.prod(c["ret"] for c in legs), math.prod(c["odds"] for c in legs)
                if odds < COMBO_MIN or ret < (BIG_FLOOR if odds >= BIG_ODDS else COMBO_FLOOR):
                    continue
                p, low = math.prod(c["prob"] for c in legs), math.prod(c["prob_low"] for c in legs)
                found.append((ret, *growth(low, odds), book, legs, odds, p, low))
    found.sort(key=lambda x: (-x[1], -x[0]))                  # avantage réel d'abord (croissance de la bankroll), puis retour attendu
    out, used, seen = [], defaultdict(int), set()
    sets, per_ev, sizes = defaultdict(int), defaultdict(int), defaultdict(int)
    quoted = defaultdict(dict)                    # (match, sélection) -> {bookmaker: cote} : le même combiné ailleurs
    for c in cands:
        if c["book"] in TARGETS:
            quoted[(c["event"], c["label"])][c["book"]] = max(c["odds"], quoted[(c["event"], c["label"])].get(c["book"], 0.0))

    def take(x, big=False):
        ret, g, f, book, legs, odds, p, low = x
        key = frozenset((c["event"], c["label"]) for c in legs)        # mêmes sélections chez un autre bookmaker : déjà vu
        evs = frozenset(c["event"] for c in legs)
        if key in seen or sizes[len(legs)] >= PER_SIZE or any(used[(c["event"], c["label"])] >= PER_LEG for c in legs):
            return False
        if sets[evs] >= SAME_SET or any(per_ev[e] >= PER_EVENT for e in evs):     # pas 6 variantes sur les 2 mêmes matchs
            return False
        seen.add(key)
        sets[evs] += 1
        sizes[len(legs)] += 1
        for e in evs:
            per_ev[e] += 1
        for c in legs:
            used[(c["event"], c["label"])] += 1
        also = []
        for bk in TARGETS:
            if bk != book and all(bk in quoted[(c["event"], c["label"])] for c in legs):
                also.append({"book": bk, "book_name": TARGETS[bk], "odds": round(math.prod(quoted[(c["event"], c["label"])][bk] for c in legs), 2)})
        cid = hashlib.sha1(json.dumps([book] + sorted(f"{c['event']}|{c['label']}" for c in legs)).encode()).hexdigest()[:12]
        fun = ret < 1
        out.append({"id": cid, "book": book, "book_name": TARGETS[book], "odds": round(odds, 2), "prob": round(p, 4), "prob_low": round(low, 4),
                    "value": round(p * odds - 1, 4), "value_low": round(ret - 1, 4), "ret": round(ret, 4), "growth": round(g, 6), "fun": fun,
                    "stake_pct": FUN_STAKE if fun else round(min(MAX_STAKE, max(FUN_STAKE, KELLY * f)), 4),
                    "min_odds": math.ceil((BIG_FLOOR if odds >= BIG_ODDS else COMBO_FLOOR) / low * 100 - 1e-9) / 100 if fun else math.ceil(100 / low) / 100, "ref": sorted({c.get("ref") or "" for c in legs}),
                    "first_start": min(c["start"] for c in legs), "last_start": max(c["start"] for c in legs), "big": big,
                    "also": sorted(also, key=lambda a: -a["odds"]),
                    "legs": [_leg(c) for c in sorted(legs, key=lambda c: c["start"])]})
        return True

    for x in found:
        if len(out) >= SHOW:
            break
        if x[5] < BIG_ODDS:
            take(x)
    for x in sorted((x for x in found if x[5] >= BIG_ODDS), key=lambda x: -x[0]):
        if take(x, big=True):
            break
    return out


# ------------------------------------------------------------------ My Match
def _ideas(home: str, away: str) -> list[tuple[str, list[dict]]]:
    out = []
    for side, team in (("H", home), ("A", away)):
        v = "HOME" if side == "H" else "AWAY"
        out += [(f"{team} gagne et plus de 1,5 buts dans le match", [{"t": "res", "v": v}, {"t": "tot", "line": 1.5, "side": "OVER"}]),
                (f"{team} gagne et plus de 2,5 buts dans le match", [{"t": "res", "v": v}, {"t": "tot", "line": 2.5, "side": "OVER"}]),
                (f"{team} gagne et les deux équipes marquent", [{"t": "res", "v": v}, {"t": "btts"}]),
                (f"{team} gagne et moins de 3,5 buts dans le match", [{"t": "res", "v": v}, {"t": "tot", "line": 3.5, "side": "UNDER"}]),
                (f"{team} ou nul, et moins de 2,5 buts", [{"t": "dc", "v": "HOME_DRAW" if side == "H" else "DRAW_AWAY"},
                                                          {"t": "tot", "line": 2.5, "side": "UNDER"}]),
                (f"{team} marque plus de 1,5 but et gagne", [{"t": "res", "v": v}, {"t": "team", "team": side, "line": 1.5, "side": "OVER"}])]
    out += [("Les deux équipes marquent et plus de 2,5 buts", [{"t": "btts"}, {"t": "tot", "line": 2.5, "side": "OVER"}]),
            ("Match nul et moins de 2,5 buts", [{"t": "res", "v": "DRAW"}, {"t": "tot", "line": 2.5, "side": "UNDER"}])]
    return out


def min_odds(low: float) -> float:
    """Plus petite cote qui vaut le coup : au moins 97 % du juste prix, comme dans la liste de Stats."""
    from .prix import FLOOR
    return math.ceil(FLOOR / low * 100 - 1e-9) / 100


def mymatch(events: dict, imps: dict, mps: dict, quotes: list, now: datetime) -> list[dict]:
    """Associations de paris sur un même match, chiffrées sur la grille des scores, pour les principaux matchs du jour."""
    from . import boosts
    sold = defaultdict(dict)                 # même association vendue comme pari ordinaire : vraie cote du bookmaker
    for q in quotes:
        if q.book in TARGETS and q.market in ("RESULT_OVER_UNDER", "RESULT_BOTH_TEAMS_TO_SCORE"):
            k = (q.event, q.market, q.outcome)
            sold[k][q.book] = max(q.odds, sold[k].get(q.book, 0.0))
    rank = {lg: i for i, lg in enumerate(LEAGUE_ORDER)}
    paris = ZoneInfo("Europe/Paris")
    day = lambda d: d.replace(tzinfo=timezone.utc).astimezone(paris).date()
    main = sorted(((eid, e) for eid, e in events.items() if e["start"] > now + timedelta(minutes=5) and eid in (imps or {})),      # prix du marché connu
                  key=lambda x: (day(x[1]["start"]), rank.get(x[1]["league"], 99), x[1]["start"]))[:MYMATCH_MATCHES]
    out = []
    for eid, e in main:
        single = {}
        best = []
        for label, conds in _ideas(e["home"], e["away"]):
            legs = [{"event": eid, "conds": conds}]
            pr = boosts.price(legs, imps or {}, mps or {}, {})
            if pr is None or not 0.2 <= pr["p"] <= 0.7:
                continue
            parts = []
            for c in conds:
                k = json.dumps(c, sort_keys=True)
                if k not in single:
                    one = boosts.price([{"event": eid, "conds": [c]}], imps or {}, mps or {}, {})
                    single[k] = one["p"] if one else None
                parts.append(single[k])
            if None in parts:
                continue
            lift = pr["p"] / math.prod(parts)          # > 1 : les deux paris se renforcent
            same = boosts.same_bet(conds)
            offer = None
            if same and same[0] in ("RESULT_OVER_UNDER", "RESULT_BOTH_TEAMS_TO_SCORE"):
                books = sold.get((eid, same[0], same[3]), {})
                if books:
                    bk, o = max(books.items(), key=lambda x: x[1])
                    offer = {"book": bk, "book_name": TARGETS[bk], "odds": o, "value_low": round(pr["low"] * o - 1, 4),
                             "good": pr["low"] * o >= 1}
            best.append({"event": eid, "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(),
                         "label": label, "prob": round(pr["p"], 4), "prob_low": round(pr["low"], 4), "fair": round(1 / pr["p"], 2),
                         "min_odds": min_odds(pr["low"]), "lift": round(lift, 3), "source": pr["source"], "offer": offer})
        best.sort(key=lambda x: (-(x["offer"] or {}).get("good", False), -x["lift"]))
        out += [x for x in best if x["lift"] > 1.02][:2]
    out.sort(key=lambda x: (-(x["offer"] or {}).get("good", False), -x["lift"]))
    return out[:MAX_MYMATCH]


# ------------------------------------------------------------------ My Match faits avec les paris les mieux payés
# Paris qu'on retrouve dans les My Match des bookmakers et qui ne peuvent pas être remboursés (lignes en ,5).
MM_KIND = {("MATCH_RESULT", "FULL_TIME"): "résultat", ("DOUBLE_CHANCE", "FULL_TIME"): "résultat",
           ("MATCH_RESULT", "FIRST_HALF"): "résultat 1re mi-temps", ("HALF_TIME_RESULT", "FULL_TIME"): "résultat 1re mi-temps",
           ("HALF_TIME_RESULT", "FIRST_HALF"): "résultat 1re mi-temps",
           ("OVER_UNDER", "FULL_TIME"): "buts", ("OVER_UNDER", "FIRST_HALF"): "buts 1re mi-temps",
           ("HALF_TIME_OVER_UNDER", "FULL_TIME"): "buts 1re mi-temps", ("HALF_TIME_OVER_UNDER", "FIRST_HALF"): "buts 1re mi-temps",
           ("HOME_OVER_UNDER", "FULL_TIME"): "buts domicile", ("AWAY_OVER_UNDER", "FULL_TIME"): "buts extérieur",
           ("BOTH_TEAMS_TO_SCORE", "FULL_TIME"): "les deux marquent"}
MM_LEGS, MM_PER_MATCH, MM_SHOW = 3, 1, 3


def mm_kind(c: dict) -> str | None:
    k = MM_KIND.get((c["market"], c.get("period") or "FULL_TIME"))
    if k is None:
        return None
    if "OVER_UNDER" in c["market"]:
        try:
            if abs(float(c["line"]) % 1 - 0.5) > 1e-9:          # ligne entière : remboursable, absente des My Match
                return None
        except (TypeError, ValueError):
            return None
    return k


def _cells(m: np.ndarray, eps: float = 1e-7) -> list[tuple[int, int, float]]:
    return [(int(i), int(j), float(m[i, j])) for i, j in np.argwhere(m > eps)]


def joint(mp, legs: list[dict], cache: dict | None = None) -> float | None:
    """Vraie chance que tous ces paris d'un même match passent ensemble, sur la grille des scores des deux mi-temps
    (règlement identique à celui de Progrès : `learning.outcome_result`)."""
    from .learning import outcome_result
    if not hasattr(mp, "m1") or not hasattr(mp, "m2"):
        return None
    cache = {} if cache is None else cache          # règlement de chaque pari selon le score, gardé d'un appel à l'autre
    memo = [cache.setdefault((id(mp), l["market"], l.get("period") or "FULL_TIME", l.get("line") or "", l.get("outcome") or ""), {}) for l in legs]
    first = [(l.get("period") or "FULL_TIME") == "FIRST_HALF" or l["market"].startswith("HALF_TIME") for l in legs]
    c1, c2 = _cells(mp.m1), _cells(mp.m2)
    win = mass = 0.0
    for h1, a1, p1 in c1:
        for h2, a2, p2 in c2:
            p = p1 * p2
            mass += p
            sc = (h1 + h2, a1 + a2, h1, a1)
            ok = True
            for k, l in enumerate(legs):
                key = (h1, a1) if first[k] else sc[:2]
                r = memo[k].get(key)
                if r is None:
                    r = memo[k][key] = outcome_result(l["market"], l.get("period") or "FULL_TIME", l.get("line") or "", l.get("outcome") or "", sc)
                if r != 1.0:
                    ok = False
                    break
            if ok:
                win += p
    return win / mass if mass > 0 else None


class Grid:
    """Grille des scores de chaque mi-temps selon le marché (`implied`), au format attendu par `joint`."""

    def __init__(self, imp):
        self.m1, self.m2 = np.asarray(imp.fh), np.asarray(imp.sh)


def price_mymatch(cands: list[dict], events: dict, imps: dict, now: datetime) -> list[dict]:
    """My Match de 2 ou 3 paris bien payés sur un même match, chez un même bookmaker.

    La vraie chance commune vient de la grille des scores du marché (les paris liés ne se multiplient pas), recalée sur le prix direct
    de chaque pari. Le bookmaker calcule sa cote à la demande : l'utilisateur la compare à la cote minimale affichée."""
    from . import implied
    pool = defaultdict(list)
    for c in cands:
        if c["ret"] >= LEG_FLOOR and c["book"] in TARGETS and mm_kind(c) and c["event"] in imps:
            pool[(c["event"], c["book"])].append(c)
    found, cache, grids = [], {}, {}
    for (eid, book), L in pool.items():
        e = events.get(eid)
        if e is None or e["start"] <= now + timedelta(minutes=5):
            continue
        grid = grids.setdefault(eid, Grid(imps[eid]))
        L = sorted(L, key=lambda c: -c["ret"])[:8]
        for n in range(2, MM_LEGS + 1):
            for legs in combinations(L, n):
                if len({mm_kind(c) for c in legs}) < n:
                    continue
                pj = joint(grid, legs, cache)
                raw = [implied.prob(imps[eid], c["market"], c.get("period") or "FULL_TIME", c.get("line") or "", c.get("outcome") or "") for c in legs]
                if pj is None or any(not r for r in raw) or pj <= 0:
                    continue
                p = min(0.99, pj * math.prod(c["prob"] / r for c, r in zip(legs, raw)))
                if p >= 0.95 * min(c["prob"] for c in legs):                                  # un pari contient l'autre : sans intérêt
                    continue
                if not 0.08 <= p <= 0.85:
                    continue
                found.append((math.prod(c["ret"] for c in legs), book, eid, legs, p, p * math.prod(c["prob_low"] / c["prob"] for c in legs),
                              math.prod(c["odds"] for c in legs)))
    found.sort(key=lambda x: -x[0])
    out, seen, per_match = [], set(), defaultdict(int)
    for ret, book, eid, legs, p, low, singles in found:
        key = frozenset((mm_kind(c), c.get("outcome")) for c in legs)      # même idée à une autre ligne ou un autre bookmaker : déjà vue
        if (eid, key) in seen or per_match[eid] >= MM_PER_MATCH:
            continue
        seen.add((eid, key))
        per_match[eid] += 1
        e = events[eid]
        out.append({"event": eid, "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(),
                    "book": book, "book_name": TARGETS[book], "from_price": True,
                    "label": " + ".join(c["label"] for c in legs), "legs": [_leg(c) for c in legs],
                    "prob": round(p, 4), "prob_low": round(low, 4), "fair": round(1 / p, 2), "min_odds": min_odds(low),
                    "singles": round(singles, 2), "lift": round(p / math.prod(c["prob"] for c in legs), 3), "ret": round(ret, 4)})
        if len(out) >= MM_SHOW:
            break
    return out


def daily(events: dict, quotes: list, stat_mps: dict, applier, imps: dict, all_mps: dict, now: datetime) -> dict:
    """Tout l'onglet Combinés : combinés et My Match faits avec les paris les mieux payés, et My Match courants des principaux
    matchs, sur les prochains jours de match."""
    from . import prix
    evs = horizon(events, now)
    cands, info = prix.candidates(quotes, evs, stat_mps, applier, imps, now, floor=LEG_FLOOR, odds=LEG_ODDS, per_book=True, age_h=MAX_AGE_H)
    combos = build(cands, now)
    mm = price_mymatch(cands, evs, imps or {}, now)
    taken = {x["event"] for x in mm}
    ideas = [x for x in mymatch(evs, imps, all_mps, quotes, now) if x["event"] not in taken or (x["offer"] or {}).get("good")]
    paris = ZoneInfo("Europe/Paris")
    days = sorted({e["start"].replace(tzinfo=timezone.utc).astimezone(paris).date().isoformat() for e in evs.values()})
    best = defaultdict(float)
    for c in cands:
        best[c["event"]] = max(best[c["event"]], c["ret"])
    return {"combines": combos, "mymatch": mm + ideas[:max(0, MAX_MYMATCH - len(mm))],
            "combines_info": {"jours": days, "matchs": len(evs), "matchs_payés": len(best), "jugés": sum(v["ref"] is not None for v in info.values()),
                              "meilleurs": sorted((round(v, 3) for v in best.values()), reverse=True)[:5]}}


# ------------------------------------------------------------------ suivi, pour Progrès
# Depuis le 16 décembre 2026 (demande de l'utilisateur : un onglet Combinés dans Progrès), les combinés sont gardés tels
# qu'ils étaient affichés : tant que leur premier match n'a pas commencé, ils suivent l'onglet à chaque passage (ajoutés,
# mis à jour, retirés) ; au coup d'envoi du premier match, ils restent tels qu'au dernier passage. Avant, chaque combiné
# affiché un moment était gardé, même retiré ensuite (`shown` vide : jours reconstitués, signalés dans Progrès).
def _columns(con) -> None:
    con.executescript(SCHEMA)
    have = {r["name"] for r in db.rows(con, "PRAGMA table_info(c_combos)")}
    for col, kind in (("first_start", "TEXT"), ("shown", "INTEGER"), ("seen_at", "TEXT")):
        if col not in have:
            con.execute(f"ALTER TABLE c_combos ADD COLUMN {col} {kind}")


def record(con, combos: list[dict], now: datetime) -> int:
    _columns(con)
    n, ids, soon = 0, [], (now + timedelta(minutes=5)).isoformat()
    for c in combos:
        ids.append(c["id"])
        legs = json.dumps(c["legs"], ensure_ascii=False)
        last = max(l["start"] for l in c["legs"])
        n += con.execute("INSERT OR IGNORE INTO c_combos(id, day, book, odds, prob, prob_low, stake_pct, legs, first_at, last_start,"
                         " first_start, shown, seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?)",
                         (c["id"], c["first_start"][:10], c["book"], c["odds"], c["prob"], c["prob_low"], c["stake_pct"], legs,
                          now.isoformat(), last, c["first_start"], now.isoformat())).rowcount
        con.execute("UPDATE c_combos SET odds=?, prob=?, prob_low=?, stake_pct=?, legs=?, last_start=?, first_start=?, shown=1, seen_at=?"
                    " WHERE id=? AND settled_at IS NULL AND (first_start IS NULL OR first_start > ?)",
                    (c["odds"], c["prob"], c["prob_low"], c["stake_pct"], legs, last, c["first_start"], now.isoformat(), c["id"], soon))
    # retiré de l'onglet avant le coup d'envoi de son premier match : il n'a pas été « proposé »
    marks = ",".join("?" * len(ids)) or "''"
    con.execute(f"DELETE FROM c_combos WHERE shown = 1 AND first_start > ? AND id NOT IN ({marks})", (soon, *ids))
    con.commit()
    return n


def pending(con, now: datetime) -> set[str]:
    _columns(con)
    out = set()
    for r in db.rows(con, "SELECT legs FROM c_combos WHERE settled_at IS NULL AND last_start < ?", ((now - timedelta(hours=3)).isoformat(),)):
        out |= {l["event"] for l in json.loads(r["legs"])}
    return out


def settle(con, scores: dict, now: datetime) -> int:
    """Combiné gagné si toutes ses sélections passent ; une sélection remboursée compte pour une cote de 1."""
    from .learning import GIVE_UP_DAYS, outcome_result
    _columns(con)
    n = 0
    for r in db.rows(con, "SELECT * FROM c_combos WHERE settled_at IS NULL AND last_start < ?", ((now - timedelta(hours=3)).isoformat(),)):
        legs = json.loads(r["legs"])
        res = []
        for l in legs:
            sc = scores.get(l["event"])
            res.append(None if sc is None else outcome_result(l["market"], l["period"] or "FULL_TIME", l["line"] or "", l["outcome"] or "", sc))
        if None in res:
            if datetime.fromisoformat(r["last_start"]) < now - timedelta(days=GIVE_UP_DAYS):
                con.execute("UPDATE c_combos SET settled_at=? WHERE id=?", (now.isoformat(), r["id"]))
            continue
        lost = any(x == 0 for x in res)
        payout = 0.0 if lost else math.prod(l["odds"] if x == 1 else 1.0 for l, x in zip(legs, res))
        legs = [{**l, "r": x} for l, x in zip(legs, res)]            # résultat de chaque sélection, affiché dans Progrès
        con.execute("UPDATE c_combos SET result=?, payout=?, legs=?, settled_at=? WHERE id=?",
                    (0.0 if lost else 1.0, payout, json.dumps(legs, ensure_ascii=False), now.isoformat(), r["id"]))
        n += 1
    con.commit()
    return n


def past(con, now: datetime, days: int = 30) -> list[dict]:
    """Combinés proposés dont le premier match a commencé (30 derniers jours), du plus récent au plus ancien, pour Progrès.
    d : coup d'envoi du premier match ; o : cote ; p : chance calculée ; r : 1 passé, 0 perdu, None en attente ;
    g : gain pour 1 € misé (remboursement d'une sélection compris) ; a : jour reconstitué ; legs : sélections et résultats."""
    from . import cloture
    from .boosts import NAMES
    _columns(con)
    out, last = [], cloture.table(con)
    for r in db.rows(con, "SELECT * FROM c_combos WHERE COALESCE(first_start, day) >= ? ORDER BY COALESCE(first_start, day) DESC",
                     ((now - timedelta(days=days)).isoformat()[:10],)):
        legs = json.loads(r["legs"] or "[]")
        first = r["first_start"] or min((l["start"] for l in legs), default=r["day"])
        # montré une fois réglé ; sans résultat 24 h après son dernier match, seulement parce que c'est une panne
        if first > now.isoformat() or (r["result"] is None and (r["last_start"] or first) > (now - timedelta(hours=24)).isoformat()):
            continue
        if r["settled_at"] and r["result"] is None:          # sans résultat après 10 jours : invérifiable, pas compté
            continue
        out.append({"id": r["id"], "d": first, "b": NAMES.get(r["book"], TARGETS.get(r["book"], r["book"])), "o": r["odds"],
                    "p": r["prob"], "r": r["result"], "g": None if r["result"] is None else round((r["payout"] or 0) - 1, 4),
                    **({"a": 1} if not r["shown"] else {}), **({"n": 1} if legs and legs[0].get("ret") else {}),      # n : choisi par le prix
                    "c": round(math.prod(1 + x for x in cl) - 1, 4) if (cl := [cloture.clv(last, l) for l in legs]) and None not in cl else None,
                    "legs": [{"m": l.get("match"), "l": l.get("label"), "o": l.get("odds"), "d": l.get("start"), "r": l.get("r")}
                             for l in legs]})
    return out
