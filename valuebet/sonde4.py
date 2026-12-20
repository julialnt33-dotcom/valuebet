"""Sonde 4 (branche de travail) : où est le vrai avantage ? Bilan par famille, boosts non analysés. Totaux seulement."""
import json, math, statistics as st
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from valuebet import cloud, coffre, db

coffre.restore(Path("live"))
con = db.connect("live/state.db")
now = cloud.utcnow()
T = {r["name"] for r in db.rows(con, "SELECT name FROM sqlite_master WHERE type='table'")}
print("== tables", sorted(T))
cols = lambda t: [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
for t in ("c_boosts", "c_picks", "c_learn", "c_tries", "c_players", "c_combos", "c_mymatch", "c_statpicks", "c_top"):
    if t in T:
        print("  ", t, cols(t), con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])


def roi(rows, odds="odds", res="result", val=None):
    g = []
    for r in rows:
        x = r[res]
        try:
            x = float(x)
        except (TypeError, ValueError):
            x = {"gagné": 1.0, "perdu": 0.0, "remboursé": .5}.get(x)
        if x is None:
            continue
        g.append((r[odds] - 1) if x == 1 else -1 if x == 0 else 0 if x == .5 else (x * r[odds] - 1 if x < 1 else 0))
    if not g:
        return "aucun réglé"
    s = st.pstdev(g) / math.sqrt(len(g)) if len(g) > 1 else 0
    return f"{len(g)} réglés, rendement {100 * st.mean(g):+.1f} % ± {100 * s:.1f}, total {sum(g):+.1f} u"


print("== 1 boosts par verdict")
B = db.rows(con, "SELECT * FROM c_boosts")
for v in sorted({(b["book"], b["verdict"] or "") for b in B}):
    R = [b for b in B if (b["book"], b["verdict"] or "") == v]
    val = [b["value"] for b in R if b["value"] is not None]
    print("  ", v, len(R), "avantage annoncé moyen", round(100 * st.mean(val), 1) if val else None, roi(R))
R = [b for b in B if b["value"] is not None]
for a, b_ in ((-1, -.1), (-.1, 0), (0, .05), (.05, .15), (.15, .35), (.35, 9)):
    S = [b for b in R if a <= b["value"] < b_]
    print(f"   avantage {a}..{b_} : {len(S)}", roi(S))
print("== 2 boosts non analysés : raisons", Counter((b["why"] or "")[:60] for b in B if b["value"] is None).most_common(25))
for b in [b for b in B if b["value"] is None][-90:]:
    print("   ", b["book"], "|", (b["title"] or "")[:70], "|", (b["text"] or "")[:130], "|", b["odds"], b["old"], "|", (b["why"] or "")[:50])
print("== 3 paris notifiés (À jouer)")
P = db.rows(con, "SELECT * FROM c_picks")
for k in sorted({(p["notified"], p["kind"] or "") for p in P}):
    R = [p for p in P if (p["notified"], p["kind"] or "") == k]
    print("  ", k, len(R), "avantage annoncé", round(100 * st.mean(p["value"] or 0 for p in R), 1), roi(R))
