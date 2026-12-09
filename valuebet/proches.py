"""« Les plus proches » : les cotes les mieux payées du moment face au prix juste de Pinnacle.

Pour information seulement, dans l'onglet À jouer : ni mise conseillée, ni notification. La liste montre ce qui
s'approche du seuil, et souvent qu'aucune cote ne paie plus que le risque. Comparaison directe : meilleure cote entre Betclic,
Winamax et Unibet contre Pinnacle sans marge, sur le même pari, relevées à moins de 30 minutes d'écart.
Les paris affichés sont suivis jusqu'au résultat seulement pour régler « Mes paris » si l'un d'eux a été joué.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import board_engine, db, learning

BOOKS = {"betclic": "Betclic", "winamax": "Winamax", "unibet-fr": "Unibet"}
GAP, AGE = timedelta(minutes=30), timedelta(hours=12)
SCHEMA = """CREATE TABLE IF NOT EXISTS c_proches (event TEXT, label TEXT, start TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT, result REAL,
  settled_at TEXT, PRIMARY KEY (event, label));"""
MIN_ODDS, MAX_ODDS, SUSPECT = 1.15, 15.0, 0.12        # au-delà de +12 % : presque toujours un pari défini autrement


def nearest(quotes: list, events: dict, now: datetime, skip: set = frozenset(), limit: int = 5) -> dict:
    """{"liste": [...], "comparés": n, "positifs": n}. Un pari par match ; `skip` : (match, pari) déjà dans « À jouer »."""
    live = [q for q in quotes if q.event in events and events[q.event]["start"] > now]
    key = lambda q: (q.event, q.market, q.period, q.line, q.outcome)
    sharp = [q for q in live if q.book == board_engine.SHARP]
    fair, at, by = board_engine.no_vig(sharp), {key(q): datetime.fromisoformat(q.fetched_at) for q in sharp}, {}
    for q in live:
        k = key(q)
        if q.book in BOOKS and k in fair and MIN_ODDS <= q.odds <= MAX_ODDS:
            t = datetime.fromisoformat(q.fetched_at)
            if abs(t - at[k]) <= GAP and now - t <= AGE:
                by.setdefault(k, {})[q.book] = q
    rows = []
    for k, O in by.items():
        q, e, p = max(O.values(), key=lambda x: x.odds), events[k[0]], fair[k][board_engine.SHARP]
        v = q.odds * p - 1
        if v <= SUSPECT:
            rows.append({"event": k[0], "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(), "label": q.label,
                         "market": k[1], "period": k[2], "line": k[3], "outcome": k[4], "book_name": BOOKS[q.book], "odds": q.odds, "fair_odds": round(1 / p, 2), "prob": round(p, 4), "value": round(v, 4),
                         "others": {BOOKS[b]: x.odds for b, x in O.items() if b != q.book}, "fetched_at": q.fetched_at})
    rows.sort(key=lambda r: -r["value"])
    out, seen = [], set()
    for r in rows:
        if r["event"] not in seen and (r["event"], r["label"]) not in skip and len(out) < limit:
            seen.add(r["event"])
            out.append(r)
    return {"liste": out, "comparés": len(rows), "positifs": sum(r["value"] > 0 for r in rows)}


def record(con, rows: list[dict]) -> None:
    con.executescript(SCHEMA)
    con.executemany("INSERT OR IGNORE INTO c_proches(event, label, start, market, period, line, outcome) VALUES(?,?,?,?,?,?,?)",
                    [(r["event"], r["label"], r["start"], r["market"], r["period"], r["line"], r["outcome"]) for r in rows])
    con.commit()


def settle(con, scores: dict, now: datetime) -> int:
    con.executescript(SCHEMA)
    n = 0
    for r in db.rows(con, "SELECT * FROM c_proches WHERE result IS NULL AND start < ?", ((now - timedelta(hours=2)).isoformat(),)):
        sc = scores.get(r["event"])
        res = learning.outcome_result(r["market"], r["period"] or "FULL_TIME", r["line"] or "", r["outcome"] or "", sc) if sc else None
        if res is not None:
            con.execute("UPDATE c_proches SET result=?, settled_at=? WHERE event=? AND label=?", (res, now.isoformat(), r["event"], r["label"]))
            n += 1
    con.execute("DELETE FROM c_proches WHERE start < ?", ((now - timedelta(days=30)).isoformat(),))
    con.commit()
    return n
