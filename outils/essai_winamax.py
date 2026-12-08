"""Essai 5 : la veille complète pendant 4 minutes, sans base ni notification."""
import logging, time, sys
sys.path.insert(0, ".")
import requests
from valuebet import veille
from valuebet.sources import boost_pages
from valuebet.sources.direct import UA
logging.basicConfig(level=logging.INFO)
for u in ("https://www.unibet.fr/cotes-boostees", "https://www.unibet.fr/paris-football"):
    t = time.time(); r = requests.get(u, headers=UA, timeout=30); print(u, r.status_code, len(r.content), "octets", round(time.time() - t, 2), "s", len(boost_pages.parse_unibet(r.text)), "boosts", "captcha-delivery" in r.text); time.sleep(4)
v = veille.Veille(); t0 = time.time(); last = {}
while time.time() - t0 < 240:
    a = time.time(); v.look(); d = time.time() - a
    if v.changed():
        for book, rows in v.fresh().items():
            new = {(b["title"], b["text"]): b for b in rows}; old = last.get(book, {})
            for k, b in new.items():
                if k not in old or old[k]["odds"] != b["odds"]: print(f"{time.time() - t0:6.1f} s {book}", "NOUVEAU" if k not in old else f"{old[k]['odds']} ->", b["odds"], "avant", b["old"], b["start"], "|", *k, flush=True)
            for k in old.keys() - new.keys(): print(f"{time.time() - t0:6.1f} s {book} RETIRÉ", *k, flush=True)
            last[book] = new
        v.mark(v.fresh()); print("lecture", round(d, 2), "s", v.status(), flush=True)
    v.win.wait(5)
print("fin", v.status(), "dernier message reçu il y a", round(time.time() - v.win.heard, 1), "s"); v.close()
