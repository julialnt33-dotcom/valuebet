"""Sonde 13 (branche de travail) : les compétitions Unibet sont-elles lues en vrai ? Totaux seulement."""
from collections import Counter
from valuebet import cloud, coffre, db
from valuebet.sources import direct
from pathlib import Path
coffre.restore(Path("live"))
con = db.connect("live/state.db"); now = cloud.utcnow()
ago = lambda t: round((now - cloud._utc(t)).total_seconds() / 3600, 1) if t else None
paths = {**((db.kv_get(con, "ub_paths") or {}).get("paths") or {}), **direct.UNIBET_PAGES}
print("chemins Unibet", len(paths), "relus il y a", ago((db.kv_get(con, "ub_paths") or {}).get("at")), "h")
evc = Counter(r["league"] for r in db.rows(con, "SELECT league FROM c_events WHERE start > ?", (now.isoformat(),)))
for lg in sorted(paths):
    kick = db.kv_get(con, f"ub_kick:{lg}")
    nxt = min((k for k in (kick or []) if k > now.isoformat()), default=None)
    print(f"{lg[7:]:32} lu il y a {ago(db.kv_get(con, f'c_last:direct-unibet-fr:{lg}'))} h | matchs page {len(db.kv_get(con, f'ub_ev:{lg}') or [])}"
          f" | prochain dans {round((cloud._utc(nxt) - now).total_seconds() / 3600, 1) if nxt else None} h | c_events à venir {evc.get(lg, 0)}")
