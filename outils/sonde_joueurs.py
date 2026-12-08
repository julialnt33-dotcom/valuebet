"""Essai : sources publiques de statistiques de joueurs, sans clé, lues par notre robot identifié si leur robots.txt le permet."""
import json, re, time, urllib.robotparser
import requests
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de statistiques publiques; +https://github.com/julialnt33-dotcom/valuebet)", "Accept-Language": "fr-FR,fr;q=0.9"}
s = requests.Session(); s.headers.update(UA)
def allowed(host, path):
    r = s.get(f"https://{host}/robots.txt", timeout=20); t = r.text if r.status_code == 200 else ""
    print(f"\n#### {host} robots.txt {r.status_code}\n" + t[:700])
    rp = urllib.robotparser.RobotFileParser(); rp.parse(t.splitlines()); ok = r.status_code == 404 or (r.status_code == 200 and rp.can_fetch(UA["User-Agent"], f"https://{host}{path}")); print("autorisé", path, ok); time.sleep(2); return ok
if allowed("fantasy.premierleague.com", "/api/bootstrap-static/"):
    r = s.get("https://fantasy.premierleague.com/api/bootstrap-static/", timeout=40); print("FPL", r.status_code, len(r.content))
    if r.ok:
        d = r.json(); e = sorted(d["elements"], key=lambda x: -x["goals_scored"]); print(len(e), "joueurs", list(e[0].keys()))
        for x in e[:4]: print({k: x.get(k) for k in ("first_name", "second_name", "web_name", "minutes", "starts", "goals_scored", "assists", "expected_goals", "expected_assists", "penalties_order", "chance_of_playing_next_round", "status")})
if allowed("understat.com", "/league/Ligue_1"):
    r = s.get("https://understat.com/league/Ligue_1", timeout=40); print("Understat", r.status_code, len(r.text), re.findall(r"var (\w+)\s*=", r.text)[:10], re.findall(r'src="([^"]+\.js[^"]*)"', r.text)[:10])
    m = re.search(r"playersData\s*=\s*JSON\.parse\('(.*?)'\)", r.text)
    if m:
        P = json.loads(m[1].encode().decode("unicode_escape").encode("latin1").decode("utf-8")); print(len(P), "joueurs", P[:3])
    else: print(re.sub(r"<[^>]+>|\s+", " ", r.text)[:500])
