"""Planificateur autonome, intégré au serveur web (AUTO_SCHEDULER=1) ou lancé seul :
  python -m valuebet.scheduler

Fonctionnement continu (pas de rapport du jour à attendre) :
- toutes les TICK_SECONDS secondes (30), la surveillance (watcher.py) choisit les compétitions à vérifier :
  priorité à l'heure qui précède chaque match, là où les erreurs de cotes apparaissent ;
- les crédits sont distribués au fil de la journée, avec une réserve pour les avant-matchs ;
  le rythme accélère tout seul si le forfait est plus gros ;
- après chaque relevé : recalcul, comparaison Betclic / Winamax / Unibet, notification immédiate ;
- une fois par jour (DAILY_HOUR) : entretien (résultats, apprentissage, réentraînement, petites compétitions) ;
- après-match toutes les POST_EVERY_MIN minutes (résultats gratuits en priorité).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from . import db, pipeline
from .config import settings

log = logging.getLogger("valuebet.scheduler")
FIRST_HOUR = int(os.environ.get("FIRST_HOUR", 0))    # 24 h/24 par défaut
LAST_HOUR = int(os.environ.get("LAST_HOUR", 24))
TICK = int(os.environ.get("TICK_SECONDS", 30))
POST_EVERY = int(os.environ.get("POST_EVERY_MIN", 180))
_state = {"running": False, "last_tick": None, "last_error": None, "thread": None}


def _kickoff_soon(con) -> bool:
    now = pipeline.utcnow()
    return bool(db.rows(con, "SELECT 1 FROM events WHERE commence_time BETWEEN ? AND ? LIMIT 1",
                        (now.isoformat(), (now + timedelta(hours=3)).isoformat())))


def _leagues_today(con) -> list[str]:
    """Compétitions principales + petites compétitions explorées aujourd'hui où Betclic cote des matchs."""
    today = str(pipeline.utcnow().date())
    extra = [k for k in pipeline.register_extra_leagues(con)
             if (db.kv_get(con, f"coverage:{k}") or {}).get("date") == today
             and (db.kv_get(con, f"coverage:{k}") or {}).get("betclic", 0) > 0]
    return list(settings.active_leagues()) + extra


def tick(api) -> str:
    from .api import apply_user_settings
    now_local = datetime.now()
    with db.session() as con:
        apply_user_settings(con)
        today_utc = str(pipeline.utcnow().date())
        if db.kv_get(con, "last_daily") != today_utc and now_local.hour >= settings.daily_hour:
            rep = pipeline.run_daily(con, api)
            return f"cycle quotidien : {rep.get('matches')} matchs, {rep.get('selections')} sélections"
        awake = FIRST_HOUR <= now_local.hour < LAST_HOUR or _kickoff_soon(con)
        if awake:
            from .watcher import watch_once
            done = watch_once(con, api)
            if done:
                return "surveillance : " + db.kv_get(con, "last_refresh_msg", "")
        last_post = db.kv_get(con, "last_post")
        if last_post is None or datetime.fromisoformat(last_post) <= pipeline.utcnow() - timedelta(minutes=POST_EVERY):
            pipeline.cycle_post(con, api)
            db.kv_set(con, "last_post", db.now_iso())
            return "résultats vérifiés"
    return "rien à faire"


def loop() -> None:
    from .sources.odds_api import OddsAPI
    _state["running"] = True
    api = None
    while True:
        try:
            api = api or OddsAPI()
            msg = tick(api)
            _state["last_tick"] = datetime.now(timezone.utc).isoformat()
            if msg != "rien à faire":
                log.info(msg)
            _state["last_error"] = None
        except Exception as e:  # le planificateur ne s'arrête jamais sur une erreur ponctuelle
            log.exception("Erreur pendant un cycle")
            _state["last_error"] = f"{datetime.now():%d/%m %H:%M} : {e}"
        time.sleep(TICK)


def start_background() -> None:
    if _state["thread"] is None:
        t = threading.Thread(target=loop, name="valuebet-scheduler", daemon=True)
        t.start()
        _state["thread"] = t


def status() -> dict:
    return {"running": _state["running"], "last_tick": _state["last_tick"], "last_error": _state["last_error"],
            "daily_hour": settings.daily_hour, "tick_seconds": TICK,
            "first_hour": FIRST_HOUR, "last_hour": LAST_HOUR}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    loop()


if __name__ == "__main__":
    main()
