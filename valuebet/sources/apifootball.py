"""API-Football (https://www.api-football.com) : résultats, blessures et suspensions, statistiques.

Offre gratuite : 100 requêtes par jour. Usage quotidien prévu : environ 6 requêtes
(résultats d'hier et d'aujourd'hui, absences d'aujourd'hui et de demain).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import requests

from .. import db
from ..config import settings
from ..teams import same_team

log = logging.getLogger(__name__)
BASE = "https://v3.football.api-sports.io"
DAILY_LIMIT = 100
FINISHED = {"FT", "AET", "PEN"}


def _today():
    return datetime.now(timezone.utc).date()


class APIFootball:
    def __init__(self, key: str | None = None):
        self.key = key or settings.apifootball_key
        if not self.key:
            raise RuntimeError("APIFOOTBALL_KEY manquante")

    def _get(self, con, path: str, **params) -> list:
        used_key = f"af_used:{_today()}"
        if db.kv_get(con, used_key, 0) >= DAILY_LIMIT - 5:
            raise RuntimeError("API-Football : quota du jour presque atteint")
        r = requests.get(f"{BASE}/{path}", params=params, headers={"x-apisports-key": self.key}, timeout=40)
        db.kv_set(con, used_key, db.kv_get(con, used_key, 0) + 1)
        r.raise_for_status()
        j = r.json()
        if j.get("errors"):
            raise RuntimeError(f"API-Football : {j['errors']}")
        return j.get("response") or []

    def fixtures(self, con, day: str) -> list[dict]:
        """Tous les matchs d'une date (une seule requête, toutes compétitions). Mis en cache 2 h."""
        cache = db.kv_get(con, f"af_fixtures:{day}")
        if cache and cache.get("at", "") >= (datetime.utcnow() - timedelta(hours=2)).isoformat():
            return cache["data"]
        data = self._get(con, "fixtures", date=day)
        slim = [{"id": f["fixture"]["id"], "date": f["fixture"]["date"], "status": f["fixture"]["status"]["short"],
                 "league": f["league"]["name"], "country": f["league"]["country"],
                 "home": f["teams"]["home"]["name"], "away": f["teams"]["away"]["name"],
                 "ft": [f["score"]["fulltime"]["home"], f["score"]["fulltime"]["away"]],
                 "goals": [f["goals"]["home"], f["goals"]["away"]]} for f in data]
        db.kv_set(con, f"af_fixtures:{day}", {"at": datetime.utcnow().isoformat(), "data": slim})
        return slim

    def injuries(self, con, day: str) -> list[dict]:
        """Blessés et suspendus des matchs d'une date. Mis en cache 6 h."""
        cache = db.kv_get(con, f"af_injuries:{day}")
        if cache and cache.get("at", "") >= (datetime.utcnow() - timedelta(hours=6)).isoformat():
            return cache["data"]
        data = self._get(con, "injuries", date=day)
        slim = [{"fixture": i["fixture"]["id"], "team": i["team"]["name"], "player": i["player"]["name"],
                 "type": i["player"].get("type"), "reason": i["player"].get("reason")} for i in data]
        db.kv_set(con, f"af_injuries:{day}", {"at": datetime.utcnow().isoformat(), "data": slim})
        return slim


def find_fixture(fixtures: list[dict], home: str, away: str, kickoff: datetime) -> dict | None:
    for f in fixtures:
        try:
            ko = datetime.fromisoformat(f["date"]).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            continue
        if abs((ko - kickoff).total_seconds()) <= 3 * 3600 and same_team(home, f["home"]) and same_team(away, f["away"]):
            return f
    return None


def results(con, client: APIFootball, events: list[dict]) -> dict[str, tuple[int, int]]:
    """Scores à 90 minutes (prolongations exclues) des matchs terminés, par id de match."""
    out, by_day = {}, {}
    for e in events:
        by_day.setdefault(e["commence_time"][:10], []).append(e)
    for day, evs in by_day.items():
        try:
            fx = client.fixtures(con, day)
        except Exception as ex:
            log.warning("API-Football indisponible : %s", ex)
            continue
        for e in evs:
            f = find_fixture(fx, e["home"], e["away"], datetime.fromisoformat(e["commence_time"]))
            if f and f["status"] in FINISHED:
                sc = f["ft"] if f["ft"][0] is not None else f["goals"]
                if None not in sc:
                    out[e["id"]] = (int(sc[0]), int(sc[1]))
    return out


def absences_for(con, home: str, away: str, kickoff: datetime) -> dict | None:
    """Absents connus (cache uniquement, aucune requête) pour la page d'un match."""
    day = kickoff.strftime("%Y-%m-%d")
    cache = db.kv_get(con, f"af_injuries:{day}")
    if not cache:
        return None
    res = {"home": [], "away": [], "source": "API-Football", "retrieved_at": cache.get("at")}
    for i in cache["data"]:
        side = "home" if same_team(i["team"], home) else "away" if same_team(i["team"], away) else None
        if side:
            res[side].append({"player": i["player"], "type": i["type"], "reason": i["reason"]})
    return res


def refresh_absences(con, client: APIFootball) -> int:
    n = 0
    for d in (0, 1):
        day = str(_today() + timedelta(days=d))
        try:
            n += len(client.injuries(con, day))
        except Exception as ex:
            log.warning("Absences indisponibles : %s", ex)
    return n
