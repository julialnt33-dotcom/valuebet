import base64, json, time, zlib, requests
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de statistiques publiques; +https://github.com/julialnt33-dotcom/valuebet)"}
s = requests.Session(); s.headers.update(UA); B = "https://fantasy.premierleague.com/api/"
d = s.get(B + "bootstrap-static/", timeout=40).json(); time.sleep(3)
K = ("id", "first_name", "second_name", "web_name", "known_name", "team", "element_type", "minutes", "starts", "goals_scored", "assists", "expected_goals", "expected_assists", "penalties_order", "status", "chance_of_playing_next_round", "news")
out = {"elements": [{k: e.get(k) for k in K} for e in d["elements"]], "teams": [{k: t.get(k) for k in ("id", "name", "short_name")} for t in d["teams"]], "events": [{k: e.get(k) for k in ("id", "finished", "deadline_time", "is_current", "is_next")} for e in d["events"]]}
cur = max(e["id"] for e in d["events"] if e["finished"])
f = s.get(B + f"fixtures/?event={cur}", timeout=40).json(); time.sleep(3); l = s.get(B + f"event/{cur}/live/", timeout=40).json()
out["fixtures"] = f[:3]; out["live"] = {"elements": [{"id": x["id"], "stats": {k: x["stats"].get(k) for k in ("minutes", "goals_scored", "assists", "starts")}, "explain": x["explain"][:1]} for x in l["elements"][:40]]}
z = base64.b64encode(zlib.compress(json.dumps(out, ensure_ascii=False).encode(), 9)).decode(); print("DEBUT", cur, len(z))
for i in range(0, len(z), 3000): print("Z" + z[i:i + 3000])
print("FIN")
