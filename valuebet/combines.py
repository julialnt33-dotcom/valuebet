"""Combinés du jour (onglet « Combinés », demande de l'utilisateur du 14 décembre 2026).

Ce qui rend un combiné intéressant, ou non :
- Sur des matchs différents, la cote d'un combiné est le produit des cotes et sa chance le produit des chances. Son
  espérance est donc le produit des espérances : une seule sélection perdante à long terme fait baisser tout le combiné,
  et la marge du bookmaker se multiplie avec le nombre de sélections. Un combiné n'a d'intérêt que si **chaque**
  sélection a un avantage.
- Mesuré sur 240 paris Stats réglés (14 décembre) : les paris « sûrs » (avantage prudent suffisant) ont rapporté
  +37 % à mise égale (69 gagnés pour 61 prévus), les « moins sûrs » ont perdu 22 %, et l'avis de Pinnacle n'a pas
  départagé les gagnants des perdants. Les sélections viennent donc des seuls paris « sûrs » de l'onglet Stats ; Pinnacle
  est affiché pour information.
- Un combiné se joue chez un seul bookmaker : toutes ses sélections sont prises chez le même, à sa cote. Une sélection
  par match (deux paris d'un même match ne sont pas indépendants : ce sont des « My Match », traités à part).
- Classement : croissance attendue de la bankroll avec la mise de Kelly, calculée sur la chance prudente. Ce critère
  pèse le gain espéré contre le risque de tout perdre : il préfère en général 2 ou 3 sélections, une plus grosse cote
  ne passant devant que si son avantage grossit plus vite que son risque. Mise conseillée : 1/4 de Kelly, 1 % au plus.

My Match (plusieurs paris sur un même match) : les bookmakers les chiffrent à la demande, leur cote n'est pas relevée.
Pour les principaux matchs, l'outil calcule la vraie chance de quelques associations courantes (les paris liés se
renforcent : une équipe qui gagne marque souvent plus) sur la grille des scores (Pinnacle reconstitué, sinon nos
statistiques), et donne la cote à partir de laquelle le jouer. Quand le bookmaker vend la même association comme un
pari ordinaire (« résultat et total », « résultat et les deux marquent »), sa vraie cote est jugée directement.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import combinations

from . import db
from .board_engine import TARGETS
from .stats_picks import _logit, _sig, need

MAX_LEGS = 6           # aucune limite demandée : au-delà, la chance devient infime et la croissance retombe toujours
POOL = 12              # meilleures sélections par bookmaker essayées (12 parmi 6 sélections au plus : 2 500 combinés)
SHOW = 6               # combinés affichés
PER_LEG = 2            # une même sélection dans 2 combinés affichés au plus (variété)
KELLY, MAX_STAKE = 0.25, 0.01
BIG_ODDS = 8.0         # un combiné « grosse cote » est ajouté s'il a un avantage et n'est pas déjà dans la liste

LEAGUE_ORDER = ["soccer_uefa_champs_league", "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
                "soccer_france_ligue_one", "soccer_germany_bundesliga", "soccer_uefa_europa_league"]
MAX_MYMATCH, MYMATCH_MATCHES = 6, 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_combos (id TEXT PRIMARY KEY, day TEXT, book TEXT, odds REAL, prob REAL, prob_low REAL,
  stake_pct REAL, legs TEXT, first_at TEXT, last_start TEXT, result REAL, payout REAL, settled_at TEXT);
"""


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
    return {k: c.get(k) for k in ("event", "match", "league", "start", "label", "market", "period", "line", "outcome", "odds",
                                  "prob", "prob_low", "pinnacle", "type", "model")}


def build(cands: list[dict], now: datetime) -> list[dict]:
    """Les combinés les plus intéressants du jour, à partir des paris Stats de chaque bookmaker (`candidates(per_book=True)`)."""
    by_book = defaultdict(list)
    for c in cands:
        if c.get("solid") and not c.get("wild") and c["book"] in TARGETS:
            by_book[c["book"]].append(c)
    found = []
    for book, L in by_book.items():
        best, per_event = [], defaultdict(int)
        for c in sorted(L, key=lambda c: -c["score"]):        # la sélection la plus intéressante d'abord ; 2 par match au plus
            if per_event[c["event"]] < 2:
                per_event[c["event"]] += 1
                best.append(c)
            if len(best) >= POOL:
                break
        for n in range(2, MAX_LEGS + 1):
            for legs in combinations(best, n):
                if len({c["event"] for c in legs}) < n:
                    continue
                odds = math.prod(c["odds"] for c in legs)
                p, low = math.prod(c["prob"] for c in legs), math.prod(c["prob_low"] for c in legs)
                g, f = growth(low, odds)
                if g <= 0:
                    continue
                found.append((g, f, book, legs, odds, p, low))
    found.sort(key=lambda x: -x[0])
    out, used, seen = [], defaultdict(int), set()

    def take(x, big=False):
        g, f, book, legs, odds, p, low = x
        key = frozenset((c["event"], c["label"]) for c in legs)        # mêmes sélections chez un autre bookmaker : déjà vu
        if key in seen or any(used[(c["event"], c["label"])] >= PER_LEG for c in legs):
            return False
        seen.add(key)
        for c in legs:
            used[(c["event"], c["label"])] += 1
        pins = [c["odds"] * c["pinnacle"] for c in legs if c.get("pinnacle")]
        cid = hashlib.sha1(json.dumps([book] + sorted(f"{c['event']}|{c['label']}" for c in legs)).encode()).hexdigest()[:12]
        out.append({"id": cid, "book": book, "book_name": TARGETS[book], "odds": round(odds, 2), "prob": round(p, 4), "prob_low": round(low, 4),
                    "value": round(p * odds - 1, 4), "value_low": round(low * odds - 1, 4), "growth": round(g, 6),
                    "stake_pct": round(min(MAX_STAKE, KELLY * f), 4), "min_odds": round(1.02 / low, 2),
                    "pinnacle_value": round(math.prod(pins) - 1, 4) if len(pins) == len(legs) else None,
                    "first_start": min(c["start"] for c in legs), "big": big,
                    "legs": [_leg(c) for c in sorted(legs, key=lambda c: c["start"])]})
        return True

    for x in found:
        if len(out) >= SHOW:
            break
        take(x)
    if not any(c["odds"] >= BIG_ODDS for c in out):
        for x in found:
            if x[4] >= BIG_ODDS and take(x, big=True):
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
    """Plus petite cote pour laquelle le pari est « sûr » (même exigence que l'onglet Stats)."""
    o = 1.02 / low
    for _ in range(30):
        nxt = (1 + need(o)) / low
        if abs(nxt - o) < 1e-4:
            break
        o = nxt
    return round(o, 2)


def mymatch(events: dict, imps: dict, mps: dict, quotes: list, now: datetime) -> list[dict]:
    """Associations de paris sur un même match, chiffrées sur la grille des scores, pour les principaux matchs du jour."""
    from . import boosts
    sold = defaultdict(dict)                 # même association vendue comme pari ordinaire : vraie cote du bookmaker
    for q in quotes:
        if q.book in TARGETS and q.market in ("RESULT_OVER_UNDER", "RESULT_BOTH_TEAMS_TO_SCORE"):
            k = (q.event, q.market, q.outcome)
            sold[k][q.book] = max(q.odds, sold[k].get(q.book, 0.0))
    rank = {lg: i for i, lg in enumerate(LEAGUE_ORDER)}
    main = sorted(((eid, e) for eid, e in events.items() if e["start"] > now + timedelta(minutes=5) and (eid in (imps or {}) or eid in (mps or {}))),
                  key=lambda x: (rank.get(x[1]["league"], 99), x[1]["start"]))[:MYMATCH_MATCHES]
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
                             "good": pr["low"] * o - 1 >= need(o)}
            best.append({"event": eid, "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(),
                         "label": label, "prob": round(pr["p"], 4), "prob_low": round(pr["low"], 4), "fair": round(1 / pr["p"], 2),
                         "min_odds": min_odds(pr["low"]), "lift": round(lift, 3), "source": pr["source"], "offer": offer})
        best.sort(key=lambda x: (-(x["offer"] or {}).get("good", False), -x["lift"]))
        out += [x for x in best if x["lift"] > 1.02][:2]
    out.sort(key=lambda x: (-(x["offer"] or {}).get("good", False), -x["lift"]))
    return out[:MAX_MYMATCH]


# ------------------------------------------------------------------ suivi (pas encore dans Progrès)
def record(con, combos: list[dict], now: datetime) -> int:
    con.executescript(SCHEMA)
    n = 0
    for c in combos:
        n += con.execute("INSERT OR IGNORE INTO c_combos(id, day, book, odds, prob, prob_low, stake_pct, legs, first_at, last_start)"
                         " VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (c["id"], c["first_start"][:10], c["book"], c["odds"], c["prob"], c["prob_low"], c["stake_pct"],
                          json.dumps(c["legs"], ensure_ascii=False), now.isoformat(), max(l["start"] for l in c["legs"]))).rowcount
    con.commit()
    return n


def pending(con, now: datetime) -> set[str]:
    con.executescript(SCHEMA)
    out = set()
    for r in db.rows(con, "SELECT legs FROM c_combos WHERE settled_at IS NULL AND last_start < ?", ((now - timedelta(hours=3)).isoformat(),)):
        out |= {l["event"] for l in json.loads(r["legs"])}
    return out


def settle(con, scores: dict, now: datetime) -> int:
    """Combiné gagné si toutes ses sélections passent ; une sélection remboursée compte pour une cote de 1."""
    from .learning import outcome_result
    con.executescript(SCHEMA)
    n = 0
    for r in db.rows(con, "SELECT * FROM c_combos WHERE settled_at IS NULL AND last_start < ?", ((now - timedelta(hours=3)).isoformat(),)):
        legs = json.loads(r["legs"])
        res = []
        for l in legs:
            sc = scores.get(l["event"])
            res.append(None if sc is None else outcome_result(l["market"], l["period"] or "FULL_TIME", l["line"] or "", l["outcome"] or "", sc))
        if None in res:
            if datetime.fromisoformat(r["last_start"]) < now - timedelta(days=10):
                con.execute("UPDATE c_combos SET settled_at=? WHERE id=?", (now.isoformat(), r["id"]))
            continue
        lost = any(x == 0 for x in res)
        payout = 0.0 if lost else math.prod(l["odds"] if x == 1 else 1.0 for l, x in zip(legs, res))
        con.execute("UPDATE c_combos SET result=?, payout=?, settled_at=? WHERE id=?",
                    (0.0 if lost else 1.0, payout, now.isoformat(), r["id"]))
        n += 1
    con.commit()
    return n
