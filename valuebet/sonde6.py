"""Sonde 6 (branche de travail) : le nouveau code sur les vraies données, sans rien publier ni notifier. Totaux seulement."""
import statistics as st, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from valuebet import board_engine, bourse, cloud, coffre, db, learning, prix
from valuebet.oddsmaker import service as om, stretch, tracker

coffre.restore(Path("live"))
con = db.connect("live/state.db")
con.executescript(cloud.SCHEMA)
cloud.notify = lambda *a, **k: False
now = cloud.utcnow()
idx = cloud.load_index(con)
print("== 0 pauses", {r["key"]: db.kv_get(con, r["key"]) for r in db.rows(con, "SELECT key FROM kv WHERE key LIKE 'direct_pause:%'")})
t = time.time()
rep = bourse.refresh(con, idx.events, now)
print(f"== 1 bourse {rep} en {time.time() - t:.1f} s")
t = time.time()
rep = bourse.refresh(con, idx.events, cloud.utcnow())
print(f"   2e relevé {rep} en {time.time() - t:.1f} s")
mk = cloud.Market(con, idx, cloud.utcnow())
print("   live", len(mk.live), "bougé", len(mk.moved), "taille", db.rows(con, "SELECT SUM(LENGTH(map)) m, SUM(LENGTH(p)) p, COUNT(*) n FROM c_bourse"))
for lg in sorted({e["league"] for k, e in idx.events.items() if now < e["start"] < now + timedelta(hours=72)}):
    print("   PulseScore", lg[7:], cloud.ps_books(con, idx, lg, mk.live, cloud.utcnow()))
t = time.time()
print("== 2 Unibet", cloud.fetch_unibet_full(con, idx, cloud.utcnow(), mk), f"{time.time() - t:.1f} s")
res = None
t = time.time()
res = cloud.compute(con, idx, learning.Learner(db.kv_get(con, "c_learning")))
ev, mps, qs, imps = res["_om"]
print(f"== 3 calcul {time.time() - t:.1f} s ; cotes {Counter(q.book for q in qs)} ; matchs à venir {len(ev)}, lois {len(imps)}, erreur médiane {st.median([i.fit_error for i in imps.values()] or [0]):.4f}")
raw = [r for r in db.rows(con, "SELECT event, book, fetched_at, market FROM c_quotes") if r["event"] in ev]
print("   cotes en base", Counter(r["book"] for r in raw), "marchés mi-temps", Counter(r["market"] for r in raw if r["market"].startswith("HALF_TIME")))
now = cloud.utcnow()
ap = tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS)
mps2 = stretch.apply(con, ev, float((db.kv_get(con, "om_stretch") or {}).get("s") or 0), mps)
near = {k: e for k, e in ev.items() if e["start"] < now + timedelta(hours=72)}
f0, prix.FLOOR = prix.FLOOR, 0.85
C, info = prix.candidates(qs, near, mps2, ap, imps, now)
prix.FLOOR = f0
print("== 4 références", Counter(v["ref"] for v in info.values()), "; paris à 0,85 ou plus :", len(C), ", 0,93 :", sum(c["ret"] >= .93 for c in C), ", 0,97 :", sum(c["ret"] >= .97 for c in C), ", 1 :", sum(c["ret"] >= 1 for c in C))
for k, e in near.items():
    L = [c for c in C if c["event"] == k]
    at = {b: round((now - datetime.fromisoformat(max(q.fetched_at for q in qs if q.event == k and q.book == b))).total_seconds() / 3600, 1) for b in {q.book for q in qs if q.event == k}}
    print(f"   {e['league'][7:]} dans {(e['start'] - now).total_seconds() / 3600:.1f} h : réf {info[k]}, âges {at}, meilleurs {[(c['market'], c['period'][:2], c['line'], c['outcome'], c['book'], c['odds'], c['ret'], c['ref']) for c in sorted(L, key=lambda c: -c['ret'])[:5]]}")
print("== 5 À jouer", len(res["play"]), [(b.market, b.period[:2], b.line, b.outcome, b.book, b.odds, round(b.prob, 3), round(b.value, 3), b.confidence, b.kind, b.stake_pct) for b in res["play"]][:12])
print("   erreurs", len(res["errors"]), [(b.market, b.period[:2], b.line, b.outcome[:8], b.book, b.odds, round(b.market_edge, 3), round(b.value, 3)) for b in res["errors"]][:8])
print("   stats", len(res["stats"]), [(b.market, b.period[:2], b.line, b.outcome[:8], b.book, b.odds, round(b.value, 3), b.confidence) for b in res["stats"]][:12])
P = db.rows(con, "SELECT * FROM c_picks WHERE kind='marché'")
print("== 6 paris « marché »", [(p["created_at"][:10], p["market"], p["book"], p["odds"], round(p["value"], 2), p["result"]) for p in P])
from valuebet import cloture
print("== 7 clôture", cloture.run(con, now, hours=200), Counter(r["p"] is not None for r in db.rows(con, "SELECT p FROM c_cloture")))
