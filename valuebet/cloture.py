"""Prix du marché au coup d'envoi (« clôture ») de chaque pari proposé : le meilleur juge de la qualité d'un pari.

Un résultat dit surtout la chance : il faut des centaines de paris pour y voir clair. Le prix au coup d'envoi, lui, contient tout ce
que le marché a appris entre-temps (compositions, blessures, gros parieurs). Un pari pris plus cher que ce prix était bon, qu'il soit
passé ou non. `gagné au prix` (CLV) = cote prise × chance du marché au coup d'envoi − 1.

`Closing` : dernier prix de référence d'un match (bourse Smarkets et Pinnacle). `run` : le garde pour les paris de À jouer, À tenter,
Stats et Combinés (`c_cloture`), montré dans Progrès.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta

from . import bourse, db, implied
from .board_engine import SHARP, no_vig
from .boards import PLAYER_MARKETS, Quote

SCHEMA = """CREATE TABLE IF NOT EXISTS c_cloture (event TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT, p REAL, at TEXT,
  PRIMARY KEY (event, market, period, line, outcome));"""
MAX_AGE_H = 6                        # au-delà, le dernier relevé n'est plus un prix de clôture


def prepare(con) -> None:
    con.executescript(SCHEMA)


def sel(r: dict) -> tuple[str, str, str, str]:
    return r["market"], r.get("period") or "FULL_TIME", r.get("line") or "", r.get("outcome") or ""


class Closing:
    """Cotes d'un match relevées avant son coup d'envoi, et juste prix du marché à ce moment-là."""

    def __init__(self, con, event: str, start: str):
        qs = [Quote(q["event"], q["book"], q["market"], q["period"], q["line"], q["outcome"], q["label"], q["odds"], q["fetched_at"])
              for q in db.rows(con, "SELECT * FROM c_quotes WHERE event=?", (event,)) if q["fetched_at"] <= start]
        self.event, self.quotes = event, bourse.blend(qs, bourse.load(con, event=event, before=start))
        self.nv, self.by_sel = no_vig(self.quotes), defaultdict(dict)
        for q in self.quotes:
            self.by_sel[q.sel][q.book] = q
        self.at = max((q.fetched_at for q in self.quotes if q.book == SHARP), default="")
        self.sharp = {s[1:]: v[SHARP] for s, v in self.nv.items() if SHARP in v}
        self.imp = implied.fit(self.sharp) if self.sharp else None

    def market(self, k: tuple, after: str = "") -> float | None:
        """Juste prix du pari `k` (marché, période, ligne, issue) au coup d'envoi, s'il a été relevé après `after`."""
        q = self.by_sel.get((self.event, *k), {}).get(SHARP)
        if q is not None and q.fetched_at > after and k in self.sharp:
            return self.sharp[k]
        return implied.derived(self.imp, self.sharp, *k) if self.at > after and self.sharp else None


def _asked(con, since: str, now: str) -> dict[str, dict]:
    """{match commencé: {"start": date, "sels": {paris proposés}}}, joueurs exclus."""
    have = {r["name"] for r in db.rows(con, "SELECT name FROM sqlite_master WHERE type='table'")}
    out: dict[str, dict] = {}

    def add(event, start, r):
        if r.get("market") and r["market"] not in PLAYER_MARKETS and since <= start <= now:
            out.setdefault(event, {"start": start, "sels": set()})["sels"].add(sel(r))
    if "c_top" in have:
        for r in db.rows(con, "SELECT * FROM c_top WHERE of='team' AND start >= ? AND start <= ?", (since, now)):
            add(r["event"], r["start"], r)
    for r in db.rows(con, "SELECT * FROM c_picks WHERE start >= ? AND start <= ?", (since, now)) if "c_picks" in have else []:
        add(r["event"], r["start"], r)
    for r in db.rows(con, "SELECT legs FROM c_combos WHERE last_start >= ?", (since,)) if "c_combos" in have else []:
        for l in json.loads(r["legs"] or "[]"):
            add(l["event"], l["start"], l)
    return out


def run(con, now: datetime, hours: float = 30) -> int:
    """Garde le prix de clôture des paris proposés dont le match vient de commencer (une seule fois par pari)."""
    prepare(con)
    n = 0
    for event, a in _asked(con, (now - timedelta(hours=hours)).isoformat(), now.isoformat()).items():
        done = {(r["market"], r["period"], r["line"], r["outcome"]) for r in db.rows(con, "SELECT * FROM c_cloture WHERE event=?", (event,))}
        todo = a["sels"] - done
        if not todo:
            continue
        c = Closing(con, event, a["start"])
        old = not c.at or (datetime.fromisoformat(a["start"]) - datetime.fromisoformat(c.at)) > timedelta(hours=MAX_AGE_H)
        if old and datetime.fromisoformat(a["start"]) > now - timedelta(minutes=45):
            continue                                    # le dernier relevé d'avant-match peut encore arriver
        for k in todo:
            con.execute("INSERT OR IGNORE INTO c_cloture VALUES(?,?,?,?,?,?,?)", (event, *k, None if old else c.market(k), c.at or None))
            n += 1
    con.execute("DELETE FROM c_cloture WHERE at < ?", ((now - timedelta(days=60)).isoformat(),))
    con.commit()
    return n


def table(con) -> dict[tuple, float]:
    """{(match, marché, période, ligne, issue): chance du marché au coup d'envoi}."""
    prepare(con)
    return {(r["event"], r["market"], r["period"], r["line"], r["outcome"]): r["p"] for r in db.rows(con, "SELECT * FROM c_cloture WHERE p IS NOT NULL")}


def clv(table_: dict, r: dict) -> float | None:
    """Gagné (ou perdu) au prix : cote prise × chance du marché au coup d'envoi − 1."""
    if not r.get("market") or not r.get("odds"):
        return None
    p = table_.get((r["event"], *sel(r)))
    return round(r["odds"] * p - 1, 4) if p else None
