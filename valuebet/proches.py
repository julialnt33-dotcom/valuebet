"""« Les plus proches » : les cotes les mieux payées du moment face au prix juste de Pinnacle.

Pour information seulement, dans l'onglet À jouer : ni mise conseillée, ni notification, ni suivi. La liste montre ce qui
s'approche du seuil, et souvent qu'aucune cote ne paie plus que le risque. Comparaison directe : meilleure cote entre Betclic,
Winamax et Unibet contre Pinnacle sans marge, sur le même pari, relevées à moins de 30 minutes d'écart.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import board_engine

BOOKS = {"betclic": "Betclic", "winamax": "Winamax", "unibet-fr": "Unibet"}
GAP, AGE = timedelta(minutes=30), timedelta(hours=12)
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
                         "book_name": BOOKS[q.book], "odds": q.odds, "fair_odds": round(1 / p, 2), "prob": round(p, 4), "value": round(v, 4),
                         "others": {BOOKS[b]: x.odds for b, x in O.items() if b != q.book}, "fetched_at": q.fetched_at})
    rows.sort(key=lambda r: -r["value"])
    out, seen = [], set()
    for r in rows:
        if r["event"] not in seen and (r["event"], r["label"]) not in skip and len(out) < limit:
            seen.add(r["event"])
            out.append(r)
    return {"liste": out, "comparés": len(rows), "positifs": sum(r["value"] > 0 for r in rows)}
