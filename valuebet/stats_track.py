"""Suivi des paris de l'onglet « Stats » jusqu'au résultat, pour juger la méthode sur des faits.

Chaque pari affiché est enregistré une fois, à la première cote vue (`c_statpicks`), puis réglé après le match
avec le score final et de mi-temps (football-data.co.uk). Le bilan est fait à mise égale (1 unité par pari),
séparément pour :
  - les paris normaux (avantage selon les stats ≤ 35 %) et les écarts énormes (> 35 %) ;
  - les paris où Pinnacle voit aussi de la valeur et ceux où il n'en voit pas.
C'est ce bilan qui dira si les écarts > 35 % méritent d'être joués et si l'accord de Pinnacle compte.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import db
from .learning import GIVE_UP_DAYS, needs_halves, outcome_result

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_statpicks (id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, label TEXT, book TEXT,
  match TEXT, league TEXT, start TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT, odds REAL, prob REAL,
  value REAL, pinnacle REAL, wild INTEGER, first_at TEXT, result REAL, settled_at TEXT, UNIQUE(event, label, book));
"""


TOP_SCHEMA = """
CREATE TABLE IF NOT EXISTS c_top (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, event TEXT, label TEXT, of TEXT, match TEXT,
  league TEXT, start TEXT, book TEXT, odds REAL, prob REAL, value REAL, value_low REAL, solid INTEGER, market TEXT, period TEXT,
  line TEXT, outcome TEXT, type TEXT, seen_at TEXT, UNIQUE(day, event, label));
"""


def paris_day(start: str) -> str:
    return datetime.fromisoformat(start).replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Paris")).date().isoformat()


def snapshot(con, top: list[dict], now: datetime) -> int:
    """Le « Top du jour » de l'onglet Stats, gardé tel qu'il a été affiché pour Progrès.
    Le Top ne montre que les matchs à venir : tant qu'un match n'a pas commencé, ses paris suivent le classement à chaque
    passage (ajoutés, retirés, cote mise à jour) ; au coup d'envoi, ils restent tels qu'au dernier passage."""
    con.executescript(TOP_SCHEMA)
    cut = (now + timedelta(minutes=5)).isoformat()
    for d in {paris_day(c["start"]) for c in top}:
        con.execute("DELETE FROM c_top WHERE day=? AND start > ?", (d, cut))
    for c in top:
        label = f"{c['player']}, {c['label'].lower()}" if c.get("of") == "player" else c["label"]
        con.execute("INSERT OR REPLACE INTO c_top(day, event, label, of, match, league, start, book, odds, prob, value, value_low, solid,"
                    " market, period, line, outcome, type, seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (paris_day(c["start"]), c["event"], label, c.get("of", "team"), c["match"], c.get("league"), c["start"], c["book"],
                     c["odds"], c["prob"], c.get("value"), c.get("value_low"), int(bool(c.get("solid"))), c.get("market"),
                     c.get("period"), c.get("line"), c.get("outcome"), c.get("type"), now.isoformat()))
    con.commit()
    return len(top)


def record(con, items: list, now: datetime) -> int:
    n = 0
    for c in items:
        cur = con.execute(
            "INSERT OR IGNORE INTO c_statpicks(event, label, book, match, league, start, market, period, line, outcome,"
            " odds, prob, value, pinnacle, wild, first_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (c["event"], c["label"], c["book"], c["match"], c["league"], c["start"], c["market"], c["period"],
             c["line"], c["outcome"], c["odds"], c["prob"], c["value"], c["pinnacle"], int(c["wild"]), now.isoformat()))
        n += cur.rowcount
    return n


def settle(con, scores: dict, now: datetime) -> int:
    n = 0
    for r in db.rows(con, "SELECT * FROM c_statpicks WHERE settled_at IS NULL AND start < ?",
                     ((now - timedelta(hours=3)).isoformat(),)):
        sc = scores.get(r["event"])
        if sc is None:
            if datetime.fromisoformat(r["start"]) < now - timedelta(days=GIVE_UP_DAYS):
                con.execute("UPDATE c_statpicks SET settled_at=? WHERE id=?", (now.isoformat(), r["id"]))
            continue
        res = outcome_result(r["market"], r["period"] or "FULL_TIME", r["line"] or "", r["outcome"] or "", sc)
        if res is None and needs_halves(r["market"], r["period"]) and (len(sc) < 4 or sc[2] is None) \
                and datetime.fromisoformat(r["start"]) > now - timedelta(days=GIVE_UP_DAYS):
            continue                    # score de mi-temps pas encore publié (football-data.co.uk) : on attend
        con.execute("UPDATE c_statpicks SET result=?, settled_at=? WHERE id=?", (res, now.isoformat(), r["id"]))
        n += 1
    return n


def _block(rows) -> dict:
    done = [r for r in rows if r["result"] is not None]
    profit = sum((r["odds"] - 1) if r["result"] == 1 else -1 if r["result"] == 0 else 0 for r in done)
    return {"suivis": len(rows), "réglés": len(done), "gagnés": sum(r["result"] == 1 for r in done),
            "prévus": round(sum(r["prob"] for r in done), 1),
            "bénéfice_unités": round(profit, 2), "rendement": round(profit / len(done), 3) if done else None,
            "cote_moyenne": round(sum(r["odds"] for r in rows) / len(rows), 2) if rows else None}


def summary(con) -> dict:
    rows = db.rows(con, "SELECT * FROM c_statpicks")
    agree = lambda r: r["pinnacle"] is not None and r["odds"] * r["pinnacle"] > 1
    ucl = lambda r: r["league"].startswith("soccer_uefa_")     # coupes d'Europe : modèle Elo, jugé à part
    out = {}
    for name, keep in (("normaux", lambda r: r["wild"] == 0 and not ucl(r)),
                       ("au-delà de 35 %", lambda r: r["wild"] == 1 and not ucl(r)),
                       ("Coupes d'Europe (modèle Elo)", ucl)):
        rr = [r for r in rows if keep(r)]
        out[name] = {"tous": _block(rr), "Pinnacle d'accord": _block([r for r in rr if agree(r)]),
                     "Pinnacle pas d'accord": _block([r for r in rr if r["pinnacle"] is not None and not agree(r)])}
    return out
