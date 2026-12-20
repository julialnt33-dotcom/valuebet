"""Sonde 12 (branche de travail) : état des passages réels de la nouvelle version. Totaux seulement."""
import json
from collections import Counter
from pathlib import Path
from valuebet import bourse, cloud, coffre, db
out = Path("live"); coffre.restore(out)
con = db.connect("live/state.db"); now = cloud.utcnow()
age = lambda t: round((now - cloud._utc(t)).total_seconds() / 60) if t else None
print("passage il y a", age(db.kv_get(con, "latest_run") if isinstance(db.kv_get(con, "latest_run"), str) else None), "pauses", {r["key"][13:]: (db.kv_get(con, r["key"]) or {}).get("until") for r in db.rows(con, "SELECT key FROM kv WHERE key LIKE 'direct_pause:%'")})
ev = {r["id"]: r for r in db.rows(con, "SELECT * FROM c_events WHERE start > ?", (now.isoformat(),))}
for lg in sorted({e["league"] for e in ev.values()}):
    ids = [k for k, e in ev.items() if e["league"] == lg]
    q = db.rows(con, f"SELECT book, MAX(fetched_at) m, COUNT(DISTINCT event) n, COUNT(*) c FROM c_quotes WHERE event IN ({','.join('?' * len(ids))}) GROUP BY book", ids)
    print(lg[7:], len(ids), {r["book"]: (r["n"], r["c"], f"{age(r['m'])} min") for r in q})
h = db.rows(con, "SELECT event, COUNT(*) n, MIN(at) a, MAX(at) b FROM c_bourse_h GROUP BY event")
print("historique bourse", len(h), "matchs, lignes", sum(r["n"] for r in h), "dernier il y a", age(max(r["b"] for r in h)) if h else None)
wx = db.kv_get(con, "wx_matches") or {}
print("Winamax page football il y a", age(wx.get("at")), "min, matchs", len(wx.get("list") or []))
print("quotas", {k: db.kv_get(con, k) for k in ("oddsapi_remaining", f"ps_used:{now:%Y-%m}", f"ps_day:{now:%Y-%m-%d}", f"oa_day:{now:%Y-%m-%d}")})
print("bourse au dernier passage", Counter(round((now - cloud._utc(b.at)).total_seconds() / 60) for b in bourse.load(con).values()))
