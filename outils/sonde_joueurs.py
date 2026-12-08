"""Essai : que donne l'offre gratuite de football-data.org sur les joueurs ? (données publiques, la clé n'est jamais affichée)"""
import os, time, json, requests
K = (os.environ.get("FOOTBALL_DATA_KEY") or "").strip(); print("clé présente :", bool(K))
if not K: raise SystemExit(0)
def get(p):
    time.sleep(7); r = requests.get("https://api.football-data.org/v4" + p, headers={"X-Auth-Token": K}, timeout=30); print("\n==", p, r.status_code, {k: v for k, v in r.headers.items() if k.lower().startswith("x-request") or "available" in k.lower()}); return r.json()
for c in ("CL", "FL1", "PL", "PD", "SA", "FL2"):
    d = get(f"/competitions/{c}/scorers?limit=500"); s = d.get("scorers") or []
    print(d.get("message", ""), "joueurs", len(s), "saison", (d.get("season") or {}).get("startDate"), "passes connues", sum(x.get("assists") is not None for x in s), "matchs connus", sum(bool(x.get("playedMatches")) for x in s))
    for x in s[:3] + s[-2:]: print("  ", x["player"].get("name"), "|", x["team"].get("name"), x.get("playedMatches"), x.get("goals"), x.get("assists"), x.get("penalties"), x["player"].get("section") or x["player"].get("position"))
d = get("/competitions/CL/matches?status=FINISHED&limit=3"); m = (d.get("matches") or [{}])[-1]; print(json.dumps(m, ensure_ascii=False)[:900])
if m.get("id"): print(json.dumps(get(f"/matches/{m['id']}"), ensure_ascii=False)[:2500])
