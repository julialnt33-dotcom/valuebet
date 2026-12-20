"""Diagnostic 3 (branche de travail) : la nouvelle règle de Stats (prix d'abord) rejouée sur les paris suivis. Totaux seulement."""
from __future__ import annotations

import math
import warnings
from collections import defaultdict
from pathlib import Path

import numpy as np

from valuebet import board_engine, cloud, coffre, db, implied, learning, stats_picks as S
from valuebet.diag import corr, pnl
from valuebet.diag2 import ev_se
from valuebet.oddsmaker import stretch, tracker
from valuebet.stats_track import paris_day

warnings.filterwarnings("ignore")
lg, sg = S._logit, S._sig


def choose(L, floor, per=2, cap=6.0, limit=10, hi=0.35, lo=-0.2, key="ret"):
    out, ev, n = [], defaultdict(list), defaultdict(int)
    for c in sorted(L, key=lambda c: -c[key]):
        if c["ret"] < floor or c["odds"] > cap or n[c["day"]] >= limit or len(ev[c["event"]]) >= per:
            continue
        rs = [corr(c, x) for x in ev[c["event"]]]
        if any(r is None or r > hi or r < lo for r in rs):
            continue
        ev[c["event"]].append(c)
        n[c["day"]] += 1
        out.append(c)
    return out


def show(n, X, days):
    Y = [c for c in X if c["r"] is not None]
    C = [c["clv"] for c in X if c["clv"] is not None]
    if not Y:
        print(f"{n} : {len(X)} proposés, 0 réglé")
        return
    m, se, k = ev_se([pnl(c["odds"], c["r"]) for c in Y], [c["event"] for c in Y])
    g = defaultdict(float)
    for c in Y:
        g[c["day"]] += pnl(c["odds"], c["r"]) * 5
    print(f"{n} : {len(X)} proposés ({len(X) / max(1, days):.1f}/jour), {len(Y)} réglés sur {k} matchs, gagnés {sum(c['r'] == 1 for c in Y)}, rendement {m * 100:+.1f} % ± {se * 100:.0f}, "
          f"total 5 € {sum(g.values()):+.1f} €, jours + {sum(v > 0 for v in g.values())} / - {sum(v < 0 for v in g.values())}, cote moy. {np.mean([c['odds'] for c in X]):.2f}, "
          f"attendu {(np.mean([c['ret'] for c in X]) - 1) * 100:+.1f} %" + (f", clôture {np.mean(C) * 100:+.1f} % ({len(C)})" if C else ""))


def replay(con):
    print("== 1. Nouvelle règle rejouée sur les pronostics suivis")
    R = db.rows(con, "SELECT * FROM c_track WHERE COALESCE(boost,0)=0 AND p_sharp IS NOT NULL")
    best = {}
    for r in R:
        k = (r["event"], r["market"], r["period"], r["line"], r["outcome"])
        if k not in best or r["odds"] > best[k]["odds"]:
            best[k] = r
    for w in (0.0, 0.1, 0.2):
        P = []
        for r in best.values():
            p = r["p_sharp"] if not r["p_model"] else sg((1 - w) * lg(r["p_sharp"]) + w * lg(r["p_model"]))
            P.append({"event": r["event"], "day": paris_day(r["start"]), "of": "team", "market": r["market"], "period": r["period"] or "FULL_TIME", "line": r["line"] or "",
                      "outcome": r["outcome"] or "", "odds": r["odds"], "ret": r["odds"] * p, "pm": r["p_model"], "r": r["won"],
                      "clv": None if r["clv"] is None else max(-.5, min(1, r["clv"]))})
        days = len({c["day"] for c in P})
        if w == 0:
            print(f"{len(P)} paris avec Pinnacle, {days} jours")
        for fl in (0.93, 0.95, 0.96, 0.97, 0.98, 1.0):
            for cap in (3.0, 6.0):
                show(f"poids {w}, retour ≥ {fl}, cote ≤ {cap}", choose(P, fl, cap=cap), days)
        Q = [c for c in P if c["pm"] and c["odds"] * c["pm"] > 1]
        for fl in (0.95, 0.97):
            show(f"poids {w}, retour ≥ {fl}, cote ≤ 6, modèle d'accord", choose(Q, fl), days)
            show(f"poids {w}, retour ≥ {fl}, cote ≤ 6, 5 par match sans filtre", choose(P, fl, per=5, hi=9, lo=-9), days)


def today(con):
    print("== 2. Matchs du jour (commencés compris) : combien de paris")
    now = cloud.utcnow()
    idx = cloud.load_index(con)
    day = paris_day(now.isoformat())
    E = {r["id"]: r for r in db.rows(con, "SELECT * FROM c_events") if paris_day(r["start"]) == day}
    Q = [q for q in db.rows(con, "SELECT * FROM c_quotes") if q["event"] in E and q["fetched_at"] <= E[q["event"]]["start"]]
    from valuebet.boards import Quote
    qs = [Quote(q["event"], q["book"], q["market"], q["period"], q["line"], q["outcome"], q["label"], q["odds"], q["fetched_at"]) for q in Q]
    from datetime import datetime
    ev = {k: {"home": e["home"], "away": e["away"], "league": e["league"], "start": datetime.fromisoformat(e["start"])} for k, e in E.items()}
    nv = board_engine.no_vig(qs)
    imps = cloud.implied_models(con, qs)
    mps = cloud.matrices(con, idx, ev)
    sharp = defaultdict(dict)
    at = defaultdict(str)
    for q in qs:
        at[(q.event, q.book)] = max(at[(q.event, q.book)], q.fetched_at)
    for sel, b in nv.items():
        if board_engine.SHARP in b:
            sharp[sel[0]][sel[1:]] = b[board_engine.SHARP]
    print(f"{len(ev)} matchs, {len({q.event for q in qs})} avec cotes, {len(sharp)} avec Pinnacle")
    h = lambda a, b: (datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds() / 3600
    print("âge de Pinnacle au coup d'envoi (h) :", sorted(round(h(E[e]["start"], at[(e, board_engine.SHARP)]), 1) for e in sharp))
    print("âge des bookmakers au coup d'envoi (h) :", {b: sorted(round(h(E[e]["start"], t), 1) for (e, bb), t in at.items() if bb == b) for b in board_engine.TARGETS})
    P = []
    best = {}
    for q in qs:
        if q.book in board_engine.TARGETS and 1.05 < q.odds <= 15 and (q.sel not in best or q.odds > best[q.sel].odds):
            best[q.sel] = q
    for sel, q in best.items():
        p, k = nv.get(sel, {}).get(board_engine.SHARP), "pin"
        if p is None and sharp.get(sel[0]):
            p = implied.derived((imps or {}).get(sel[0]), sharp[sel[0]], *sel[1:])
        if p is None:
            v = [x for b, x in nv.get(sel, {}).items() if b in board_engine.TARGETS and b != q.book]
            p, k = (sum(v) / len(v), "autres") if v else (None, "")
        if p is None or q.market in learning.UNSETTLEABLE or q.market in board_engine.PLAYER_MARKETS:
            continue
        P.append({"event": q.event, "day": day, "of": "team", "market": q.market, "period": q.period or "FULL_TIME", "line": q.line or "", "outcome": q.outcome or "", "odds": q.odds,
                  "ret": q.odds * p, "r": None, "clv": None, "k": k, "lg": E[q.event]["league"]})
    for fl in (0.94, 0.95, 0.96, 0.97, 0.98, 1.0):
        X = choose(P, fl, limit=99)
        print(f"retour ≥ {fl} : {len(X)} paris sur {len({c['event'] for c in X})} matchs, Pinnacle {sum(c['k'] == 'pin' for c in X)}, types {dict((t, sum(tracker.group(c['market'], c['period']) == t for c in X)) for t in {tracker.group(c['market'], c['period']) for c in X})}")


if __name__ == "__main__":
    coffre.restore(Path("live"))
    con = db.connect("live/state.db")
    for f in (replay, today):
        try:
            f(con)
        except Exception as e:
            import traceback
            print("ERREUR", f.__name__, type(e).__name__, str(e)[:200], traceback.format_exc().splitlines()[-4:])
