"""Suivi des paris de l'onglet « Stats » jusqu'au résultat, pour juger la méthode sur des faits.

Chaque pari affiché est enregistré une fois, à la première cote vue (`c_statpicks`), puis réglé après le match
avec le score final et de mi-temps (football-data.co.uk). Le bilan est fait à mise égale (1 unité par pari),
séparément pour :
  - les paris normaux (avantage selon les stats ≤ 35 %) et les écarts énormes (> 35 %) ;
  - les paris où Pinnacle voit aussi de la valeur et ceux où il n'en voit pas.
C'est ce bilan qui dira si les écarts > 35 % méritent d'être joués et si l'accord de Pinnacle compte.
"""
from __future__ import annotations

import json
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


def prepare(con) -> None:
    con.executescript(SCHEMA + TOP_SCHEMA)
    have = {r["name"] for r in db.rows(con, "PRAGMA table_info(c_top)")}
    for col in ("added", "extra"):              # « liste » (9 h), « ajout » (plus tard), « avant » (ancienne règle), « proche » (sous le seuil) ; détail affiché
        if col not in have:
            con.execute(f"ALTER TABLE c_top ADD COLUMN {col} TEXT")


def adopt(con, day: str) -> set[str]:
    """Jour de la mise en service de la liste figée : les paris déjà affichés ce jour-là sont gardés tels quels."""
    old = {r["event"] for r in db.rows(con, "SELECT event FROM c_top WHERE day=? AND added IS NULL", (day,))}
    con.execute("UPDATE c_top SET added='avant' WHERE day=? AND added IS NULL", (day,))
    con.commit()
    return old


def freeze(con, day: str, items: list[dict], added: str, now: datetime) -> int:
    """Ajoute des paris à la liste du jour, à la cote du moment. Un pari déjà dans la liste n'est plus jamais modifié ni retiré
    (demande de l'utilisateur, 20 décembre 2026) : Progrès montre exactement ce qui a été proposé."""
    n = 0
    for c in items:
        label = f"{c['player']}, {c['label'].lower()}" if c.get("of") == "player" else c["label"]
        n += con.execute("INSERT OR IGNORE INTO c_top(day, event, label, of, match, league, start, book, odds, prob, value, value_low, solid,"
                         " market, period, line, outcome, type, seen_at, added, extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (day, c["event"], label, c.get("of", "team"), c["match"], c.get("league"), c["start"], c["book"], c["odds"], c["prob"],
                          round(c["ret"] - 1, 4), round(c["ret"] - 1, 4), int(c["ret"] >= 1), c.get("market"), c.get("period"), c.get("line"),
                          c.get("outcome"), c.get("type"), now.isoformat(), added,
                          json.dumps({k: c.get(k) for k in DETAIL if c.get(k) is not None}, ensure_ascii=False, default=float))).rowcount
    record(con, [dict(c, value=round(c["ret"] - 1, 4), pinnacle=c.get("pinnacle"), wild=0) for c in items if c.get("of") != "player"], now)
    con.commit()
    return n


DETAIL = ("book_name", "min_odds", "ref", "pinnacle", "p_stats", "prob_low", "fair_odds", "ret", "fetched_at", "others", "player")


def frozen(con, day: str) -> list[dict]:
    """La liste du jour telle qu'elle a été figée, meilleur retour attendu d'abord, avec le résultat des matchs finis."""
    from .board_engine import TARGETS
    res = {(r["event"], r["label"]): r["result"] for r in db.rows(con, "SELECT event, label, result FROM c_statpicks WHERE result IS NOT NULL")}
    out = []
    for r in db.rows(con, "SELECT * FROM c_top WHERE day=? AND added IS NOT NULL", (day,)):
        x = {k: r[k] for k in ("event", "label", "of", "match", "league", "start", "book", "odds", "prob", "value", "solid", "market", "period",
                               "line", "outcome", "type", "seen_at", "added")}
        out.append({**x, "book_name": TARGETS.get(r["book"], r["book"]), **json.loads(r["extra"] or "{}"), "solid": bool(r["solid"]),
                    "r": res.get((r["event"], r["label"])), "value_low": r["value_low"]})
    return sorted(out, key=lambda x: (x["added"] == "proche", not x["solid"], -(x["value_low"] if x["value_low"] is not None else -9)))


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
    prepare(con)                       # liste figée (depuis le 20 décembre 2026) : bilan à part, l'ancienne règle garde le sien
    new = {(r["event"], r["label"]) for r in db.rows(con, "SELECT event, label FROM c_top WHERE added IN ('liste', 'ajout')")}
    out["liste du jour"] = {"tous": _block([r for r in rows if (r["event"], r["label"]) in new])}
    near = {(r["event"], r["label"]) for r in db.rows(con, "SELECT event, label FROM c_top WHERE added = 'proche'")} - new
    out["les plus intéressants"] = {"tous": _block([r for r in rows if (r["event"], r["label"]) in near])}
    new |= near
    rows = [r for r in rows if (r["event"], r["label"]) not in new]
    for name, keep in (("normaux", lambda r: r["wild"] == 0 and not ucl(r)),
                       ("au-delà de 35 %", lambda r: r["wild"] == 1 and not ucl(r)),
                       ("Coupes d'Europe (modèle Elo)", ucl)):
        rr = [r for r in rows if keep(r)]
        out[name] = {"tous": _block(rr), "Pinnacle d'accord": _block([r for r in rr if agree(r)]),
                     "Pinnacle pas d'accord": _block([r for r in rr if r["pinnacle"] is not None and not agree(r)])}
    return out
