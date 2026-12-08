"""Essai : la page publique « Cotes boostées » de Winamax est-elle lisible par notre robot, identifié, sans contournement ?"""
import json, re, time, urllib.robotparser
import requests
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)", "Accept-Language": "fr-FR,fr;q=0.9"}
s = requests.Session(); s.headers.update(UA)
r = s.get("https://www.winamax.fr/robots.txt", timeout=20); print("robots.txt", r.status_code)
rp = urllib.robotparser.RobotFileParser(); rp.parse(r.text.splitlines() if r.ok else [])
for url in ("https://www.winamax.fr/paris-sportifs/sports/100000", "https://www.winamax.fr/paris-sportifs"):
    if not r.ok or not rp.can_fetch(UA["User-Agent"], url):
        print("non autorisé", url); continue
    time.sleep(3); t = time.time(); x = s.get(url, timeout=30)
    print(url, x.status_code, x.url, len(x.text), "octets", round(time.time() - t, 2), "s", {k: v for k, v in x.headers.items() if k.lower() in ("server", "cache-control", "etag", "last-modified", "age", "x-cache", "cf-mitigated", "x-datadome")})
    if x.status_code != 200: print(re.sub(r"<[^>]+>|\s+", " ", x.text)[:300]); break
    m = re.search(r"PRELOADED_STATE\s*=\s*", x.text)
    print("captcha :", bool(re.search("captcha|datadome", x.text, re.I)), "| données intégrées :", bool(m))
    if not m: print(re.sub(r"<script.*?</script>|<[^>]+>|\s+", " ", x.text, flags=re.S)[:500]); continue
    d, _ = json.JSONDecoder().raw_decode(x.text[m.end():])
    print({k: (len(v) if hasattr(v, "__len__") else v) for k, v in d.items()})
    print("sports :", [(k, v.get("sportName")) for k, v in d.get("sports", {}).items() if "oost" in json.dumps(v, ensure_ascii=False)])
    B = [(k, v) for k, v in d.get("matches", {}).items() if str(v.get("sportId")) == "100000" or "boost" in json.dumps(v, ensure_ascii=False).lower()]
    print("boosts :", len(B))
    for k, v in B[:40]:
        b = d["bets"].get(str(v.get("mainBetId"))) or {}
        print("-", v.get("title"), "|", v.get("sportId"), v.get("matchStart"), v.get("status"), "|", b.get("betTitle"), "|", [(d["outcomes"].get(str(o), {}).get("label"), d["odds"].get(str(o))) for o in b.get("outcomes", [])])
    if B: print("exemple brut :", json.dumps({"match": B[0][1], "bet": d["bets"].get(str(B[0][1].get("mainBetId")))}, ensure_ascii=False)[:3000]); break
