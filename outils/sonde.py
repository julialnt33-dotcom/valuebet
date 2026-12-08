"""Essai réel des relevés directs sur une copie de l'état en ligne (rien n'est publié, aucune notification)."""
import sys; sys.path.insert(0, ".")
import os
from valuebet import cloud, db
con = db.connect("live/state.db"); con.executescript(cloud.SCHEMA)
idx = cloud.load_index(con); mins = cloud.schedule(con, "")
print("R prochains matchs", {k: round(v) for k, v in mins.items()})
got, rep = cloud.fetch_direct(con, {k: min(v, 71 * 60) for k, v in mins.items()}, os.environ.get("APIFY_TOKEN", ""))
print("R compte rendu", rep)
for (b, lg), evs in got.items():
    known = [e for e in evs if idx.resolve(e, lg, create=False)]
    print(f"R {b} {lg} : {len(evs)} matchs lus, {len(known)} rattachés ; non rattachés :",
          [(e['home'], e['away'], e['startTime']) for e in evs if e not in known][:6])
q, moved = cloud.direct_moves(con, idx, got)
for e in {x.event for x in q}:
    d = {x.outcome: x.odds for x in q if x.event == e}
    st = {r["outcome"]: (r["odds"], r["fetched_at"][11:16]) for r in db.rows(con, "SELECT * FROM c_quotes WHERE event=? AND book='unibet-fr' AND market='MATCH_RESULT' AND period='FULL_TIME'", (e,))}
    print("R", idx.events[e]["home"], "-", idx.events[e]["away"], "direct", list(d.values()), "| en base", [st.get(k) for k in ("HOME", "DRAW", "AWAY")], "BOUGE" if e in moved else "")
print("R à relire", cloud.leagues_to_resync(idx, moved), "| enregistrés", cloud.store_direct(con, q, moved, set()))
