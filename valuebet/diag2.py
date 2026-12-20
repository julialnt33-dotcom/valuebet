"""Diagnostic 2 (branche de travail) : la piste « chance ancrée sur le marché ». Totaux seulement."""
from __future__ import annotations

import math
import warnings
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from valuebet import cloud, coffre, db, stats_picks as S
from valuebet.learning import outcome_result
from valuebet.oddsmaker import model as M, service as om, stretch, tracker, tune

warnings.filterwarnings("ignore")
sig = lambda z: 1 / (1 + np.exp(-z))
L_ = lambda p: np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6)))


def ev_se(g, ev):
    """Rendement moyen et marge d'erreur, les paris d'un même match comptés ensemble."""
    d = defaultdict(lambda: [0.0, 0])
    for x, e in zip(g, ev):
        d[e][0] += x
        d[e][1] += 1
    m = sum(g) / len(g)
    s = math.sqrt(sum((a - m * n) ** 2 for a, n in d.values())) / len(g)
    return m, s, len(d)


def track(con):
    print("== 1. Pronostics suivis de l'ancien mélange (c_track) : résultat et valeur face à la clôture")
    R = db.rows(con, "SELECT * FROM c_track WHERE COALESCE(boost,0)=0 ORDER BY first_at")
    seen, U = set(), []
    for r in R:
        k = (r["event"], r["market"], r["period"], r["line"], r["outcome"])
        if k not in seen:
            seen.add(k)
            U.append(r)
    print(f"{len(R)} lignes, {len(U)} paris différents, {len({r['event'] for r in U})} matchs")

    def line(n, X):
        Y = [r for r in X if r["won"] is not None]
        C = [max(-.5, min(1, r["clv"])) for r in X if r["clv"] is not None]
        if len(Y) < 10:
            print(f"{n} : {len(Y)} réglés, {len(C)} clôturés" + (f", clôture {np.mean(C) * 100:+.1f} %" if C else ""))
            return
        m, s, k = ev_se([(r["odds"] - 1) if r["won"] else -1 for r in Y], [r["event"] for r in Y])
        print(f"{n} : {len(Y)} réglés ({k} matchs), gagnés {sum(r['won'] for r in Y):.0f}, prévus {sum(r['prob'] for r in Y):.1f}, 1/cote {sum(1 / r['odds'] for r in Y):.1f}, rendement {m * 100:+.1f} % ± {s * 100:.0f}"
              + (f", clôture {np.mean(C) * 100:+.1f} % ({len(C)})" if C else ""))
    line("tout", U)
    for c in sorted({r["cat"] for r in U if r["cat"]}):
        line(c, [r for r in U if r["cat"] == c])
    P = [r for r in U if r["p_sharp"]]
    for a, b in ((-9, -.1), (-.1, -.05), (-.05, -.02), (-.02, 0), (0, .02), (.02, .05), (.05, .1), (.1, 9)):
        line(f"cote × Pinnacle − 1 entre {a} et {b}", [r for r in P if a <= r["odds"] * r["p_sharp"] - 1 < b])
    for a, b in ((-.02, 0), (0, .02), (.02, .05), (.05, 9)):
        line(f"  et cote ≤ 3, {a} à {b}", [r for r in P if a <= r["odds"] * r["p_sharp"] - 1 < b and r["odds"] <= 3])


def coming(con):
    print("== 2. Matchs à venir : combien de paris selon le poids du modèle")
    from valuebet import board_engine, implied, learning
    idx = cloud.load_index(con)
    now = cloud.utcnow()
    cloud.notify = lambda *a, **k: False
    res = cloud.compute(con, idx, learning.Learner(db.kv_get(con, "c_learning")))
    events, mps, quotes, imps = res.pop("_om")
    nv = board_engine.no_vig(quotes)
    sharp_ev = defaultdict(dict)
    for sel, b in nv.items():
        if board_engine.SHARP in b:
            sharp_ev[sel[0]][sel[1:]] = b[board_engine.SHARP]

    def ref(sel):
        p = nv.get(sel, {}).get(board_engine.SHARP)
        if p is None and sharp_ev.get(sel[0]):
            p = implied.derived((imps or {}).get(sel[0]), sharp_ev[sel[0]], *sel[1:])
        return p
    s = float((db.kv_get(con, "om_stretch") or {}).get("s") or 0)
    sm = stretch.apply(con, events, s, mps)
    best = {}
    for q in quotes:
        e = events.get(q.event)
        if q.book in board_engine.TARGETS and e and 1.05 < q.odds <= 15 and q.event in sm and now < e["start"] < now + timedelta(days=4):
            if q.sel not in best or q.odds > best[q.sel].odds:
                best[q.sel] = q
    rows = []
    for sel, q in best.items():
        e = events[q.event]
        p = sm[q.event].prob(q.market, q.period, q.line, q.outcome, e["home"], e["away"])
        r, kind = ref(sel), "pin"
        if r is None:
            v = [x for b, x in nv.get(sel, {}).items() if b in board_engine.TARGETS]
            r, kind = (sum(v) / len(v), "cons") if len(v) >= 2 else (None, "")
        if p and r:
            rows.append((q.event, e["start"].date().isoformat(), tracker.group(q.market, q.period), p, r, q.odds, kind, e["league"], q.book))
    D = pd.DataFrame(rows, columns=["ev", "day", "g", "p", "r", "o", "k", "lg", "b"])
    print(f"{len(D)} paris comparables sur {D.ev.nunique()} matchs (référence Pinnacle {sum(D.k == 'pin')}, autres bookmakers {sum(D.k == 'cons')}) ; retour moyen selon la référence {((D.o * D.r).mean() - 1) * 100:+.1f} %")
    for k in ("pin", "cons"):
        X = D[D.k == k]
        if len(X):
            print(k, "retour selon la référence, quantiles 50/90/95/99 % :", [round(float(x), 3) for x in np.quantile(X.o * X.r, [.5, .9, .95, .99])])
    for w in (0, .1, .2, .3, .5):
        pb = sig((1 - w) * L_(D.r) + w * L_(D.p))
        for th in (-.03, -.01, 0, .02, .04):
            X = D[(pb * D.o - 1 >= th)]
            print(f"poids {w}, avantage ≥ {th} : {len(X)} paris sur {X.ev.nunique()} matchs, par jour {X.groupby('day').size().to_dict()}, réf. Pinnacle {sum(X.k == 'pin')}")


def history(con):
    print("== 3. Test sur le passé détaillé")
    s = float((db.kv_get(con, "om_stretch") or {}).get("s") or 0)
    cfg = om.config(con)
    now = pd.Timestamp(cloud.utcnow())
    bets = []
    for league, df in om._frames(cloud.ALL_LEAGUES).items():
        df = df.dropna(subset=["home", "away", "hg", "ag"]).sort_values("date")
        t = now - pd.Timedelta(days=860)
        while t < now:
            nxt = t + pd.Timedelta(days=7)
            week = df[(df["date"] >= t) & (df["date"] < nxt)]
            if len(week):
                try:
                    m = M.MatchModel(cfg).fit(df, ref_date=t)
                except ValueError:
                    m = None
                for i, r in week.iterrows():
                    if m is None or not (m.knows(r["home"]) and m.knows(r["away"])):
                        continue
                    mp = stretch.stretched(m, r["home"], r["away"], s)
                    sc = (int(r["hg"]), int(r["ag"]), None, None)
                    for mk, ln, outs, cols, pre in (("MATCH_RESULT", "", ("HOME", "DRAW", "AWAY"), ("H", "D", "A"), "PS"),
                                                    ("OVER_UNDER", "2.5", ("OVER", "UNDER"), (">2.5", "<2.5"), "P")):
                        g = lambda p: [r.get(f"{p}{c}") for c in cols]
                        av, mx, b3 = g("Avg"), g("Max"), g("B365")
                        nva, nvp = tune._nv(*av), tune._nv(*g(pre))
                        nvc = tune._nv(*g(pre + "C")) or tune._nv(*g("AvgC"))
                        if not nva or any(x is None or x != x for x in mx + b3):
                            continue
                        for j, o in enumerate(outs):
                            p = mp.prob(mk, "FULL_TIME", ln, o)
                            if p:
                                bets.append((mk, p, nva[j], nvp[j] if nvp else np.nan, nvc[j] if nvc else np.nan, float(av[j]), float(mx[j]), float(b3[j]),
                                             outcome_result(mk, "FULL_TIME", ln, o, sc), r["date"], f"{league}{i}{r['home']}"))
            t = nxt
    B = pd.DataFrame(bets, columns=["mk", "p", "nva", "nvp", "nvc", "avg", "max", "b3", "r", "date", "ev"])
    B["mid"] = (B.avg + B["max"]) / 2
    cut = B.date.quantile(.55)
    print(f"{B.ev.nunique()} matchs du {str(B.date.min())[:10]} au {str(B.date.max())[:10]}, Pinnacle présent {B.nvp.notna().mean():.2f}, clôture {B.nvc.notna().mean():.2f}")

    def out(n, X, pr):
        if len(X) < 40:
            print(f"{n} : {len(X)} paris")
            return
        g = np.where(X.r == 1, X[pr] - 1, -1.0)
        m, se, k = ev_se(list(g), list(X.ev))
        c = X[X.nvc.notna()]
        a, b = g[(X.date < cut).values], g[(X.date >= cut).values]
        print(f"{n} : {len(X)} paris ({k} matchs), rendement {m * 100:+.1f} % ± {se * 100:.1f} (1re partie {a.mean() * 100 if len(a) else 0:+.1f}, 2e {b.mean() * 100 if len(b) else 0:+.1f}), face à la clôture {((c[pr] * c.nvc).mean() - 1) * 100:+.1f} %, au relevé {((X[pr] * X.nva).mean() - 1) * 100:+.1f} %")
    for pr in ("avg", "mid"):
        for a, b in ((1, 1.4), (1.4, 1.8), (1.8, 2.4), (2.4, 3.5), (3.5, 6), (6, 15)):
            out(f"[{pr}] tous, cote {a}-{b}", B[(B[pr] >= a) & (B[pr] < b)], pr)
        low = sig(L_(B.p) - B.mk.map({"MATCH_RESULT": .18, "OVER_UNDER": .15}))
        ok = (low * B[pr] - 1 >= 0.04 + np.maximum(0, B[pr] - 4) * .01) & (B.p * B[pr] - 1 <= .35) & (B[pr] <= 15)
        for mk in ("MATCH_RESULT", "OVER_UNDER"):
            out(f"[{pr}] sûrs {mk}", B[ok & (B.mk == mk)], pr)
            for a, b in ((1, 1.8), (1.8, 2.6), (2.6, 15)):
                out(f"[{pr}]   sûrs {mk}, cote {a}-{b}", B[ok & (B.mk == mk) & (B[pr] >= a) & (B[pr] < b)], pr)
    print("-- la cote bouge-t-elle vers le modèle entre le relevé et la clôture ?")
    C = B[B.nvc.notna()]
    for mk in ("MATCH_RESULT", "OVER_UNDER"):
        X = C[C.mk == mk]
        gap, mv = L_(X.p) - L_(X.nva), L_(X.nvc) - L_(X.nva)
        print(f"{mk} : pente {np.polyfit(gap, mv, 1)[0]:+.3f}, corrélation {np.corrcoef(gap, mv)[0, 1]:+.3f} sur {len(X)}")
    print("-- mélange appris sur la 1re partie, jugé sur la 2e")
    from scipy.optimize import minimize
    for mk in ("MATCH_RESULT", "OVER_UNDER"):
        X = B[B.mk == mk]
        tr, te = X[X.date < cut], X[X.date >= cut]
        f = lambda c, D: -np.mean(np.log(np.clip(np.where(D.r == 1, sig(c[0] + c[1] * L_(D.nva) + c[2] * L_(D.p)), 1 - sig(c[0] + c[1] * L_(D.nva) + c[2] * L_(D.p))), 1e-9, 1)))
        c = minimize(lambda c: f(c, tr), [0, 1, 0]).x
        print(f"{mk} : constante {c[0]:+.3f}, marché {c[1]:.3f}, modèle {c[2]:+.3f} ; log loss 2e partie : marché seul {f([0, 1, 0], te):.5f}, mélange {f(c, te):.5f}, modèle seul {f([0, 0, 1], te):.5f}")
        pb = sig(c[0] + c[1] * L_(te.nva) + c[2] * L_(te.p))
        for pr in ("avg", "mid", "max"):
            for th in (-.02, 0, .02):
                out(f"  [{pr}] avantage appris ≥ {th} (2e partie)", te[(pb * te[pr] - 1 >= th) & (te[pr] < 10)], pr)
    print("-- cote d'un bookmaker au-dessus du prix juste de Pinnacle (Pinnacle présent)")
    X = B[B.nvp.notna()]
    for pr in ("b3", "avg", "mid", "max"):
        e = X[pr] * X.nvp - 1
        for a, b in ((-.06, -.04), (-.04, -.02), (-.02, 0), (0, .02), (.02, .05), (.05, .15)):
            out(f"[{pr}] Pinnacle {a} à {b}", X[(e >= a) & (e < b) & (X[pr] < 10)], pr)


if __name__ == "__main__":
    coffre.restore(Path("live"))
    con = db.connect("live/state.db")
    for f in (track, coming, history):
        try:
            f(con)
        except Exception as e:
            import traceback
            print("ERREUR", f.__name__, type(e).__name__, str(e)[:200], traceback.format_exc().splitlines()[-4:])
