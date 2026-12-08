"""Diagnostic : notes ClubElo, ajustement du modèle Elo et comparaison avec Pinnacle sur les matchs de LDC à venir."""
import json, sqlite3, sys, time
from collections import defaultdict
from datetime import datetime, timedelta
sys.path.insert(0, ".")
from valuebet import elo, board_engine
from valuebet.boards import Quote
from valuebet.sources import football_data

t = time.time()
now = datetime.utcnow()
rt = elo.fetch()
print("clubs notés :", len(rt), f"({time.time()-t:.0f}s)")
con = sqlite3.connect("live/state.db"); con.row_factory = sqlite3.Row
evs = {r["id"]: dict(r) for r in con.execute("SELECT * FROM c_events WHERE league='soccer_uefa_champs_league' AND start > ?", (now.isoformat(),))}
miss = []
for e in evs.values():
    for side in ("home", "away"):
        n = elo.find(e[side], rt)
        if not n: miss.append(e[side])
print("équipes LDC sans note :", sorted(set(miss)))
frames = {}
for code in elo.FD_CODES:
    football_data.download(code, seasons=["2425", "2526"])
    df = football_data.load(code)
    frames[code] = df[df["date"] >= now - timedelta(days=500)]
print("matchs historiques :", {k: len(v) for k, v in frames.items()})
t = time.time(); snaps = elo.snapshots((now - timedelta(days=500)).date(), (now - timedelta(days=1)).date()); print("pages datées :", len(snaps), f"({time.time()-t:.0f}s)")
t = time.time(); rows = elo.history(frames, snaps); print("matchs avec notes :", len(rows), f"({time.time()-t:.0f}s)")
t = time.time(); p = elo.fit(rows); print("ajustement :", json.dumps(p, ensure_ascii=False), f"({time.time()-t:.0f}s)")
qs = [Quote(q["event"], q["book"], q["market"], q["period"], q["line"], q["outcome"], q["label"], q["odds"], q["fetched_at"])
      for q in con.execute("SELECT * FROM c_quotes WHERE book='ps3838' AND market='MATCH_RESULT' AND period='FULL_TIME'")]
nv = board_engine.no_vig(qs)
print("--- Elo face à Pinnacle (1 / N / 2)")
for eid, e in sorted(evs.items(), key=lambda x: x[1]["start"]):
    h, a = elo.find(e["home"], rt), elo.find(e["away"], rt)
    if not h or not a: continue
    mp = elo.match_probs_from(p, rt[h]["elo"], rt[a]["elo"])
    pe = [mp.prob("MATCH_RESULT", "FULL_TIME", "", o) for o in ("HOME", "DRAW", "AWAY")]
    pp = [nv.get((eid, "MATCH_RESULT", "FULL_TIME", "", o), {}).get("ps3838") for o in ("HOME", "DRAW", "AWAY")]
    print(f"{e['start'][5:16]} {e['home'][:20]:20} ({h} {rt[h]['elo']:.0f}) – {e['away'][:20]:20} ({a} {rt[a]['elo']:.0f}) | Elo {' '.join(f'{x:.2f}' for x in pe)} | Pinnacle {' '.join(f'{x:.2f}' if x else '–' for x in pp)}")
