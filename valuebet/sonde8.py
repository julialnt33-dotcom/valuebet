"""Sonde 8 (branche de travail) : noms d'équipes Unibet et Smarkets, compétition par compétition (matchs publics des 7 prochains jours)."""
import time
from datetime import datetime, timedelta
from pathlib import Path
from valuebet import bourse, cloud, coffre, db
from valuebet.sources import direct, smarkets as S
from valuebet.teams import same_team
coffre.restore(Path("live"))
con = db.connect("live/state.db")
now = cloud.utcnow()
api = S.Client()
F = S.events(api, now, 240)
print("Smarkets", len(F))
paths = cloud.unibet_paths(con, now)
print("compétitions Unibet", len(paths))
n = ok = 0
for i, (lg, path) in enumerate(paths.items()):
    if i:
        time.sleep(2)
    try:
        evs = direct.unibet(lg, path=path)
    except Exception as e:
        print(lg, type(e).__name__); continue
    M = {str(j): {"home": e["home"], "away": e["away"], "start": datetime.fromisoformat(e["startTime"]).replace(tzinfo=None)} for j, e in enumerate(evs) if datetime.fromisoformat(e["startTime"]).replace(tzinfo=None) < now + timedelta(hours=240)}
    P = S.pair(F, M)
    n += len(M); ok += len(P)
    miss = [(e["home"], e["away"], str(e["start"])[5:16], [(x["home"], x["away"]) for x in F if abs((x["start"] - e["start"]).total_seconds()) < 1300 and (same_team(x["home"], e["home"]) or same_team(x["away"], e["away"]))]) for j, e in M.items() if j not in P]
    print(f"{lg[7:]} : {len(P)}/{len(M)}", miss if miss else "")
    used = {x["id"] for x in P.values()}
print("total", ok, "/", n)
T = {}
for x in F:
    T.setdefault(x["slug"].split("/")[3], []).append(f"{x['home']} | {x['away']} {str(x['start'])[5:16]}")
for k in ("greece-super-league", "greece-cup", "belgium-first-division-a", "portugal-primeira-liga", "scotland-premiership", "italy-serie-b", "england-championship", "turkey-super-lig", "netherlands-eredivisie", "germany-bundesliga", "france-ligue-1", "france-ligue-2", "spain-la-liga-2"):
    if k in T:
        print(k, T[k])
