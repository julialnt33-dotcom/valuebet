import sys, os, re, json, time, html; sys.path.insert(0, ".")
import requests
from valuebet.sources import direct
from valuebet import cloud
t = requests.get("https://www.unibet.fr/paris-football", headers=direct.UA, timeout=30).text
for b in t.split('class="psel-event__link"')[1:]:
    h = re.search(r'href="([^"]*)"', b)
    if h and "boost" in h[1]:
        c = re.sub(r"<!--.*?-->", "", b.split("</psel-event-main>")[0]); print("U", h[1].split("/")[-1], "|", re.findall(r"<(?:p|caption)[^>]*>\s*(.*?)\s*</(?:p|caption)>", c, re.S))
H = {"X-Secret": os.environ.get("PULSESCORE_KEY", ""), "Accept-Encoding": "gzip"}
for book in ("betclic", "winamax"):
    time.sleep(1.5)
    g = requests.get(f"{cloud.PS_BASE}/{book}/soccer/leagues", params={"page": 1, "limit": 500}, timeout=60, headers=H)
    j = g.json() if g.status_code == 200 else {}
    L = j.get("leagues") if isinstance(j, dict) else j
    names = [(x if isinstance(x, str) else x.get("name") or x.get("league") or str(x)) for x in (L or [])]
    print("P", book, g.status_code, (list(j) if isinstance(j, dict) else ""), len(names), [n for n in names if re.search(r"(?i)boost|super|sp[ée]cia|promo|grosse|flash|cote", n)], names[:10])
for u in ("https://www.sportytrader.com/robots.txt", "https://www.ruedesjoueurs.com/robots.txt", "https://www.wincomparator.com/robots.txt", "https://www.coteur.com/robots.txt"):
    try:
        q = requests.get(u, headers=direct.UA, timeout=20); print("S", u, q.status_code, re.sub(r"\s*\n\s*", " ; ", q.text)[:500] if q.status_code == 200 else "")
    except Exception as e: print("S", u, type(e).__name__)
