"""Sonde 9 (branche de travail) : compétitions de football proposées par Unibet (pages publiques), et celles que la bourse suit."""
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path
from valuebet import cloud
from valuebet.sources import direct, smarkets as S, unibet_full
allp = Counter()
for i, p in enumerate(["", *direct.UNIBET_COUNTRIES, "espagne", "grece", "autriche", "suisse", "danemark", "croatie", "tchequie", "pologne", "europe", "monde"]):
    if i:
        time.sleep(2)
    try:
        page = direct.get_unibet("https://www.unibet.fr/paris-football" + (f"/{p}" if p else ""))
    except Exception as e:
        print(p or "accueil", type(e).__name__, str(e)[:60]); continue
    c = unibet_full.competitions(page)
    allp.update(c)
    print(p or "accueil", len(page), sorted(c)[:80])
print("toutes", sorted(allp))
F = S.events(S.Client(), cloud.utcnow(), 24 * 21)
print("bourse, 21 jours", Counter(x["slug"].split("/")[3] for x in F).most_common(90))
