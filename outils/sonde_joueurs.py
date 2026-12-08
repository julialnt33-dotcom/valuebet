import os, sys, tempfile, time
sys.path.insert(0, ".")
from collections import Counter
from datetime import datetime
import requests
from valuebet import db, joueurs as J
K = (os.environ.get("FOOTBALL_DATA_KEY") or "").strip(); print("clé présente :", bool(K))
con = db.connect(tempfile.mkdtemp() + "/j.db"); con.executescript(J.SCHEMA)
print(J.refresh(con, datetime(2026, 12, 8, 19)))
for c in J.FDO_COMPS:
    P = db.kv_get(con, f"joueurs:{c}") or []; T = Counter(p["team"] for p in P)
    print("\n==", c, len(P), "joueurs", len(T), "équipes | matchs connus", sum(p["played"] > 0 for p in P), "| passes connues", sum(p["a"] is not None for p in P), "| postes", Counter(p["pos"] for p in P))
    for p in P[:5] + P[-3:]: print("  ", p["name"], "|", p["team"], "| matchs", p["played"], "buts", p["g"], "passes", p["a"], "pen", p["pens"], p["pos"], p["keys"])
    print("  ", dict(T.most_common(4)), "... les moins fournies", dict(T.most_common()[-4:]))
if K:
    time.sleep(7); r = requests.get(J.FDO + "CL/scorers?limit=2", headers={"X-Auth-Token": K}, timeout=30); d = r.json(); print("\nbrut", r.status_code, {k: d.get(k) for k in ("count", "filters", "season", "message")}, d.get("scorers"))
