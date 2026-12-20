"""Diagnostic 5 : d'où viennent 32 « bons prix » d'un coup."""
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from valuebet import board_engine, cloud, coffre, db, learning, prix
from valuebet.oddsmaker import service as om, stretch, tracker
coffre.restore(Path("live")); con = db.connect("live/state.db"); now = cloud.utcnow(); cloud.notify = lambda *a, **k: False
res = cloud.compute(con, cloud.load_index(con), learning.Learner(db.kv_get(con, "c_learning")))
ev, mps, qs, imps = res.pop("_om")
mps = stretch.apply(con, ev, float((db.kv_get(con, "om_stretch") or {}).get("s") or 0), mps)
near = {k: e for k, e in ev.items() if e["start"] < now + timedelta(hours=40)}
C, info = prix.candidates(qs, near, mps, tracker.Applier(tracker.fit(con, om.PRIOR_WEIGHTS), om.PRIOR_WEIGHTS), imps, now)
nv = board_engine.no_vig([q for q in qs if q.event in near])
at = defaultdict(str)
for q in qs: at[(q.event, q.book)] = max(at[(q.event, q.book)], q.fetched_at)
print("== 1")
for i, (k, e) in enumerate(near.items()):
    L = [c for c in C if c["event"] == k]
    print(f"match {i} {e['league'][7:]} dans {(e['start'] - now).total_seconds() / 3600:.1f} h, info {info[k]}, bons prix {len(L)}, âges " + str({b: round((now - cloud._utc(t)).total_seconds() / 3600, 1) for (x, b), t in at.items() if x == k}))
    print("   1N2 sans marge", {b: [round(nv[(k, 'MATCH_RESULT', 'FULL_TIME', '', o)].get(b, 0), 3) for o in ("HOME", "DRAW", "AWAY")] for b in ("ps3838", "betclic", "winamax", "unibet-fr")} if (k, 'MATCH_RESULT', 'FULL_TIME', '', 'HOME') in nv else "aucun")
    for c in L[:34]:
        print(f"   {c['market']} {c['period']} {c['line']} {c['outcome']} {c['book']} {c['odds']} ret {c['ret']} {c['ref']} pin {c['pinnacle']} stats {c['p_stats']} ailleurs {c['others']}")
