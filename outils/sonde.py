import sys, os, re, json, time, html; sys.path.insert(0, ".")
import requests
from valuebet.sources import direct
from valuebet import cloud
# --- Unibet
r = requests.get("https://www.unibet.fr/paris-football", headers=direct.UA, timeout=30)
t = r.text
links = sorted(set(re.findall(r'href="(/paris[a-z0-9/-]*boost[a-z0-9/-]*)"', t)))
print("U liens", [l for l in links if not re.search(r"/\d+/", l)], "événements", len([l for l in links if re.search(r"/\d+/", l)]))
def blocks(page):
    for b in page.split('class="psel-event__link"')[1:]:
        h = re.search(r'href="([^"]*)"', b)
        if h and "boost" in h[1]:
            name = re.findall(r'psel-opponent__name">\s*(.*?)\s*<', b)[:2]
            txt = re.findall(r'<p class="psel-event[^"]*"[^>]*>\s*(.*?)\s*</p>', b, re.S)[:4]
            tim = re.findall(r'<time[^>]*>(.*?)</time>', b)[:1]
            cells = re.findall(r'(?:psel-outcome__label">|psel-market__head">)\s*(.*?)\s*</(?:span|th)>.*?psel-outcome__data">\s*(.*?)\s*</span>', b.split("</psel-templates>")[0], re.S)[:6]
            yield h[1], name, [html.unescape(x) for x in txt], tim, cells
seen = set()
for x in blocks(t): seen.add(x[0]); print("U", x)
ld = re.search(r'<script id="sport-main-jsonLd"[^>]*>(.*?)</script>', t, re.S)
for e in json.loads(ld[1]) if ld else []:
    if "boost" in (e.get("url") or ""): print("ULD", e.get("name"), e.get("startDate"), e.get("url"))
for p in {"/".join(l.split("/")[:4]) for l in links}:
    time.sleep(3); q = requests.get("https://www.unibet.fr" + p, headers=direct.UA, timeout=30); print("U page", p, q.status_code, len(q.text))
    for x in blocks(q.text):
        if x[0] not in seen: seen.add(x[0]); print("U+", x)
# --- Winamax (Apify)
tok = os.environ.get("APIFY_TOKEN", "").strip()
r = requests.post(f"https://api.apify.com/v2/acts/{direct.APIFY_ACTOR}/run-sync-get-dataset-items", timeout=200, params={"timeout": 150, "memory": 256},
    headers={"Authorization": f"Bearer {tok}"}, json={"country": "FR", "sports": ["football"], "markets": ["other", "both_teams_to_score", "over_under", "handicap"], "includeLive": False, "competitions": [], "maxItems": 300})
rows = r.json() if r.status_code < 300 else []
print("W", r.status_code, len(rows), {(x["marketType"], x["marketName"]) for x in rows} if rows else "")
for x in rows[:25]: print("W", x["competition"], x["country"], x["eventName"], x["marketName"], x["outcomeName"], x["oddsDecimal"])
# --- PulseScore (2 requêtes) : marchés boostés dans les tableaux complets de Betclic et Winamax
key = os.environ.get("PULSESCORE_KEY", "")
from urllib.parse import quote
for book in ("betclic", "winamax"):
    time.sleep(1.5)
    g = requests.get(f"{cloud.PS_BASE}/{book}/soccer/leagues/{quote('Ligue des Champions', safe='')}/events", params={"page": 1, "limit": 50}, timeout=60, headers={"X-Secret": key, "Accept-Encoding": "gzip"})
    evs = (g.json().get("events") or []) if g.status_code == 200 else []
    from collections import Counter
    c = Counter(); hit = []
    for e in evs:
        for m in e.get("markets") or []:
            raw = str(m.get("rawName") or m.get("name") or "")
            if (m.get("canonicalMarket") or "OTHER") == "OTHER": c[re.sub(r"\(.*?\)", "", raw)[:60]] += 1
            if re.search(r"(?i)boost|super cote|grosse cote|cote.{0,3}(max|bonus)", json.dumps(m, ensure_ascii=False)): hit.append((e.get("home"), e.get("away"), m))
    print("P", book, g.status_code, len(evs), "matchs ; marchés boostés", len(hit), "| OTHER les plus fréquents", c.most_common(25))
    if evs: print("P clés", list(evs[0]), list((evs[0].get("markets") or [{}])[0]))
    for h, a, m in hit[:12]: print("P+", h, a, json.dumps(m, ensure_ascii=False)[:700])
