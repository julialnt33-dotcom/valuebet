"""Sonde 10 (branche de travail) : les équipes des nouveaux championnats sont-elles reconnues (Unibet, bourse, fichiers de résultats) ?"""
import time
from datetime import datetime, timedelta
from pathlib import Path
from valuebet import cloud, coffre, db, membres
from valuebet.sources import direct, smarkets as S
from valuebet.teams import same_team
coffre.restore(Path("live"))
con = db.connect("live/state.db")
now = cloud.utcnow()
F = S.events(S.Client(), now, 24 * 21)
tot = ok = 0
for i, lg in enumerate(x for x in direct.UNIBET_PAGES if x not in ("soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a")):
    if i:
        time.sleep(2)
    try:
        evs = direct.unibet(lg)
    except Exception as e:
        print(lg[7:], type(e).__name__); evs = []
    T = membres.teams(con, lg, now)
    names = sorted({n for e in evs for n in (e["home"], e["away"])})
    bad = [n for n in names if T and not any(same_team(n, t) for t in T)]
    M = {str(j): {"home": e["home"], "away": e["away"], "start": datetime.fromisoformat(e["startTime"]).replace(tzinfo=None)} for j, e in enumerate(evs)}
    P = S.pair(F, M)
    tot += len(M); ok += len(P)
    miss = [(M[j]["home"], M[j]["away"], [(x["home"], x["away"]) for x in F if abs((x["start"] - M[j]["start"]).total_seconds()) < 1300 and (same_team(x["home"], M[j]["home"]) or same_team(x["away"], M[j]["away"]))]) for j in M if j not in P]
    print(f"{lg[7:]} : {len(evs)} matchs, bourse {len(P)}, équipes inconnues {bad}" + (f" ; fichier {T}" if bad else "") + (f" ; sans bourse {miss[:8]}" if miss else ""))
    # dans l'autre sens : deux équipes différentes confondues ?
    if T:
        dbl = [(n, [t for t in T if same_team(n, t)]) for n in names if sum(same_team(n, t) for t in T) > 1]
        if dbl:
            print("   ambigu", dbl)
print("total", ok, "/", tot)
