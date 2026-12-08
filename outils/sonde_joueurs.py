"""Contrôle : chances d'après les statistiques face aux cotes du moment. N'affiche que des totaux (journal public)."""
import sys, time
sys.path.insert(0, ".")
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
import numpy as np
from valuebet import board_engine, cloud, coffre, db, implied, joueurs as J
from valuebet.boards import Quote
from valuebet.config import settings
out = Path("live"); coffre.restore(out); settings.db_path = str(out / "state.db"); con = db.connect(); con.executescript(J.SCHEMA)
now = datetime.utcnow(); ev = cloud.load_index(con).events
Q = [Quote(*[r[k] for k in ("event", "book", "market", "period", "line", "outcome", "label", "odds", "fetched_at")]) for r in db.rows(con, "select * from c_quotes")]
print(J.refresh(con, now)); rows = [p for c in ("PL", *J.FDO_COMPS) for p in db.kv_get(con, f"joueurs:{c}") or []]; S = J.Squads(rows)
print("passes à 0 :", sum(p["src"] == "fdo" and p["a"] == 0 for p in rows), "passes minimales hors 0 :", min(p["a"] for p in rows if p["src"] == "fdo" and p["a"]))
nv = board_engine.no_vig([q for q in Q if q.book == "ps3838"]); SH = defaultdict(dict)
for sel, b in nv.items(): SH[sel[0]][sel[1:]] = b["ps3838"]
E = {q.event for q in Q if q.market == "ANYTIME_GOALSCORER" and ev.get(q.event) and ev[q.event]["start"] > now}
imps = {e: implied.fit(SH[e]) for e in E if e in SH}; t = time.time()
by = defaultdict(dict)
for q in Q:
    if q.event in imps and q.market in J.MARKETS and q.period == "FULL_TIME" and q.book in J.BOOKS and str(q.outcome).startswith("p:"): by[(q.event, q.market, q.outcome)][q.book] = q.odds
D, cov, pairs = defaultdict(list), Counter(), {}
for (e, m, o), od in by.items():
    if len(od) < 2 or imps[e] is None: continue
    if e not in pairs: pairs[e] = S.squads(ev[e]["home"], ev[e]["away"], {k[2][2:] for k in by if k[0] == e}); cov[(ev[e]["league"][7:], sum(bool(x) for x in pairs[e]))] += 1
    h = J.find(pairs[e], o[2:])
    if h is None or h[0]["reg"] < J.MIN_STARTS: continue
    g = J.expected_goals(imps[e], None); p = J.chances(h[0], g[h[1] == "A"]).get(m); D[(h[0]["src"], m)].append((p, median(1 / x for x in od.values()), h[0]["pos"], h[0]["g"], h[0]["comp"]))
print("matchs avec 0, 1 ou 2 équipes reconnues :", dict(cov))
R = lambda a: (len(a), round(sum(x[0] for x in a) / max(1e-9, sum(x[1] for x in a)), 3))
for k, L in sorted(D.items()):
    a = np.array([(x[0], x[1]) for x in L if x[1] > .05]); c = np.corrcoef(*[np.log(v / (1 - v)) for v in a.T])[0, 1] if len(a) > 5 else float("nan")
    print(k, "n, stats/(1/cote)", R(L), "corrélation", round(c, 3), "| poste", {s: R([x for x in L if x[2] == s]) for s in "DMA"}, "| 1/cote", {f"{lo}-{hi}": R([x for x in L if lo <= x[1] < hi]) for lo, hi in ((.05, .12), (.12, .2), (.2, .3), (.3, .45), (.45, .9))}, "| buts", {f"{lo}-{hi}": R([x for x in L if lo <= x[3] <= hi]) for lo, hi in ((1, 1), (2, 3), (4, 7), (8, 99))}, "| comp", {s: R([x for x in L if x[4] == s]) for s in sorted({x[4] for x in L})})
P = J.picks(Q, ev, S, imps, {}, now, 400); print("classés", len(P), Counter(c["verdict"] for c in P), Counter((c["src"], c["label"], c["verdict"]) for c in P if c["verdict"] != "cher"), "isolées", Counter(c["odd_one"] for c in P if c["verdict"] != "cher"), round(time.time() - t, 1), "s")
