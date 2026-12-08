"""Structure des pages Unibet (compétitions suivies) : adresses, données des matchs."""
import re, time, requests
from pathlib import Path
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)",
      "Accept-Language": "fr-FR,fr;q=0.9"}
out = Path("pages"); out.mkdir(exist_ok=True)
r = requests.get("https://www.unibet.fr/paris-football", headers=UA, timeout=30)
(out / "football.html").write_text(r.text)
links = sorted(set(re.findall(r'href="(/paris-football/[a-z0-9-]+/[a-z0-9-]+)"', r.text)))
print("\n".join(links))
want = [l for l in links if re.search(r"ligue-des-champions$|premier-league$|ligue-1[a-z0-9-]*$|ligue-2[a-z0-9-]*$|laliga$|liga$|serie-a$", l)]
print("VOULUS", want)
for l in want[:8]:
    time.sleep(3)
    r = requests.get("https://www.unibet.fr" + l, headers=UA, timeout=30)
    print(l, r.status_code, len(r.text), len(re.findall(r'"@type":"SportsEvent"', r.text)))
    (out / (l.strip("/").replace("/", "_") + ".html")).write_text(r.text)
