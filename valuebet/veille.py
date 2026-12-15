"""Veille des cotes boostées entre deux passages : un boost trop généreux est souvent corrigé en quelques minutes.

  - Winamax : sa page publique « Cotes boostées » reste ouverte dans un navigateur sans écran, comme chez n'importe quel
    visiteur. Elle se met à jour toute seule ; on la relit toutes les 5 secondes, sans nouvelle requête.
  - Unibet : sa page publique est relue toutes les 2 minutes (10 minutes la nuit).

Robot identifié, aucun compte, aucun pari, pages permises par les robots.txt. Un refus (401, 403, 429, captcha) met la
source en pause 6 h, sans contournement : Coteur.com prend alors le relais, comme avant.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timezone

from .sources import boost_pages
from .sources.direct import PARIS, UA, Refused, _odds

log = logging.getLogger("valuebet.veille")
WINAMAX = "https://www.winamax.fr/paris-sportifs/sports/100000"
STEP_S, PAUSE_S, FRESH_S = 5, 6 * 3600, 240
QUIET_S, RELOAD_S = 150, 2 * 3600            # page muette, ou ouverte depuis longtemps : on la recharge

# Une carte, dans l'ordre : heure ou compte à rebours, titre, pari, ancienne cote, (nombre de parieurs), bouton de la cote boostée.
# On part de chaque bouton et on remonte au plus petit bloc qui commence par une heure.
CARDS = """() => { const out = [], B = [...document.querySelectorAll('[data-testid^="odd-button-"]')];
  for (const b of B) { let c = b, L = [];
    while (c = c.parentElement) { L = c.innerText.split('\\n').map(x => x.trim()).filter(Boolean); if (/\\d{1,2}:\\d{2}$/.test(L[0] || '')) break; if (c.querySelectorAll('[data-testid^="odd-button-"]').length > 1) { c = null; break; } }
    if (!c || c.querySelectorAll('[data-testid^="odd-button-"]').length !== 1) { out.push(null); continue; }
    const num = L.slice(3).filter(x => /^\\d+,\\d+$/.test(x));
    out.push({id: b.dataset.testid.slice(11), title: L[1] || '', text: L[2] || '', odds: num.length ? num[num.length - 1] : '', old: num.length > 1 ? num[0] : ''}); }
  return out; }"""


def cards_to_boosts(cards: list, starts: dict) -> list[dict]:
    out = []
    for c in cards:
        odds = _odds(c["odds"]) if c else None
        if not odds or not c["title"] or not c["text"]:
            continue
        old = _odds(c["old"])
        out.append({"book": "winamax", "title": re.sub(r"^Cote Boostée\s*:\s*", "", c["title"]), "text": re.sub(r"\s+", " ", c["text"]),
                    "odds": odds, "old": old if old and old < odds else None, "max": None, "start": starts.get(str(c["id"]))})
    return out


class Starts:
    """Heure de début de chaque boost, lue dans les données que la page reçoit (elle n'affiche parfois qu'un compte à rebours)."""

    def __init__(self):
        self.match, self.bet, self.out = {}, {}, {}

    def feed(self, raw) -> None:
        raw = raw if isinstance(raw, str) else ""
        for m in re.finditer(r'42\["m",', raw):
            try:
                d, _ = json.JSONDecoder().raw_decode(raw[m.end():])
            except ValueError:
                continue
            for k, v in (d.get("matches") or {}).items():
                if isinstance(v, dict) and v.get("matchStart"):
                    self.match[str(k)] = datetime.fromtimestamp(v["matchStart"], timezone.utc).replace(tzinfo=None).isoformat()
                if isinstance(v, dict) and v.get("mainBetId"):
                    self.bet[str(v["mainBetId"])] = str(k)
            for k, v in (d.get("bets") or {}).items():
                for o in (v.get("outcomes") or []) if isinstance(v, dict) else []:
                    self.out[str(o)] = str(k)

    def get(self, outcome: str) -> str | None:
        return self.match.get(self.bet.get(self.out.get(str(outcome))))


class Winamax:
    """Page publique gardée ouverte. `read()` : boosts affichés à l'instant, None si la page n'est pas lisible."""

    def __init__(self):
        self.pw = self.browser = self.page = None
        self.starts, self.opened, self.heard = Starts(), 0.0, 0.0

    def _got(self, raw) -> None:
        self.heard = time.time()
        self.starts.feed(raw)

    def _response(self, r) -> None:
        if "socket.io" in r.url:
            try:
                self._got(r.text())
            except Exception:
                pass

    def open(self) -> None:
        from playwright.sync_api import sync_playwright
        if self.pw is None:
            self.pw = sync_playwright().start()
            self.browser = self.pw.chromium.launch()
            p = self.browser.new_page()
            agent = p.evaluate("navigator.userAgent") + " " + UA["User-Agent"]
            p.close()
            self.page = self.browser.new_context(user_agent=agent, locale="fr-FR", timezone_id="Europe/Paris",
                                                 viewport={"width": 1280, "height": 1600}).new_page()
            self.page.on("response", self._response)
            self.page.on("websocket", lambda ws: ws.on("framereceived", self._got))
        self.starts, self.opened, self.heard = Starts(), time.time(), time.time()
        r = self.page.goto(WINAMAX, wait_until="domcontentloaded", timeout=45000)
        if r is not None and r.status in (401, 403, 429):
            raise Refused(f"refus {r.status}")
        try:
            self.page.wait_for_selector('[data-testid^="odd-button-"]', timeout=25000)
            self.page.wait_for_timeout(1500)
        except Exception:
            if re.search(r"captcha|êtes pas un robot", self.page.inner_text("body"), re.I):
                raise Refused("captcha")

    def read(self) -> list[dict] | None:
        now = time.time()
        if self.page is None or now - self.heard > QUIET_S or now - self.opened > RELOAD_S:
            self.open()
        cards = self.page.evaluate(CARDS)
        new = [c for c in cards if c and self.starts.get(c["id"]) is None]
        if new and now - self.opened > 60:       # boost apparu depuis l'ouverture sans heure connue : la page complète la donne
            self.open()
            cards = self.page.evaluate(CARDS)
        got = cards_to_boosts(cards, {str(c["id"]): self.starts.get(c["id"]) for c in cards if c})
        if len(got) < 0.8 * len(cards):          # présentation changée : mieux vaut ne rien lire qu'une liste incomplète
            return None
        return got or None

    def frames(self, url: str, wait_s: float = 6.0, enough=None) -> list[dict]:
        """Ouvre `url` dans un second onglet du même navigateur (comme un visiteur) et renvoie les messages de données reçus
        par la page (`42["m", {...}]`, plus l'état initial rendu dans la page s'il existe). L'onglet est refermé."""
        from .sources import winamax_full
        if self.page is None:
            self.open()
        got: list[dict] = []
        feed = lambda raw: got.extend(winamax_full.payloads(raw if isinstance(raw, str) else ""))

        def resp(r):
            if "socket.io" in r.url:
                try:
                    feed(r.text())
                except Exception:
                    pass
        p = self.page.context.new_page()
        try:
            p.on("websocket", lambda ws: ws.on("framereceived", feed))
            p.on("response", resp)
            r = p.goto(url, wait_until="domcontentloaded", timeout=45000)
            if r is not None and r.status in (401, 403, 429):
                raise Refused(f"refus {r.status}")
            end = time.time() + wait_s
            while time.time() < end:
                p.wait_for_timeout(500)
                if enough is not None and got and enough(got):
                    p.wait_for_timeout(800)          # derniers messages du même envoi
                    break
            html = p.content()
            if not got and re.search(r"captcha|êtes pas un robot", html[:50000], re.I):
                raise Refused("captcha")
            got.extend(winamax_full.preloaded(html))
        finally:
            try:
                p.close()
            except Exception:
                pass
        return got

    def wait(self, s: float) -> None:
        if self.page is not None:
            self.page.wait_for_timeout(s * 1000)
        else:
            time.sleep(s)

    def close(self) -> None:
        for x, f in ((self.browser, "close"), (self.pw, "stop")):
            try:
                if x is not None:
                    getattr(x, f)()
            except Exception:
                pass
        self.pw = self.browser = self.page = None


class Veille:
    """Dernière lecture de chaque bookmaker, et ce qui a changé depuis le dernier jugement."""

    def __init__(self, winamax=None, unibet=None):
        self.win = winamax or Winamax()
        self.unibet = unibet or boost_pages.unibet
        self.rows, self.at, self.next, self.why, self.judged, self.fails = {}, {}, {}, {}, {}, {}

    @staticmethod
    def _sig(rows: list) -> frozenset:
        return frozenset((b["title"], b["text"], b["odds"]) for b in rows)

    def _try(self, book: str, fn, every: float) -> None:
        now = time.time()
        if os.environ.get({"winamax": "BOOST_WINAMAX", "unibet-fr": "BOOST_UNIBET"}[book], "1") == "0" or now < self.next.get(book, 0):
            return
        self.next[book] = now + every
        try:
            rows = fn()
            if rows:
                self.rows[book], self.at[book] = rows, time.time()
                self.why.pop(book, None)
            else:
                self.why[book] = "page sans liste lisible"
            self.fails[book] = 0
        except Refused as e:
            self.next[book], self.why[book] = now + PAUSE_S, f"{e} : pause de 6 h"
            log.warning("Veille %s : %s", book, self.why[book])
            if book == "winamax":
                self.win.close()
        except Exception as e:                   # page en panne : on réessaie, de moins en moins souvent
            self.fails[book] = self.fails.get(book, 0) + 1
            self.next[book], self.why[book] = now + min(1800, 30 * 2 ** self.fails[book]), f"erreur {type(e).__name__}"
            log.warning("Veille %s : %s", book, type(e).__name__)
            if book == "winamax":
                self.win.close()

    def look(self) -> None:
        self._try("winamax", self.win.read, STEP_S)
        self._try("unibet-fr", self.unibet, 120 if 8 <= datetime.now(PARIS).hour else 600)

    def fresh(self) -> dict[str, list[dict]]:
        """Bookmakers suivis en direct : {bookmaker: boosts affichés}. Vide si la dernière lecture est trop ancienne."""
        lim = {"winamax": FRESH_S, "unibet-fr": 900}
        return {b: r for b, r in self.rows.items() if time.time() - self.at[b] < lim[b]}

    def changed(self) -> bool:
        return any(self.judged.get(b) != self._sig(r) for b, r in self.fresh().items())

    def mark(self, live: dict) -> None:
        self.judged.update({b: self._sig(r) for b, r in live.items()})

    def status(self) -> dict:
        return {b: self.why.get(b) or f"{len(r)} boosts suivis en direct" for b, r in {**{k: [] for k in self.why}, **self.fresh()}.items()}

    def close(self) -> None:
        self.win.close()
