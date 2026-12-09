"""Résumé du matin : une seule notification par jour, entre 9 h et midi, s'il y a quelque chose à dire."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import db

PARIS = ZoneInfo("Europe/Paris")


def _utc(d: datetime) -> str:
    return d.astimezone(timezone.utc).replace(tzinfo=None).isoformat()


def _s(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n > 1 else ''}"


def compose(con, now_utc: datetime, leagues: dict) -> str | None:
    """Texte du résumé, ou None s'il n'y a ni match suivi aujourd'hui ni pari conseillé terminé hier."""
    here = now_utc.replace(tzinfo=timezone.utc).astimezone(PARIS)
    day = here.replace(hour=0, minute=0, second=0, microsecond=0)
    lines = []
    ev = db.rows(con, "SELECT league, start FROM c_events WHERE start >= ? AND start < ? ORDER BY start", (_utc(here), _utc(day + timedelta(days=1))))
    if ev:
        by = {}
        for e in ev:
            by[e["league"]] = by.get(e["league"], 0) + 1
        first = datetime.fromisoformat(ev[0]["start"]).replace(tzinfo=timezone.utc).astimezone(PARIS)
        lines.append(f"Aujourd'hui : {_s(len(ev), 'match')} ({', '.join(f'{leagues.get(k, k)} {n}' for k, n in by.items())}), à partir de {first:%H h %M}.")
    bo = db.rows(con, "SELECT verdict FROM c_boosts WHERE gone_at IS NULL AND settled_at IS NULL AND start > ? AND seen_at > ?", (now_utc.isoformat(), (now_utc - timedelta(hours=2)).isoformat()))
    if bo:
        good = sum(b["verdict"] == "jouer" for b in bo)
        lines.append(f"Cotes boostées : {_s(len(bo), 'suivie')}, {_s(good, 'bonne') if good else 'aucune bonne pour le moment'}.")
    a, b = _utc(day - timedelta(days=1)), _utc(day)
    done = [r for t, st in (("c_picks", "result IN ('gagné','perdu')"), ("c_boosts", "result IS NOT NULL AND notified=1"))
            for r in db.rows(con, f"SELECT result FROM {t} WHERE start >= ? AND start < ? AND {st}", (a, b))]
    if done:
        won = sum(r["result"] in ("gagné", 1, 1.0) for r in done)
        lines.append(f"Hier : {_s(won, 'gagné')} sur {len(done)} pari{'s' if len(done) > 1 else ''} conseillé{'s' if len(done) > 1 else ''}.")
    return "\n".join(lines) if ev or done else None


def send_once(con, now_utc: datetime, leagues: dict, notify) -> bool:
    here = now_utc.replace(tzinfo=timezone.utc).astimezone(PARIS)
    today = here.date().isoformat()
    if not 9 <= here.hour < 12 or db.kv_get(con, "resume_jour") == today:
        return False
    db.kv_set(con, "resume_jour", today)
    con.commit()
    body = compose(con, now_utc, leagues)
    return bool(body and notify("ValueBet : ta journée", body, con=con, tag="resume", kind="resume"))
