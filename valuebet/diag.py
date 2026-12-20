"""Diagnostic (branche diag-progres, jamais fusionné) : où les paris proposés gagnent et perdent. Totaux seulement (journal public)."""
from __future__ import annotations

import json
import math
import warnings
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from valuebet import cloud, coffre, combines, db, stats_picks as S
from valuebet.learning import outcome_result
from valuebet.oddsmaker import model as M, service as om, stretch, tracker, tune
from valuebet.stats_track import paris_day

warnings.filterwarnings("ignore")
lg, sg = S._logit, S._sig


def pnl(o, r):
    return (o - 1) if r == 1 else 0.0 if r == 0.5 else -1.0


def line(name, L, k="odds"):
    L = [r for r in L if r.get("r") is not None]
    if not L:
        return f"{name} : 0"
    g = [pnl(r[k], r["r"]) for r in L]
    sd = np.std(g) / math.sqrt(len(g)) if len(g) > 1 else 0
    pin = [r["odds"] * r["pin"] - 1 for r in L if r.get("pin")]
    clo = [r["odds"] * r["close"] - 1 for r in L if r.get("close")]
    return (f"{name} : {len(L)} paris, {sum(r['r'] == 1 for r in L)} gagnés (prévus {sum(r['p'] for r in L):.1f}, 1/cote {sum(1 / r['odds'] for r in L):.1f}), "
            f"rendement {np.mean(g) * 100:+.1f} % ± {sd * 100:.0f}, total 5 € {sum(g) * 5:+.1f} €"
            + (f", avantage Pinnacle {np.mean(pin) * 100:+.1f} % ({len(pin)})" if pin else "")
            + (f", avantage clôture {np.mean(clo) * 100:+.1f} % ({len(clo)})" if clo else ""))


def tops(con):
    """Paris de Stats tels qu'affichés : Top gardé (depuis le 14 décembre) + jours reconstitués."""
    now = cloud.utcnow()
    close = {(r["event"], r["market"], r["period"], r["line"], r["outcome"]): r["p_market"] for r in db.rows(con, "SELECT * FROM om_pred WHERE p_market IS NOT NULL")}
    team = {(r["event"], r["label"]): r for r in db.rows(con, "SELECT * FROM c_statpicks WHERE start < ?", (now.isoformat(),))}
    pl = {(r["event"], r["market"], r["outcome"]): r for r in db.rows(con, "SELECT * FROM c_joueurs WHERE start < ?", (now.isoformat(),))}
    out = []
    T = db.rows(con, "SELECT * FROM c_top WHERE start < ?", (now.isoformat(),))
    first = min((r["seen_at"] for r in T), default=now.isoformat())
    for r in T:
        t = (pl.get((r["event"], r["market"], r["outcome"])) if r["of"] == "player" else team.get((r["event"], r["label"]))) or {}
        out.append({"day": r["day"], "event": r["event"], "league": r["league"], "of": r["of"], "market": r["market"], "period": r["period"] or "FULL_TIME", "line": r["line"] or "",
                    "outcome": r["outcome"] or "", "odds": r["odds"], "p": r["prob"], "vl": r["value_low"], "v": r["value"], "solid": bool(r["solid"]), "type": r["type"] or "",
                    "book": r["book"], "r": t.get("result"), "odds0": t.get("odds"), "first_at": t.get("first_at"), "pin": t.get("pinnacle"), "src": "gardé", "start": r["start"],
                    "close": close.get((r["event"], r["market"], r["period"], r["line"], r["outcome"]))})
    old = defaultdict(list)
    for r in team.values():
        if r["wild"] or r["start"] >= first or not r["prob"]:
            continue
        g, vl, solid = cloud._team_low(r)
        old[paris_day(r["start"])].append({"event": r["event"], "type": g, "value_low": vl, "solid": solid, "row": r})
    for d, L in old.items():
        for c in S.top(L, [], strict_players=False):
            r = c["row"]
            out.append({"day": d, "event": r["event"], "league": r["league"], "of": "team", "market": r["market"], "period": r["period"] or "FULL_TIME", "line": r["line"] or "",
                        "outcome": r["outcome"] or "", "odds": r["odds"], "odds0": r["odds"], "p": r["prob"], "vl": c["value_low"], "v": r["value"], "solid": c["solid"], "type": c["type"],
                        "book": r["book"], "r": r["result"], "first_at": r["first_at"], "pin": r["pinnacle"], "src": "reconstitué", "start": r["start"],
                        "close": close.get((r["event"], r["market"], r["period"], r["line"], r["outcome"]))})
    return out, team, close


_m = None


def grid():
    """Match type (1,5 – 1,2 but) pour mesurer à quel point deux paris d'un même match se recouvrent."""
    global _m
    if _m is None:
        a, b = M.half_matrix(0.68, 0.54, -0.05), M.half_matrix(0.84, 0.68, -0.05)
        _m = [((h1 + h2, a1 + a2, h1, a1), a[h1, a1] * b[h2, a2]) for h1 in range(6) for a1 in range(6) for h2 in range(6) for a2 in range(6)]
        _m = [x for x in _m if x[1] > 1e-5]
        w = sum(x[1] for x in _m)
        _m = [(s, p / w) for s, p in _m]
    return _m


_vec = {}


def vec(c):
    k = (c["market"], c["period"], c["line"], c["outcome"])
    if k not in _vec:
        memo, v = {}, []
        for s, _ in grid():
            try:
                r = outcome_result(*k, s)
            except Exception:
                r = None
            v.append(np.nan if r is None else r)
        _vec[k] = np.array(v, float)
    return _vec[k]


def corr(a, b):
    if a["of"] == "player" or b["of"] == "player":
        return None
    va, vb, w = vec(a), vec(b), np.array([p for _, p in grid()])
    ok = ~np.isnan(va) & ~np.isnan(vb)
    if ok.mean() < 0.9:
        return None
    va, vb, w = va[ok], vb[ok], w[ok] / w[ok].sum()
    ma, mb = (va * w).sum(), (vb * w).sum()
    sa, sb = math.sqrt(((va - ma) ** 2 * w).sum()), math.sqrt(((vb - mb) ** 2 * w).sum())
    return float((((va - ma) * (vb - mb)) * w).sum() / (sa * sb)) if sa > 0 and sb > 0 else 1.0


def spread(L, per_match=2, hi=0.35, lo=-0.2):
    """Au plus `per_match` paris par match, jamais deux qui se recouvrent (> hi) ou s'opposent (< lo)."""
    out, ev = [], defaultdict(list)
    for c in sorted(L, key=lambda c: (c["day"], not c["solid"], -(c["vl"] or -9))):
        mine = ev[(c["day"], c["event"])]
        if len(mine) >= per_match:
            continue
        rs = [corr(c, x) for x in mine]
        if any(r is None or r > hi or r < lo for r in rs):
            continue
        mine.append(c)
        out.append(c)
    return out


def report(con):
    now = cloud.utcnow()
    print("== A. Progrès jour par jour (mise 5 €)")
    days = defaultdict(lambda: defaultdict(list))
    for b in cloud.past_bets(con, now):
        if b.get("r") is not None:
            days[paris_day(b["d"])][b["t"]].append((b["o"], b["r"]))
    for c in combines.past(con, now):
        if c["r"] is not None:
            days[paris_day(c["d"])]["combinés" + (" (rec.)" if c.get("a") else "")].append((None, c["g"]))
    for d in sorted(days):
        parts = []
        for t, L in sorted(days[d].items()):
            g = sum(x[1] if x[0] is None else pnl(*x) for x in L)
            parts.append(f"{t} {len(L)} paris, {sum((x[1] > 0) if x[0] is None else x[1] == 1 for x in L)} passés, {g * 5:+.2f} €")
        print(f"{d} | " + " | ".join(parts))

    rows, team, close = tops(con)
    done = [r for r in rows if r["r"] is not None]
    print("== B. Stats : sûrs contre moins sûrs, par jour")
    for d in sorted({r["day"] for r in done}):
        L = [r for r in done if r["day"] == d]
        f = lambda X: f"{len(X)} paris {sum(pnl(r['odds'], r['r']) for r in X) * 5:+.1f} €"
        nm = len({r["event"] for r in L})
        print(f"{d} ({L[0]['src']}, {nm} matchs) : tous {f(L)} | sûrs {f([r for r in L if r['solid']])} | moins sûrs {f([r for r in L if not r['solid']])} | joueurs {f([r for r in L if r['of'] == 'player'])}")
    for nm, g in (("jusqu'au 13/12", lambda r: r["day"] <= "2026-12-13"), ("depuis le 14/12", lambda r: r["day"] >= "2026-12-14"), ("tout", lambda r: True)):
        X = [r for r in done if g(r)]
        print(line(f"[{nm}] tous", X))
        print(line(f"[{nm}] sûrs", [r for r in X if r["solid"]]))
        print(line(f"[{nm}] moins sûrs", [r for r in X if not r["solid"]]))
    T = [r for r in done if r["of"] == "team"]
    print("== C. Stats équipes : découpes")
    for nm, g in (("Pinnacle ≥ 1,02", lambda r: r["pin"] and r["odds"] * r["pin"] >= 1.02), ("Pinnacle 0,98-1,02", lambda r: r["pin"] and 0.98 <= r["odds"] * r["pin"] < 1.02),
                  ("Pinnacle 0,94-0,98", lambda r: r["pin"] and 0.94 <= r["odds"] * r["pin"] < 0.98), ("Pinnacle < 0,94", lambda r: r["pin"] and r["odds"] * r["pin"] < 0.94),
                  ("sans Pinnacle", lambda r: not r["pin"])):
        print(line(nm, [r for r in T if g(r)]))
        print(line(nm + " sûrs", [r for r in T if g(r) and r["solid"]]))
    for lo, hi in ((1, 1.6), (1.6, 2.1), (2.1, 3), (3, 4.5), (4.5, 7), (7, 99)):
        print(line(f"cote {lo}-{hi}", [r for r in T if lo <= r["odds"] < hi]))
    for k in sorted({r["type"] for r in T}):
        print(line(f"type {k}", [r for r in T if r["type"] == k]))
    for lo, hi in ((0, .1), (.1, .2), (.2, .36)):
        print(line(f"avantage annoncé {lo}-{hi}", [r for r in T if lo <= (r["v"] or 0) < hi]))
    for nm, g in (("Elo / coupes", lambda r: r["league"] in cloud.elo.ELO_LEAGUES), ("grands championnats", lambda r: r["league"] in cloud.LEAGUE_NAMES and r["league"] not in cloud.elo.ELO_LEAGUES),
                  ("championnats lus sur Unibet", lambda r: r["league"] not in cloud.LEAGUE_NAMES and r["league"] not in cloud.elo.ELO_LEAGUES)):
        print(line(nm, [r for r in T if g(r)]))
    for b in sorted({r["book"] for r in T}):
        print(line(f"bookmaker {b}", [r for r in T if r["book"] == b]))
    print("== D. Idée 1 : cotes figées (première cote vue contre dernière cote avant le match)")
    K = [r for r in T if r["src"] == "gardé" and r["odds0"]]
    print(line("gardés, à la dernière cote", K))
    print(line("gardés, à la première cote", K, "odds0"))
    print(f"cote montée {sum(r['odds'] > r['odds0'] + 1e-9 for r in K)}, baissée {sum(r['odds'] < r['odds0'] - 1e-9 for r in K)}, égale {sum(abs(r['odds'] - r['odds0']) < 1e-9 for r in K)}")
    print(line("  dont cote montée depuis", [r for r in K if r["odds"] > r["odds0"] + 1e-9]))
    print(line("  dont cote baissée depuis", [r for r in K if r["odds"] < r["odds0"] - 1e-9]))
    allp = defaultdict(list)
    for r in team.values():
        if not r["wild"] and r["result"] is not None and r["prob"]:
            allp[paris_day(r["start"])].append(r)
    kept = {(r["event"], r["market"], r["period"], r["line"], r["outcome"]) for r in rows if r["src"] == "gardé"}
    matin, ajout, retir = [], [], []
    for d, L in allp.items():
        if d < "2026-12-14":
            continue
        f0 = min(r["first_at"] for r in L)
        lim = (datetime.fromisoformat(f0) + timedelta(minutes=40)).isoformat()
        for r in L:
            g, vl, solid = cloud._team_low(r)
            x = {"r": r["result"], "odds": r["odds"], "p": r["prob"], "pin": r["pinnacle"], "solid": solid, "close": close.get((r["event"], r["market"], r["period"], r["line"], r["outcome"]))}
            (matin if r["first_at"] <= lim else ajout).append(x)
            if (r["event"], r["market"], r["period"] or "FULL_TIME", r["line"] or "", r["outcome"] or "") not in kept:
                retir.append(x)
    print(line("première liste du jour (figée)", matin))
    print(line("  dont sûrs", [x for x in matin if x["solid"]]))
    print(line("ajoutés plus tard dans la journée", ajout))
    print(line("  dont sûrs", [x for x in ajout if x["solid"]]))
    print(line("proposés puis retirés avant le match", retir))
    print("== E. Idée 2 : paris d'un même match")
    n_ev = defaultdict(int)
    for r in rows:
        n_ev[(r["day"], r["event"])] += 1
    print(f"matchs : {len(n_ev)}, paris par match {np.mean(list(n_ev.values())):.1f}, matchs à 3 paris et plus {sum(v >= 3 for v in n_ev.values())}")
    cs = defaultdict(int)
    by = defaultdict(list)
    for r in rows:
        by[(r["day"], r["event"])].append(r)
    for L in by.values():
        for i in range(len(L)):
            for j in range(i):
                c = corr(L[i], L[j])
                cs["?" if c is None else "opposés (< -0,2)" if c < -0.2 else "indépendants" if c < 0.35 else "proches (0,35-0,7)" if c < 0.7 else "presque le même (> 0,7)"] += 1
    print(f"paires de paris d'un même match : {dict(cs)}")
    pos = defaultdict(list)
    for L in by.values():
        for i, r in enumerate(sorted(L, key=lambda c: (not c["solid"], -(c["vl"] or -9))), 1):
            pos[min(i, 4)].append(r)
    for i in sorted(pos):
        print(line(f"{i}{'e et suivants' if i == 4 else 'e'} pari du match", pos[i]))

    def days_stat(name, L):
        L = [r for r in L if r["r"] is not None]
        g = defaultdict(float)
        for r in L:
            g[r["day"]] += pnl(r["odds"], r["r"]) * 5
        v = list(g.values())
        print(line(name, L) + f" | jours + {sum(x > 0 for x in v)}, jours - {sum(x < 0 for x in v)}, pire jour {min(v, default=0):+.0f} €, écart-type jour {np.std(v) if v else 0:.0f} €")
    days_stat("actuel", rows)
    days_stat("2 par match, ni proches ni opposés", spread(rows))
    days_stat("1 par match", spread(rows, 1))
    sol = [r for r in rows if r["solid"]]
    days_stat("sûrs seulement", sol)
    days_stat("sûrs, 2 par match", spread(sol))
    days_stat("sûrs, 1 par match", spread(sol, 1))
    print("== F. Stats équipes : chance mélangée avec Pinnacle (poids du modèle)")
    allT = [r for r in T if r["pin"]]
    for w in (1.0, 0.7, 0.5, 0.35, 0.2, 0.0):
        for th in (0.0, 0.03, 0.06):
            X = [r for r in allT if sg((1 - w) * lg(r["pin"]) + w * lg(r["p"])) * r["odds"] - 1 >= th]
            print(line(f"poids modèle {w}, avantage ≥ {th}", X))
    Y = [r["r"] for r in allT if r["r"] in (0, 1)]
    Z = [r for r in allT if r["r"] in (0, 1)]
    for w in (1.0, 0.7, 0.5, 0.3, 0.1, 0.0):
        print(f"log loss poids modèle {w} : {tracker._ll([sg((1 - w) * lg(r['pin']) + w * lg(r['p'])) for r in Z], Y):.4f} ({len(Y)} paris)")


def wide(con):
    print("== G. Auto-contrôle d'OddsMaker : tous les paris suivis, modèle contre marché")
    R = db.rows(con, "SELECT * FROM om_pred WHERE won IS NOT NULL AND p_market IS NOT NULL AND p_model IS NOT NULL")
    by = defaultdict(list)
    for r in R:
        by[tracker.group(r["market"], r["period"])].append(r)
    by["TOUT"] = R
    for g, L in sorted(by.items(), key=lambda x: -len(x[1])):
        if len(L) < 60:
            continue
        ys = [r["won"] for r in L]
        ll = {w: tracker._ll([sg((1 - w) * lg(r["p_market"]) + w * lg(r["p_model"])) for r in L], ys) for w in (0, .1, .2, .3, .5, .7, 1)}
        hi = [r for r in L if r["p_model"] / r["p_market"] >= 1.10]
        print(f"{g} : {len(L)} ({len({r['event'] for r in L})} matchs) log loss " + " ".join(f"{w}:{v:.4f}" for w, v in ll.items())
              + (f" | modèle 10 % au-dessus du marché : {len(hi)} paris, réussite {np.mean([r['won'] for r in hi]):.3f}, modèle {np.mean([r['p_model'] for r in hi]):.3f}, marché {np.mean([r['p_market'] for r in hi]):.3f}" if hi else ""))
    L = db.kv_get(con, "om_learn") or {}
    for g, c in (L.get("types") or {}).items():
        print(f"appris {g} : {c}")
    print("étirement :", db.kv_get(con, "om_stretch"))
    print("poids appris :", (db.kv_get(con, "c_learning") or {}).get("weights"))


def history(con):
    """Même méthode que Stats rejouée sur les championnats : modèle entraîné sur le seul passé, cotes d'avant-match."""
    print("== H. Test sur le passé (football-data.co.uk)")
    s = float((db.kv_get(con, "om_stretch") or {}).get("s") or 0)
    cfg = om.config(con)
    frames = om._frames(cloud.ALL_LEAGUES)
    now = pd.Timestamp(cloud.utcnow())
    bets = []
    nmatch = 0
    for league, df in frames.items():
        df = df.dropna(subset=["home", "away", "hg", "ag"]).sort_values("date")
        if league == list(frames)[0]:
            print("colonnes de cotes :", [c for c in df.columns if any(k in c for k in ("Avg", "Max", "PS", "B365", "AHh", "P>"))])
        t = now - pd.Timedelta(days=500)
        while t < now:
            nxt = t + pd.Timedelta(days=7)
            week = df[(df["date"] >= t) & (df["date"] < nxt)]
            if len(week):
                try:
                    m = M.MatchModel(cfg).fit(df, ref_date=t)
                except ValueError:
                    m = None
                for _, r in week.iterrows():
                    if m is None or not (m.knows(r["home"]) and m.knows(r["away"])):
                        continue
                    mp = stretch.stretched(m, r["home"], r["away"], s)
                    nmatch += 1
                    sc = (int(r["hg"]), int(r["ag"]), None, None)
                    sets = [("MATCH_RESULT", "", ("HOME", "DRAW", "AWAY"), ("H", "D", "A"), lambda p, k: r.get(f"{p}{k}"), "résultat"),
                            ("OVER_UNDER", "2.5", ("OVER", "UNDER"), (">2.5", "<2.5"), lambda p, k: r.get(f"{p}{k}"), "buts")]
                    ah = r.get("AHh")
                    if ah is not None and ah == ah and round(float(ah) * 4) % 2 == 0:
                        sets.append(("ASIAN_HANDICAP", str(float(ah)), ("HOME", "AWAY"), ("AHH", "AHA"), lambda p, k: r.get(f"{p}{k}"), "handicaps et écarts"))
                    for mk, ln, outs, cols, get, fam in sets:
                        av, mx = [get("Avg", c) for c in cols], [get("Max", c) for c in cols]
                        pn = [get("PS" if mk == "MATCH_RESULT" else "P", c) for c in cols]
                        nv = tune._nv(*pn) or tune._nv(*av)
                        if not nv or any(x is None or x != x for x in av + mx):
                            continue
                        for o, pmk, a_, x_ in zip(outs, nv, av, mx):
                            l2 = ln if not (mk == "ASIAN_HANDICAP" and o == "AWAY") else str(-float(ln))
                            p = mp.prob(mk, "FULL_TIME", l2, o)
                            if p is None or not S.MIN_PROB <= p <= .97:
                                continue
                            if mk == "ASIAN_HANDICAP":
                                d = (sc[0] - sc[1] + float(ln)) * (1 if o == "HOME" else -1)
                                res = 1 if d > 0 else 0.5 if d == 0 else 0
                            else:
                                res = outcome_result(mk, "FULL_TIME", l2, o, sc)
                            bets.append((fam, p, pmk, float(a_), float(x_), res, str(r["date"])[:10], league, r["home"]))
            t = nxt
    B = pd.DataFrame(bets, columns=["fam", "p", "mk", "avg", "max", "r", "day", "league", "home"])
    print(f"{nmatch} matchs, {len(B)} paris possibles, du {B.day.min()} au {B.day.max()}, étirement {s}")

    def out(name, X, price):
        if len(X) < 30:
            print(f"{name} : {len(X)} paris")
            return
        g = np.where(X.r == 1, X[price] - 1, np.where(X.r == 0.5, 0, -1))
        print(f"{name} : {len(X)} paris, rendement {g.mean() * 100:+.1f} % ± {g.std() / math.sqrt(len(g)) * 100:.1f}, réussite {(X.r == 1).mean():.3f}, modèle {X.p.mean():.3f}, marché {X.mk.mean():.3f}, cote moyenne {X[price].mean():.2f}")
    sigma = B.fam.map(lambda f: S.SIGMA.get(f, .22))
    L_ = lambda p: np.log(p / (1 - p))
    sig = lambda z: 1 / (1 + np.exp(-z))
    low = sig(L_(B.p) - sigma)
    for price in ("avg", "max"):
        nd = 0.04 + np.maximum(0, B[price] - 4) * 0.01
        v, vl = B.p * B[price] - 1, low * B[price] - 1
        ok = (B[price] <= 15) & (v > 0) & (v <= S.MAX_EDGE)
        out(f"[{price}] tous les paris", B, price)
        out(f"[{price}] règle Stats actuelle, sûrs", B[ok & (vl >= nd)], price)
        out(f"[{price}] règle Stats actuelle, moins sûrs", B[ok & (vl < nd)], price)
        for f in sorted(B.fam.unique()):
            out(f"[{price}]   sûrs, {f}", B[ok & (vl >= nd) & (B.fam == f)], price)
            out(f"[{price}]   moins sûrs, {f}", B[ok & (vl < nd) & (B.fam == f)], price)
        for a, b in ((1, 1.8), (1.8, 2.6), (2.6, 4), (4, 7), (7, 15)):
            out(f"[{price}]   sûrs, cote {a}-{b}", B[ok & (vl >= nd) & (B[price] >= a) & (B[price] < b)], price)
        for a, b in ((0, .9), (.9, .95), (.95, .98), (.98, 1.0), (1.0, 1.03), (1.03, 9)):
            e = B[price] * B.mk
            out(f"[{price}]   sûrs, marché {a}-{b}", B[ok & (vl >= nd) & (e >= a) & (e < b)], price)
        for w in (0, .1, .2, .3, .5, .7, 1):
            pb = sig((1 - w) * L_(B.mk) + w * L_(B.p))
            for th in (0, .02, .04, .07):
                out(f"[{price}] mélange poids modèle {w}, avantage ≥ {th}", B[(pb * B[price] - 1 >= th) & (B[price] <= 15)], price)
        for f in sorted(B.fam.unique()):
            X = B[(B.fam == f) & (B.r != 0.5)]
            print(f"log loss {f} : " + " ".join(f"{w}:{tracker._ll(list(sig((1 - w) * L_(X.mk) + w * L_(X.p))), list(X.r)):.4f}" for w in (0, .1, .2, .3, .5, .7, 1))) if price == "avg" else None


if __name__ == "__main__":
    coffre.restore(Path("live"))
    con = db.connect("live/state.db")
    for f in (report, wide, history):
        try:
            f(con)
        except Exception as e:
            import traceback
            print("ERREUR", f.__name__, type(e).__name__, str(e)[:200], traceback.format_exc().splitlines()[-3:])
