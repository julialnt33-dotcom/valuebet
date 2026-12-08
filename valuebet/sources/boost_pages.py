"""Listes publiques de cotes boostées.

  - Unibet : section « Cotes boostées » de sa page football (texte, ancienne cote, mise maximale) ;
  - Winamax : page « Cotes boostées » de Coteur.com, qui les recense (page ouverte aux robots, source citée sur le site).
    Elle sert aussi de secours pour Unibet ;
  - Betclic : aucune source, son site refuse les robots. Ses boosts se testent à la main dans l'onglet.

Chaque boost : {book, title, text, odds, old, max, start}. `start` (UTC) est absent chez Winamax.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone

import requests

from .direct import PARIS, UA, Refused, _check, _odds

COTEUR = "https://www.coteur.com/cotes-boostees"
COTEUR_BOOKS = {"20": "unibet-fr", "33": "winamax"}
OLD = re.compile(r"\(\s*(\d+[.,]\d+)\s*->\s*(\d+[.,]\d+)(?:\s*/\s*mise max\s*:?\s*(\d+)\s*€?)?\s*\)", re.I)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _details(text: str) -> tuple[str, float | None, int | None]:
    """« CB - Rome gagne (2.50 -> 2.90 / Mise max 25 €) - 90 Mins » → (« Rome gagne », 2,5, 25)."""
    m = OLD.search(text)
    old, mx = (_odds(m[1]), int(m[3]) if m[3] else None) if m else (None, None)
    text = re.sub(r"\s*-\s*90 mins?\s*$", "", OLD.sub("", text), flags=re.I)
    text = re.sub(r"^\s*CB\b[^-]{0,12}-\s*", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip(), old, mx


def parse_unibet(page: str) -> list[dict]:
    m = re.search(r'<script id="sport-main-jsonLd"[^>]*>(.*?)</script>', page, re.S)
    starts = {}
    for e in json.loads(m[1]) if m else []:
        k = re.search(r"/(\d+)/[^/]*$", e.get("url") or "")
        if k and e.get("startDate"):
            d = datetime.fromisoformat(e["startDate"])
            starts[k[1]] = (d if d.tzinfo else d.replace(tzinfo=PARIS)).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    out = []
    for block in page.split('class="psel-event__link"')[1:]:
        block = re.sub(r"<!--.*?-->", "", block.split("</psel-event-main>")[0], flags=re.S)
        href = re.search(r'href="([^"]*/cotes-boost[^"]*/(\d+)/[^"/]*)"', block)
        bet = re.search(r'class="psel-bet-option"[^>]*>(.*?)</p>', block, re.S)
        cells = re.findall(r'psel-outcome__data">\s*(.*?)\s*</span>', block, re.S)
        if not href or not bet or len(cells) != 1:         # une seule issue (« Oui ») : c'est le boost
            continue
        names = [_clean(x) for x in re.findall(r'psel-opponent__name">(.*?)</span>', block, re.S)]
        text, old, mx = _details(_clean(bet[1]))
        odds = _odds(cells[0])
        if odds and text:
            out.append({"book": "unibet-fr", "title": " - ".join(names[:2]), "text": text, "odds": odds, "old": old,
                        "max": mx, "start": starts.get(href[2])})
    return out


def parse_coteur(page: str) -> list[dict]:
    out = []
    for card in re.split(r'<div class="custom-card', page)[1:]:
        b = re.search(r"/logo/bookid/(\d+)\.", card)
        title = re.search(r'<span class="badge bg-light[^>]*>(.*?)</span>', card, re.S)
        text = re.search(r'<h5 class="card-title[^>]*>(.*?)</h5>', card, re.S)
        odds = re.search(r'<span class="display-6[^>]*>(.*?)</span>', card, re.S)
        if not (b and title and text and odds) or b[1] not in COTEUR_BOOKS:
            continue
        o = _odds(_clean(odds[1]))
        tx, old, mx = _details(re.sub(r"\s+Oui\s*$", "", _clean(text[1])))
        lim = re.search(r"Max\s*:?\s*(\d+)\s*€", card)
        if o and tx:
            out.append({"book": COTEUR_BOOKS[b[1]], "title": re.sub(r"^Cote Boost[ée]e\s*:\s*", "", _clean(title[1])), "text": tx,
                        "odds": o, "old": old, "max": mx or (int(lim[1]) if lim else None), "start": None})
    return out


def unibet(session=requests) -> list[dict]:
    r = session.get("https://www.unibet.fr/paris-football", headers=UA, timeout=30)
    _check(r)
    if 'id="sport-main-jsonLd"' not in r.text and "captcha-delivery" in r.text:
        raise Refused("captcha")
    return parse_unibet(r.text)


def coteur(session=requests) -> list[dict]:
    r = session.get(COTEUR, headers=UA, timeout=30)
    _check(r)
    r.encoding = "utf-8"
    return parse_coteur(r.text)
