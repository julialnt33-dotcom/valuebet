"""Sonde 9 bis (branche de travail) : que contiennent les pages de pays d'Unibet (pages publiques) ?"""
import json, re, time
from collections import Counter
from valuebet.sources import direct
for i, p in enumerate(["angleterre", "belgique", "ecosse", "portugal", "italie", "pays-bas", "turquie", "angleterre/championship", "belgique/pro-league", "belgique/jupiler-pro-league", "belgique/d1-belgique", "ecosse/premiership", "ecosse/d1-ecosse", "italie/serie-b", "portugal/liga-portugal", "angleterre/fa-cup", "pays-bas/eredivisie", "angleterre/d2-angleterre", "italie/d2-italie", "portugal/d1-portugal", "pays-bas/d1-pays-bas", "turquie/d1-turquie"]):
    if i:
        time.sleep(2)
    try:
        page = direct.get_unibet("https://www.unibet.fr/paris-football/" + p)
    except Exception as e:
        print(p, type(e).__name__, str(e)[:40]); continue
    m = re.search(r'<script id="sport-main-jsonLd"[^>]*>(.*?)</script>', page, re.S)
    ev = json.loads(m[1]) if m else []
    urls = Counter("/".join((e.get("url") or "").split("/")[4:6]) for e in ev)
    links = Counter(re.findall(r'/paris-football/([a-z0-9-]+/[a-z0-9-]+)', page))
    print(p, len(page), "titre", (re.search(r"<title>(.*?)</title>", page, re.S) or ["", ""])[1].strip()[:90], "| matchs", len(ev), dict(urls.most_common(8)), "| liens", dict(links.most_common(14)), "| cotes", len(direct.parse_unibet(page)))
