"""Détection des mouvements de cotes Betclic (section 15 B du cahier des charges).

Types signalés :
- « hausse anormale » : la cote Betclic monte d'au moins MOVE_PCT alors que la référence (Pinnacle) ne bouge pas ;
- « baisse rapide » : la cote Betclic baisse d'au moins MOVE_PCT en moins de 6 h ;
- « variation sans justification » : la probabilité implicite Betclic bouge d'au moins MOVE_UNJUSTIFIED_PTS
  alors que la référence bouge de moins d'un point, ou dans l'autre sens ;
- « divergence entre marchés » : Betclic donne deux probabilités différentes au même événement selon le marché
  (ex. victoire à domicile en 1N2 contre handicap −0,5, ou Draw No Bet contre 1N2).
Chaque mouvement est historisé (table odds_moves) et peut déclencher une alerte.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import db
from .config import settings
from .markets import SelKey
from .models.margin import fair_probs


def _fair(book: dict, keys: list[SelKey]) -> list[float] | None:
    if any(k not in book for k in keys):
        return None
    try:
        return fair_probs([book[k][0] for k in keys], "power")
    except ValueError:
        return None


def _p(book: dict, key: SelKey) -> float | None:
    from .markets import complement_group
    group = complement_group(key)
    probs = _fair(book, group) if len(group) > 1 else None
    return probs[group.index(key)] if probs else None


def detect_event(con, event: dict, now: datetime) -> list[dict]:
    from .pipeline import load_books
    snaps = db.rows(con, """SELECT market, selection, line, price, fetched_at FROM odds_snapshots
                            WHERE event_id=? AND bookmaker=? AND fetched_at<=? AND price > 1 ORDER BY fetched_at""",
                    (event["id"], settings.target_book, now.isoformat()))
    series: dict[SelKey, list] = {}
    for s in snaps:
        k = SelKey(s["market"], s["selection"], s["line"])
        lst = series.setdefault(k, [])
        if not lst or lst[-1][0] != s["price"]:
            lst.append((s["price"], datetime.fromisoformat(s["fetched_at"])))
    moves = []
    label = lambda k: k.label(event["home"], event["away"])
    for key, pts in series.items():
        if len(pts) < 2:
            continue
        (p0, t0), (p1, t1) = pts[-2], pts[-1]
        change = p1 / p0 - 1
        b0, _ = load_books(con, event["id"], before=t0)
        b1, _ = load_books(con, event["id"], before=t1)
        s0 = _p(b0.get(settings.sharp_book, {}), key)
        s1 = _p(b1.get(settings.sharp_book, {}), key)
        d_ref = (s1 - s0) if (s0 is not None and s1 is not None) else None
        d_book = 1 / p1 - 1 / p0
        fr = lambda x, f="+.1f": format(x, f).replace(".", ",")
        ref_txt = f"référence Pinnacle {fr(d_ref * 100)} pts" if d_ref is not None else "référence indisponible"
        base = {"event_id": event["id"], "market": key.market, "selection": key.selection, "line": key.line,
                "price_from": p0, "price_to": p1, "label": label(key)}
        if change >= settings.move_pct and (d_ref is None or abs(d_ref) < 0.01):
            moves.append({**base, "kind": "hausse anormale",
                          "detail": f"{label(key)} : {fr(p0, '.2f')} → {fr(p1, '.2f')} ({change * 100:+.0f} %), {ref_txt}"})
        if change <= -settings.move_pct and (t1 - t0) <= timedelta(hours=6):
            moves.append({**base, "kind": "baisse rapide",
                          "detail": f"{label(key)} : {fr(p0, '.2f')} → {fr(p1, '.2f')} ({change * 100:+.0f} %) en "
                                    f"{fr((t1 - t0).total_seconds() / 3600, '.1f')} h, {ref_txt}"})
        if d_ref is not None and abs(d_book) >= settings.move_unjustified_pts and \
                (abs(d_ref) < 0.01 or d_ref * d_book < 0):
            moves.append({**base, "kind": "variation sans justification",
                          "detail": f"{label(key)} : probabilité Betclic {fr(d_book * 100)} pts, {ref_txt}"})

    # Divergences entre marchés d'un même match chez Betclic (cotes actuelles)
    books, _ = load_books(con, event["id"], before=now)
    bk = books.get(settings.target_book, {})
    h2h = _fair(bk, [SelKey("h2h", s) for s in ("home", "draw", "away")])
    if h2h:
        pairs = []
        for side, i in (("home", 0), ("away", 2)):
            ah = _p(bk, SelKey("spreads", side, -0.5))
            if ah is not None:
                pairs.append((f"victoire {event[side]} : 1N2 {h2h[i] * 100:.1f} % contre handicap −0,5 {ah * 100:.1f} %",
                              h2h[i], ah, SelKey("spreads", side, -0.5)))
            dnb = _p(bk, SelKey("dnb", side))
            if dnb is not None:
                implied = h2h[i] / (h2h[0] + h2h[2])
                pairs.append((f"{event[side]} hors nul : 1N2 {implied * 100:.1f} % contre Draw No Bet {dnb * 100:.1f} %",
                              implied, dnb, SelKey("dnb", side)))
        for text, a, b, key in pairs:
            if abs(a - b) >= settings.market_divergence_pts:
                price = bk[key][0]
                moves.append({"event_id": event["id"], "market": key.market, "selection": key.selection,
                              "line": key.line, "price_from": price, "price_to": price, "label": label(key),
                              "kind": "divergence entre marchés", "detail": text.replace(".", ",")})
    return moves


def detect_all(con, now: datetime, horizon_days: int = 4) -> list[dict]:
    """Analyse les matchs à venir, enregistre les nouveaux mouvements, renvoie ceux-ci."""
    events = db.rows(con, "SELECT * FROM events WHERE commence_time > ? AND commence_time < ? AND completed=0",
                     (now.isoformat(), (now + timedelta(days=horizon_days)).isoformat()))
    new = []
    for e in events:
        for m in detect_event(con, e, now):
            cur = con.execute("""INSERT OR IGNORE INTO odds_moves(event_id, market, selection, line, kind, price_from,
                                 price_to, detected_at, detail) VALUES(?,?,?,?,?,?,?,?,?)""",
                              (m["event_id"], m["market"], m["selection"], m["line"], m["kind"], m["price_from"],
                               m["price_to"], now.isoformat(), m["detail"]))
            if cur.rowcount:
                new.append(m)
    return new
