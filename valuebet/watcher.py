"""Surveillance continue des cotes : repérer une cote trop haute dès qu'elle apparaît.

Principe : à chaque passage (toutes les TICK_SECONDS secondes), chaque compétition reçoit une priorité
selon l'heure de son prochain match. C'est dans l'heure qui précède le coup d'envoi que les erreurs
apparaissent (compositions, blessures : Pinnacle bouge, les bookmakers français suivent avec retard).

  match dans moins de 90 min  → vérification visée toutes les `near` minutes
  match dans moins de 6 h     → toutes les 30 min
  plus loin                   → toutes les 3 h

Les crédits sont distribués par un « seau » qui se remplit en continu au rythme du budget du jour
(crédits restants ÷ jours restants). Les vérifications lointaines n'ont pas le droit de vider le seau :
une réserve est gardée pour les fenêtres d'avant-match. Le rythme s'adapte donc tout seul au forfait :
- gratuit (≈ 15 crédits/jour) : ≈ 1 vérification par heure, concentrées avant les matchs ;
- 20K (≈ 650/jour) ou plus : vérification toutes les 2 à 5 min avant chaque match.

Après chaque relevé, tout est recalculé et une notification part immédiatement si un pari devient
intéressant. Le calendrier des matchs vient de l'endpoint gratuit /events (0 crédit).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

from . import db, pipeline
from .config import settings

log = logging.getLogger("valuebet.watcher")
MID_MIN = int(os.environ.get("WATCH_MID_MIN", 30))
FAR_MIN = int(os.environ.get("WATCH_FAR_MIN", 180))
NEAR_WINDOW = int(os.environ.get("WATCH_NEAR_WINDOW_MIN", 90))
FIRST_HOUR = int(os.environ.get("FIRST_HOUR", 0))
LAST_HOUR = int(os.environ.get("LAST_HOUR", 24))
SCHEDULE_EVERY_MIN = 180          # rafraîchissement du calendrier (gratuit)
PS_MONTHLY = int(os.environ.get("PULSESCORE_MONTHLY", 500))   # 500 gratuit, 30000 STARTER, 0 = illimité


def _now() -> datetime:
    return pipeline.utcnow()


def near_interval(daily_budget: float) -> int:
    """Intervalle visé avant un match, selon les moyens du forfait."""
    env = os.environ.get("WATCH_NEAR_MIN")
    if env:
        return int(env)
    if daily_budget >= 300:
        return 2
    if daily_budget >= 100:
        return 5
    return 10


# ----------------------------------------------------------------- calendrier (gratuit)
def refresh_schedule(con, api, leagues: list[str]) -> dict:
    """Heures de coup d'envoi par compétition via /events (ne consomme pas de crédit)."""
    out = {}
    for lg in leagues:
        try:
            evs = api.events(lg, hours_ahead=48)
        except Exception as e:
            log.warning("Calendrier %s indisponible : %s", lg, e)
            continue
        times = sorted(e["commence_time"].replace("Z", "") for e in evs if e.get("commence_time"))
        db.kv_set(con, f"kickoffs:{lg}", times)
        out[lg] = len(times)
    db.kv_set(con, "schedule_at", db.now_iso())
    return out


def minutes_to_next_kickoff(con, league: str, now: datetime) -> float | None:
    times = db.kv_get(con, f"kickoffs:{league}") or []
    ev = db.rows(con, "SELECT MIN(commence_time) t FROM events WHERE league=? AND completed=0 AND commence_time>?",
                 (league, now.isoformat()))
    if ev and ev[0]["t"]:
        times = times + [ev[0]["t"]]
    future = [datetime.fromisoformat(t[:19]) for t in times if t[:19] > now.isoformat()]
    return (min(future) - now).total_seconds() / 60 if future else None


def target_minutes(mins: float | None, near: int) -> int | None:
    if mins is None or mins > 48 * 60:
        return None                      # pas de match connu dans les 48 h : rien à surveiller
    if mins <= NEAR_WINDOW:
        return near
    if mins <= 360:
        return MID_MIN
    return FAR_MIN


# ----------------------------------------------------------------- seau de crédits
class Bucket:
    """Seau à jetons persistant : se remplit au rythme `per_day` réparti sur la journée active."""

    def __init__(self, con, name: str, per_day: float, capacity: float):
        self.con, self.key = con, f"bucket:{name}"
        self.per_day, self.capacity = per_day, max(1.0, capacity)
        st = db.kv_get(con, self.key) or {"tokens": min(3.0, self.capacity), "ts": db.now_iso()}
        active_min = max(60, (LAST_HOUR - FIRST_HOUR) * 60)
        elapsed = (_now() - datetime.fromisoformat(st["ts"])).total_seconds() / 60
        self.tokens = min(self.capacity, st["tokens"] + elapsed * per_day / active_min)

    def take(self, n: float, reserve: float = 0.0) -> bool:
        if self.tokens - n < reserve:
            return False
        self.tokens -= n
        return True

    def save(self) -> None:
        db.kv_set(self.con, self.key, {"tokens": round(self.tokens, 3), "ts": db.now_iso()})


def _ps_daily(con) -> float:
    if PS_MONTHLY == 0:
        return 5000.0
    from .sources.pulsescore import monthly_budget_today
    return float(monthly_budget_today(con))


# ----------------------------------------------------------------- un passage
def plan(con, leagues: list[str], near: int, source: str) -> list[tuple[float, str, float | None]]:
    """Compétitions à vérifier maintenant, les plus urgentes d'abord : (urgence, compétition, minutes avant match)."""
    now = _now()
    due = []
    for lg in leagues:
        mins = minutes_to_next_kickoff(con, lg, now)
        tgt = target_minutes(mins, near)
        if tgt is None:
            continue
        last = db.kv_get(con, f"watch:{source}:{lg}")
        elapsed = (now - datetime.fromisoformat(last)).total_seconds() / 60 if last else 1e9
        urgency = elapsed / tgt
        if urgency >= 1:
            due.append((urgency + (2 if mins is not None and mins <= NEAR_WINDOW else 0), lg, mins))
    return sorted(due, reverse=True)


def watch_once(con, api) -> dict:
    """Un passage de surveillance. Renvoie ce qui a été vérifié (vide si rien n'était dû)."""
    now = _now()
    leagues = [lg for lg in _leagues(con)]
    sched = db.kv_get(con, "schedule_at")
    if sched is None or datetime.fromisoformat(sched) <= now - timedelta(minutes=SCHEDULE_EVERY_MIN):
        refresh_schedule(con, api, leagues)

    budget = pipeline._daily_budget(con, None)
    near = near_interval(budget)
    done = {}
    from .feeds import healthy_books
    live = healthy_books()
    if live and set(settings.target_books) | {settings.sharp_book} <= live:
        # Le flux temps réel couvre déjà Betclic, Winamax, Unibet et Pinnacle : relevés inutiles,
        # les crédits sont économisés (ils redeviennent utiles si le flux tombe).
        db.kv_set(con, "watch_state", {"near_min": 0, "budget_today": budget, "tokens": None,
                                       "at": db.now_iso(), "mode": "flux temps réel"})
        return {}

    # 1. The Odds API : 1 crédit = Betclic + Winamax + Unibet + Pinnacle (1N2) pour toute une compétition
    n_markets = len(settings.markets.split(","))
    bucket = Bucket(con, "odds", budget, capacity=max(4, budget / 4))
    reserve = bucket.capacity / 2          # gardé pour les fenêtres d'avant-match
    for _, lg, mins in plan(con, leagues, near, "odds"):
        is_near = mins is not None and mins <= NEAR_WINDOW
        if not bucket.take(n_markets, 0 if is_near else reserve):
            continue
        # Le seau règle déjà le rythme (il se remplit au budget du jour, recalculé chaque jour à partir des
        # crédits restants) : force=True lève le plafond journalier fixe, la réserve mensuelle reste protégée.
        rep = pipeline.cycle_odds(con, api, leagues=[lg], hours_ahead=48, force=True)
        db.kv_set(con, f"watch:odds:{lg}", db.now_iso())
        done[lg] = rep.get(lg, "")
        if "matchs" not in str(done[lg]):
            bucket.tokens += n_markets      # rien relevé : le crédit n'a pas été dépensé
        if len(done) >= 3:                  # pas plus de 3 compétitions par passage
            break
    bucket.save()

    # 2. PulseScore : tous les marchés (buts, handicaps…) et Pinnacle via PS3838
    if settings.pulsescore_key:
        from .sources.pulsescore import BOOKS
        ps_daily = _ps_daily(con)
        ps_bucket = Bucket(con, "ps", ps_daily, capacity=max(len(BOOKS), ps_daily / 4))
        # STARTER : 1 requête par minute et par bookmaker → au moins 65 s entre deux passages PulseScore
        gap = int(os.environ.get("PULSESCORE_MIN_GAP_S", 65 if PS_MONTHLY not in (0, 500) else 0))
        last_ps = db.kv_get(con, "watch:ps:last")
        ps_ready = last_ps is None or (now - datetime.fromisoformat(last_ps)).total_seconds() >= gap
        for _, lg, mins in (plan(con, [lg for lg in leagues if lg in settings.active_leagues()], near, "ps") if ps_ready else []):
            is_near = mins is not None and mins <= NEAR_WINDOW
            if not ps_bucket.take(len(BOOKS), 0 if is_near else ps_bucket.capacity / 2):
                continue
            rep = pipeline.cycle_pulsescore(con, [lg], max_requests=len(BOOKS))
            db.kv_set(con, f"watch:ps:{lg}", db.now_iso())
            db.kv_set(con, "watch:ps:last", db.now_iso())
            done[f"{lg} (PulseScore)"] = rep.get(lg, "")
            break                           # une compétition par passage (limite de débit par bookmaker)
        ps_bucket.save()

    if done:
        sel = pipeline.cycle_select(con)
        done["paris à jouer"] = sel.get("selections", 0)
        done["alertes"] = sel.get("alerts", 0)
        db.kv_set(con, "last_odds_refresh", db.now_iso())
        db.kv_set(con, "last_refresh_msg", "; ".join(f"{k} : {v}" for k, v in done.items()))
    db.kv_set(con, "watch_state", {"near_min": near, "budget_today": budget,
                                   "tokens": round(bucket.tokens, 1), "at": db.now_iso(), "mode": "relevés"})
    return done


def _leagues(con) -> list[str]:
    from .scheduler import _leagues_today
    return _leagues_today(con)
