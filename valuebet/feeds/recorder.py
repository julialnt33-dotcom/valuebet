"""Enregistrement des cotes reçues en continu, quel que soit le fournisseur.

- Un match du fournisseur est rattaché à un match connu (compétition reconnue, mêmes équipes, ±3 h) ;
  un match inconnu est créé seulement s'il vient d'un bookmaker où l'on parie (jamais de Pinnacle seul).
- Seules les cotes qui ont changé sont écrites (dédoublonnage en mémoire).
- Une sélection qui disparaît ou dont le marché est suspendu (isActive=false) est enregistrée comme
  « suspendue » (cote vide) : le moteur ne l'utilise plus tant qu'une nouvelle cote n'arrive pas.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import settings
from ..sources.pulsescore import LEAGUE_PATTERNS, parse_markets
from ..teams import normalize, same_team

log = logging.getLogger("valuebet.feeds")
SOURCE = "ps-stream"


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def league_key(book: str, name: str) -> str | None:
    """Compétition interne correspondant au nom de compétition du bookmaker (motifs de pulsescore.py)."""
    nn = " " + normalize(name.replace("||", " ")) + " "
    for key, per_book in LEAGUE_PATTERNS.items():
        pat = per_book.get(book)
        if not pat or key not in settings.active_leagues():
            continue
        must, banned = pat
        if all(m in nn for m in must) and not any(b in nn for b in banned):
            return key
    return None


class Recorder:
    def __init__(self, books: dict[str, str], con=None):
        self.books = books                      # slug fournisseur → nom interne (ex. winamax → winamax_fr)
        self.con = con or db.connect()
        self.event_map: dict[tuple, tuple] = {}  # (slug, eventId) → (id interne | None, heure de l'essai)
        self.league_cache: dict[tuple, str | None] = {}
        self.last: dict[tuple, float | None] = {}    # (id interne, book, market, sel, line) → dernière cote écrite
        self.tracked: dict[tuple, set] = {}          # (slug, eventId) → clés actives connues
        self.pending: list[dict] = []
        self.touched: set[str] = set()
        self.stats = {"cotes écrites": 0, "suspensions": 0, "matchs suivis": 0, "ignorés (autres compétitions)": 0}

    # ------------------------------------------------------------------ rattachement
    def _league(self, slug: str, ev: dict) -> str | None:
        name = ev.get("league") or ev.get("leagueName") or ev.get("competition") or ""
        k = (slug, name)
        if k not in self.league_cache:
            self.league_cache[k] = league_key(slug, name) if name else None
        return self.league_cache[k]

    def _event_id(self, slug: str, ev: dict, league: str) -> str | None:
        pid = str(ev.get("eventId"))
        hit = self.event_map.get((slug, pid))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if hit and (hit[0] is not None or now - hit[1] < timedelta(minutes=10)):
            return hit[0]
        try:
            start = _utc(ev["startTime"])
        except (KeyError, ValueError, AttributeError):
            return None
        home, away = ev.get("home") or "", ev.get("away") or ""
        our = None
        for r in db.rows(self.con, "SELECT id, home, away FROM events WHERE league=? AND commence_time BETWEEN ? AND ?",
                         (league, (start - timedelta(hours=3)).isoformat(), (start + timedelta(hours=3)).isoformat())):
            if same_team(home, r["home"]) and same_team(away, r["away"]):
                our = r["id"]
                break
        target = self.books.get(slug) in settings.target_books
        if our is None and target and not ev.get("live") and start > now:
            our = f"ps:{pid}" if slug == "betclic" else f"ps:{slug}:{pid}"
            self.con.execute("""INSERT OR IGNORE INTO events(id, league, home, away, commence_time, source, updated_at)
                                VALUES(?,?,?,?,?,?,?)""", (our, league, home, away, start.isoformat(), SOURCE, db.now_iso()))
        self.event_map[(slug, pid)] = (our, now)
        if our:
            self.stats["matchs suivis"] = sum(1 for v in self.event_map.values() if v[0])
        return our

    # ------------------------------------------------------------------ écriture
    def _write(self, our: str, book: str, key: tuple, price: float | None, now_iso: str) -> None:
        k = (our, book) + key
        if k in self.last and (self.last[k] == price):
            return                                   # inchangé : pas de doublon
        self.last[k] = price
        self.pending.append({"event_id": our, "bookmaker": book, "market": key[0], "selection": key[1], "line": key[2],
                             "price": price, "fetched_at": now_iso, "source": SOURCE})
        self.touched.add(our)
        self.stats["suspensions" if price is None else "cotes écrites"] += 1

    def apply_event(self, slug: str, ev: dict) -> None:
        """Nouvel état complet d'un match chez un bookmaker."""
        book = self.books.get(slug)
        if not book:
            return
        league = self._league(slug, ev)
        if league is None:
            self.stats["ignorés (autres compétitions)"] += 1
            return
        our = self._event_id(slug, ev, league)
        if our is None:
            return
        now_iso = db.now_iso()
        active = parse_markets(ev)                   # ignore marchés et sélections inactifs (suspendus)
        keys = set()
        for sk, price in active.items():
            key = (sk.market, sk.selection, sk.line)
            keys.add(key)
            self._write(our, book, key, price, now_iso)
        tk = (slug, str(ev.get("eventId")))
        for key in self.tracked.get(tk, set()) - keys:   # disparue ou suspendue
            self._write(our, book, key, None, now_iso)
        self.tracked[tk] = keys

    def remove_event(self, slug: str, event_id) -> None:
        tk = (slug, str(event_id))
        hit = self.event_map.get(tk)
        if not hit or not hit[0]:
            self.tracked.pop(tk, None)
            return
        now_iso = db.now_iso()
        for key in self.tracked.pop(tk, set()):
            self._write(hit[0], self.books[slug], key, None, now_iso)

    def flush(self) -> set[str]:
        """Écrit les changements en attente ; renvoie les matchs touchés."""
        if self.pending:
            self.con.executemany("""INSERT INTO odds_snapshots(event_id, bookmaker, market, selection, line, price, fetched_at, source)
                                    VALUES(:event_id,:bookmaker,:market,:selection,:line,:price,:fetched_at,:source)""",
                                 self.pending)
            self.pending = []
        self.con.commit()
        touched, self.touched = self.touched, set()
        return touched
