import os, sys, tempfile
sys.path.insert(0, ".")
from datetime import datetime
import requests
from valuebet import db, joueurs as J
K = (os.environ.get("FOOTBALL_DATA_KEY") or "").strip(); print("clé présente :", bool(K))
con = db.connect(tempfile.mkdtemp() + "/j.db"); con.executescript(J.SCHEMA)
print(J.refresh(con, datetime(2026, 12, 8, 18)))
S = J.Squads(db.kv_get(con, "joueurs:PL"))
r = J._fpl_round(requests, datetime(2026, 12, 5, 12, 30)); N = {p["id"]: p["name"] for p in db.kv_get(con, "joueurs:PL")}
print("5 décembre :", len(r), "joueurs ; buteurs :", [(N.get(k), v) for k, v in r.items() if v[1]][:25])
for c in ("CL", "FL1", "PD", "SA", "BL1"):
    P = db.kv_get(con, f"joueurs:{c}") or []; print(c, len(P), "matchs connus", sum(p["played"] > 0 for p in P), "passes connues", sum(p["a"] is not None for p in P), [(p["name"], p["team"], p["played"], p["g"], p["a"], p["pos"], p["keys"]) for p in P[:4]])
