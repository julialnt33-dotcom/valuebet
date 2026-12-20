"""Test 2 sur le passé (branche de travail) : quel prix de référence, quel retrait de marge ?"""
import math, warnings
import numpy as np, pandas as pd
from pathlib import Path
from scipy.optimize import minimize
from valuebet import cloud, coffre, db
from valuebet.oddsmaker import service as om
warnings.filterwarnings("ignore")


def solve(f, lo, hi):
    for _ in range(60):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if f(m) > 1 else (lo, m)
    return (lo + hi) / 2


def power(q):
    k = solve(lambda k: sum(x ** k for x in q), 0.5, 4)
    return [x ** k for x in q]


def mult(q):
    s = sum(q)
    return [x / s for x in q]


def shin(q):
    s = sum(q)
    p = lambda z: [(math.sqrt(z * z + 4 * (1 - z) * x * x / s) - z) / (2 * (1 - z)) for x in q]
    z = solve(lambda z: sum(p(z)), 0, 0.4)
    return p(z)


def se(q):                       # même « confiance de profit » sur chaque issue : 1/cote = p + c·sqrt(p(1-p))
    def p(c):
        out = []
        for x in q:              # (1+c²)p² − (2x+c²)p + x² = 0
            a, b = 1 + c * c, 2 * x + c * c
            out.append((b - math.sqrt(max(0, b * b - 4 * a * x * x))) / (2 * a))
        return out
    return p(solve(lambda c: sum(p(c)), 0, 1.5))


def oratio(q):
    p = lambda c: [x / (c + x - c * x) for x in q]
    return p(solve(lambda c: sum(p(c)), 0.5, 3))


M = {"puissance": power, "proportionnelle": mult, "Shin": shin, "confiance égale": se, "rapport de cotes": oratio}
coffre.restore(Path("live"))
con = db.connect("live/state.db")
rows = []
cols = {}
for lg, df in om._frames(cloud.ALL_LEAGUES).items():
    cols[lg] = [c for c in df.columns if c.endswith("H") and c[:-1] in ("PS", "BFE", "BF", "B365", "Avg", "Max", "1XB", "PSC", "BFEC", "AvgC", "BW", "WH", "BMGM", "BV", "CL", "LB", "BFD")]
    for _, r in df.dropna(subset=["hg", "ag"]).iterrows():
        y = 0 if r.hg > r.ag else 1 if r.hg == r.ag else 2
        d = {"y": y, "date": r["date"], "ou": int(r.hg + r.ag > 2.5)}
        for b in ("PS", "BFE", "Avg", "Max", "B365", "PSC", "BFEC", "AvgC"):
            try:
                o = [float(r.get(b + s)) for s in "HDA"]
            except (TypeError, ValueError):
                continue
            if all(x > 1.01 for x in o) and 0.97 < sum(1 / x for x in o) < 1.3:
                d[b] = o
        rows.append(d)
D = pd.DataFrame(rows)
print("== 1 colonnes", {k: v for k, v in list(cols.items())[:2]}, len(D), "matchs", str(D.date.min())[:10], str(D.date.max())[:10], {b: int(D[b].notna().sum()) for b in D if b not in ("y", "date", "ou")})
ll = lambda P, y: -np.mean(np.log(np.clip(np.array(P)[np.arange(len(y)), y], 1e-9, 1)))
for b in ("PS", "BFE", "Avg", "B365", "PSC", "BFEC", "AvgC"):
    if b not in D:
        continue
    X = D[D[b].notna()]
    y = X.y.to_numpy()
    res = {}
    for n, f in M.items():
        P = np.array([f([1 / o for o in q]) if sum(1 / o for o in q) > 1 else mult([1 / o for o in q]) for q in X[b]])
        res[n] = (round(ll(P, y), 5), [round(float((P[y == k, k].size and 0) + 0), 1) for k in ()])
    print(f"{b} ({len(X)} matchs, marge {np.mean([sum(1 / o for o in q) - 1 for q in X[b]]):.4f}) : " + ", ".join(f"{n} {v[0]}" for n, v in res.items()))
print("-- sur les mêmes matchs")
for A in (("PS", "BFE", "Avg"), ("BFE", "Avg"), ("PSC", "BFEC", "AvgC")):
    if any(a not in D for a in A):
        continue
    X = D[D[list(A)].notna().all(axis=1)]
    y = X.y.to_numpy()
    if len(X) < 500:
        print(A, len(X)); continue
    P = {a: np.array([power([1 / o for o in q]) if sum(1 / o for o in q) > 1 else mult([1 / o for o in q]) for q in X[a]]) for a in A}
    print(A, len(X), {a: round(ll(P[a], y), 5) for a in A}, "moyenne", round(ll(sum(P.values()) / len(A), y), 5), "2 premiers", round(ll((P[A[0]] + P[A[1]]) / 2, y), 5))
    def mix(w):
        Z = sum(np.exp(w[i]) * np.log(P[a]) for i, a in enumerate(A)); Q = np.exp(Z); return Q / Q.sum(1, keepdims=True)
    h = len(X) // 2
    w = minimize(lambda w: -np.mean(np.log(mix(w)[:h][np.arange(h), y[:h]])), np.log(np.ones(len(A)) / len(A)), method="Nelder-Mead").x
    print("   mélange appris sur la 1re moitié", {a: round(float(np.exp(w[i])), 2) for i, a in enumerate(A)}, "2e moitié :", round(ll(mix(w)[h:], y[h:]), 5), {a: round(ll(P[a][h:], y[h:]), 5) for a in A}, "moyenne", round(ll((sum(P.values()) / len(A))[h:], y[h:]), 5))
    print("   écart moyen entre", A[0], "et", A[1], round(float(np.mean(np.abs(P[A[0]] - P[A[1]]))), 4))
print("-- meilleur prix contre le juste prix de la bourse Betfair (cote d'avant-match)")
if "BFE" in D:
    for ref in ("BFE", "PS"):
        X = D[D[[ref, "Max", "Avg", "B365"]].notna().all(axis=1)]
        for pr in ("B365", "Avg", "Max"):
            L = [(q[k] * p[k], q[k], int(y == k)) for q, p, y in zip(X[pr], [power([1 / o for o in z]) if sum(1 / o for o in z) > 1 else mult([1 / o for o in z]) for z in X[ref]], X.y) for k in range(3) if q[k] <= 6]
            E = np.array(L)
            for a, b in ((.94, .96), (.96, .98), (.98, 1.0), (1.0, 1.02), (1.02, 1.05), (1.05, 1.12), (1.12, 2)):
                S = E[(E[:, 0] >= a) & (E[:, 0] < b)]
                if len(S) >= 60:
                    g = np.where(S[:, 2] == 1, S[:, 1] - 1, -1)
                    print(f"   réf {ref}, prix {pr}, retour {a}-{b} : {len(S)} paris, attendu {(S[:, 0].mean() - 1) * 100:+.1f} %, réel {g.mean() * 100:+.1f} % ± {g.std() / math.sqrt(len(g)) * 100:.1f}")
