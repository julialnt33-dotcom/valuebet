"""Alertes automatiques (section 15 E) : nouvelle opportunité, mouvement de cote, sélection qui perd son intérêt.

Les alertes sont toujours enregistrées en base et visibles dans l'interface. Elles sont en plus envoyées
si un canal est configuré dans .env : Telegram (TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID), ntfy (NTFY_URL)
ou un webhook générique (ALERT_WEBHOOK_URL). Aucun canal configuré = aucun envoi, rien n'est simulé.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

import requests

from . import db
from .config import settings

log = logging.getLogger(__name__)
WATCHED_MOVES = {"hausse anormale", "baisse rapide", "variation sans justification", "divergence entre marchés"}


def _key(r: dict) -> tuple:
    return (r["event_id"], r["market"], r["selection"], r["line"] if r["line"] is not None else -99)


def _index(rows: list[dict]) -> dict:
    """Une ligne par pari : la ligne recommandée s'il y en a une, sinon celle de meilleure cote."""
    out = {}
    for r in rows:
        k = _key(r)
        cur = out.get(k)
        if cur is None or (r["recommended"], r["odds"]) > (cur["recommended"], cur["odds"]):
            out[k] = r
    return out


def _fr(x: float, d: int = 2) -> str:
    return f"{x:.{d}f}".replace(".", ",")


def bet_message(r: dict, match: str, when: str) -> tuple[str, str]:
    """Titre et texte de la notification « pari à jouer » : où, quoi, combien."""
    from .config import book_name
    det = json.loads(r.get("details") or "{}")
    book = book_name(r.get("bookmaker") or settings.target_book)
    pct = (r.get("stake_pct") or 0) * 100
    min_odds = (1 + settings.min_value) / r["prob"] if r.get("prob") else None
    others = det.get("other_books") or {}
    other_txt = " · ".join(f"{book_name(b)} {_fr(o)}" for b, o in sorted(others.items(), key=lambda kv: -kv[1]))
    title = f"A jouer sur {book} : {_fr(pct, 1)} % de ta bankroll"
    lines = [f"{match} ({when})",
             f"Pari : {r['label']}",
             f"Cote {book} : {_fr(r['odds'])}" + (f" (ne pas jouer en dessous de {_fr(min_odds)})" if min_odds else ""),
             f"Mise : {_fr(pct, 1)} % de ta bankroll, soit {_fr(r['stake'])} €"
             + (f" pour {_fr(r['stake'] / r['stake_pct'], 0)} €" if r.get("stake_pct") else ""),
             f"Chance de gagner {_fr(r['prob'] * 100, 0)} % · avantage {r['value'] * 100:+.1f} % · confiance {r['confidence']}".replace(".", ",")]
    if other_txt:
        lines.append(f"Ailleurs : {other_txt}")
    return title, "\n".join(lines)


def generate(con, run_id: int, prev_run_id: int | None, new_moves: list[dict], now: datetime) -> list[dict]:
    cur = _index(db.rows(con, "SELECT * FROM predictions WHERE run_id=?", (run_id,)))
    prev = _index(db.rows(con, "SELECT * FROM predictions WHERE run_id=?", (prev_run_id,))) if prev_run_id else {}
    from .config import LEAGUES
    evs = {e["id"]: e for e in db.rows(con, "SELECT id, home, away, league, commence_time FROM events")}
    names = {k: f"{e['home']} – {e['away']}" for k, e in evs.items()}

    def when(eid):
        e = evs.get(eid)
        if not e:
            return ""
        from datetime import timezone as tz
        ko = datetime.fromisoformat(e["commence_time"]).replace(tzinfo=tz.utc).astimezone()
        jours = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
        return f"{LEAGUES.get(e['league'], {}).get('name', e['league'])}, {jours[ko.weekday()]} {ko:%d/%m %H:%M}"
    out = []

    def add(kind, r, message, dedupe, title=None):
        out.append({"kind": kind, "event_id": r["event_id"], "label": r.get("label"), "message": message,
                    "dedupe": dedupe, "title": title})

    for k, r in cur.items():
        if r["recommended"] and not (prev.get(k) or {}).get("recommended"):
            fetched = datetime.fromisoformat(r["odds_fetched_at"]) if r.get("odds_fetched_at") else None
            fresh = fetched is not None and (now - fetched).total_seconds() <= settings.notify_max_age_min * 60
            title, msg = bet_message(r, names.get(r["event_id"], ""), when(r["event_id"]))
            # Cote trop ancienne pour être encore là : visible sur le site, mais pas envoyée sur le téléphone
            add("nouvelle opportunité" if fresh else "opportunité (cote à revérifier)", r, msg,
                f"new:{k}:{r.get('bookmaker')}:{r['odds']}", title)
    for k, r in prev.items():
        if not r["recommended"]:
            continue
        now_r = cur.get(k)
        if now_r is None or not now_r["recommended"]:
            started = db.rows(con, "SELECT 1 FROM events WHERE id=? AND commence_time<=?", (r["event_id"], now.isoformat()))
            if started:
                continue
            reason = json.loads(now_r["details"]).get("decision", "") if now_r else "cote retirée par le bookmaker"
            add("sélection abandonnée", r, f"{names.get(r['event_id'], '')} · {r['label']} n'est plus à jouer : {reason}",
                f"lost:{k}:{run_id}", "Ne plus jouer ce pari")
    watched = {k for k, r in cur.items() if r["recommended"] or r["rank_value"] or r["rank_errors"]} | \
              {k for k, r in prev.items() if r["recommended"]}
    for m in new_moves:
        k = _key(m)
        if m["kind"] in WATCHED_MOVES and (k in watched or m["kind"] == "divergence entre marchés"):
            add(f"mouvement : {m['kind']}", m, f"{names.get(m['event_id'], '')} · {m['detail']}",
                f"move:{k}:{m['kind']}:{m['price_to']}")

    for a in out:
        con.execute("""INSERT OR IGNORE INTO alerts(created_at, kind, event_id, label, message, dedupe, title)
                       VALUES(?,?,?,?,?,?,?)""", (now.isoformat(), a["kind"], a["event_id"], a["label"], a["message"],
                                                  a["dedupe"], a.get("title")))
    send_pending(con)
    return out


def channels() -> list[str]:
    return [n for n, ok in (("Telegram", settings.telegram_token and settings.telegram_chat_id),
                            ("ntfy", settings.ntfy_url), ("webhook", settings.webhook_url)) if ok]


def send(title: str, message: str, priority: str = "high") -> None:
    """Envoie une notification sur tous les canaux configurés."""
    text = f"{title}\n{message}"
    if settings.telegram_token and settings.telegram_chat_id:
        requests.post(f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
                      json={"chat_id": settings.telegram_chat_id, "text": text}, timeout=15).raise_for_status()
    if settings.ntfy_url:
        requests.post(settings.ntfy_url, data=message.encode("utf-8"), timeout=15,
                      params={"title": title, "priority": priority, "tags": "soccer",
                              **({"click": settings.public_url} if settings.public_url else {})}).raise_for_status()


def send_pending(con) -> int:
    if not channels():
        return 0
    sent = 0
    # Seules les alertes importantes partent sur le téléphone ; les autres restent sur le site
    con.execute(f"""UPDATE alerts SET sent=2 WHERE sent=0 AND kind NOT IN ({','.join('?' * len(settings.notify_kinds))})""",
                settings.notify_kinds)
    for a in db.rows(con, "SELECT * FROM alerts WHERE sent=0 ORDER BY id LIMIT 30"):
        ok = True
        try:
            if settings.telegram_token or settings.ntfy_url:
                send(a.get("title") or f"ValueBet : {a['kind']}", a["message"],
                     priority="high" if a["kind"] == "nouvelle opportunité" else "default")
            if settings.webhook_url:
                requests.post(settings.webhook_url, json=dict(a), timeout=15).raise_for_status()
        except requests.RequestException as e:
            log.warning("Envoi d'alerte impossible : %s", e)
            ok = False
        if ok:
            con.execute("UPDATE alerts SET sent=1 WHERE id=?", (a["id"],))
            sent += 1
    return sent
