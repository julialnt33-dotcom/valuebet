"""Sonde 2 (branche de travail) : structure exacte des réponses Smarkets et Polymarket."""
import json, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from valuebet.sonde import get, short
S = "https://api.smarkets.com/v3"
now = datetime.now(timezone.utc)
t0 = time.time()
E, url, par = [], f"{S}/events/", dict(state="upcoming", type="football_match", sort="start_datetime,id", limit=100, start_datetime_min=now.isoformat()[:19] + "Z", start_datetime_max=(now + timedelta(hours=72)).isoformat()[:19] + "Z")
for page in range(8):
    st, j, dt, n = get(url, **par)
    L = (j or {}).get("events") or []
    E += L
    nxt = ((j or {}).get("pagination") or {}).get("next_page")
    print("page", page, st, dt, n, len(L), str(nxt)[:160])
    if not nxt or not L:
        break
    url, par = (nxt if nxt.startswith("http") else f"{S}/events/{nxt}" if nxt.startswith("?") else "https://api.smarkets.com" + nxt), {}
print("== 1 événements 72 h :", len(E), "compétitions", Counter((e.get("full_slug") or "").split("/")[3] for e in E).most_common(60))
pl = [e for e in E if "premier-league" in (e.get("full_slug") or "") and "england" in e["full_slug"]] or E[:1]
e = pl[0]
print("événement", json.dumps({k: e[k] for k in ("id", "name", "short_name", "start_datetime", "state", "full_slug", "parent_id", "type") if k in e}, ensure_ascii=False, default=str))
st, j, dt, n = get(f"{S}/events/{e['id']}/markets/")
M = j["markets"]
print("marchés", len(M), dt, n)
print("exemple brut", short(M[0], 900))
ex = {}
for m in M:
    ex.setdefault((m.get("market_type") or {}).get("name"), []).append(m)
t = time.time()
ids = [m["id"] for m in M]
C, Q = {}, {}
for i in range(0, len(ids), 50):
    st, j, dt, n = get(f"{S}/markets/{','.join(ids[i:i + 50])}/contracts/")
    if i == 0:
        print("contrats", st, dt, n, short(j, 700))
    for c in (j or {}).get("contracts") or []:
        C.setdefault(c["market_id"], []).append(c)
    st, j, dt, n = get(f"{S}/markets/{','.join(ids[i:i + 50])}/quotes/")
    print("cotes", st, dt, n, len(j or {}))
    Q.update(j or {})
print("durée", round(time.time() - t, 1), "s")
for typ, L in sorted(ex.items(), key=lambda x: str(x[0])):
    m = L[0]
    cs = []
    for c in C.get(m["id"], [])[:4]:
        q = Q.get(c["id"], {})
        b, o = (q.get("bids") or [{}])[0], (q.get("offers") or [{}])[0]
        cs.append(f"{c.get('name')} [{(c.get('contract_type') or {}).get('name')}] {b.get('price')}/{o.get('price')} ({(b.get('quantity') or 0) // 10000}/{(o.get('quantity') or 0) // 10000})")
    print(f"{typ} x{len(L)} | {m.get('name')} | param {(m.get('market_type') or {}).get('param')} | {' ; '.join(cs)}")
print("== 2 Polymarket")
G = "https://gamma-api.polymarket.com"
for q in (dict(series_id=10188, active="true", closed="false", limit=8, order="startTime", ascending="true", start_time_min=now.isoformat()[:19] + "Z"),
          dict(tag_slug="soccer", active="true", closed="false", limit=8, order="startTime", ascending="true", start_time_min=now.isoformat()[:19] + "Z")):
    st, ev, dt, n = get(f"{G}/events", **q)
    print(st, dt, n, [(x.get("slug"), x.get("startTime"), len(x.get("markets") or [])) for x in ev or [] if isinstance(x, dict)][:10])
