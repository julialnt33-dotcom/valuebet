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
    if db.rows(con, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='c_top'"):       # la liste du jour de l'onglet Stats
        n = db.rows(con, "SELECT COUNT(*) n FROM c_top WHERE day=? AND COALESCE(added, '') <> 'proche'", (here.date().isoformat(),))[0]["n"]
        if n:
            lines.append(f"Stats : ta liste du jour est prête, {_s(n, 'pari')} au meilleur prix.")
    a, b = _utc(day - timedelta(days=1)), _utc(day)
    # sans les cotes boostées (demande de l'utilisateur, 14 décembre : elles ne servent qu'à leur onglet)
    done = db.rows(con, "SELECT result FROM c_picks WHERE start >= ? AND start < ? AND result IN ('gagné','perdu') AND COALESCE(boost, 0) = 0", (a, b))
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
