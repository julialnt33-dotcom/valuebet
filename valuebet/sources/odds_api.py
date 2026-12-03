"""Client The Odds API (https://the-odds-api.com) : cotes Betclic FR et Pinnacle, scores.

Accès légal par API, sans scraping. Coût d'un appel de cotes = nb de marchés × nb de « régions » ;
passer `bookmakers=betclic_fr,pinnacle` compte pour une seule région (jusqu'à 10 bookmakers).
Le quota restant est lu dans l'en-tête x-requests-remaining et un budget quotidien est respecté.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import requests

from ..config import settings
from ..markets import SelKey

log = logging.getLogger(__name__)

# Marchés « annexes » disponibles uniquement via l'endpoint par match (plus coûteux)
EVENT_MARKET_MAP = {"btts": "btts", "draw_no_bet": "dnb", "alternate_totals": "totals",
                    "alternate_spreads": "spreads"}


class QuotaExceeded(RuntimeError):
    pass


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def parse_outcome(market_key: str, outcome: dict, home: str, away: str) -> SelKey | None:
    """Convertit une issue The Odds API en sélection interne."""
    name, point = outcome.get("name"), outcome.get("point")
    m = EVENT_MARKET_MAP.get(market_key, market_key)
    side = "home" if name == home else "away" if name == away else None
    if m == "h2h":
        if name == "Draw":
            return SelKey("h2h", "draw")
        return SelKey("h2h", side) if side else None
    if m == "totals" and point is not None and name in ("Over", "Under"):
        return SelKey("totals", name.lower(), float(point))
    if m == "spreads" and point is not None and side:
        return SelKey("spreads", side, float(point))
    if m == "btts" and name in ("Yes", "No"):
        return SelKey("btts", name.lower())
    if m == "dnb" and side:
        return SelKey("dnb", side)
    return None


class OddsAPI:
    def __init__(self, api_key: str | None = None, base: str | None = None):
        self.key = api_key or settings.odds_api_key
        self.base = base or settings.odds_api_base
        self.remaining: int | None = None
        self.used_last: int = 0
        if not self.key:
            raise RuntimeError("ODDS_API_KEY manquante : crée une clé gratuite sur the-odds-api.com")

    def _get(self, path: str, **params) -> list | dict:
        params["apiKey"] = self.key
        r = requests.get(f"{self.base}{path}", params=params, timeout=30)
        if "x-requests-remaining" in r.headers:
            self.remaining = int(float(r.headers["x-requests-remaining"]))
            self.used_last = int(float(r.headers.get("x-requests-last", 0)))
        if r.status_code == 401:
            raise RuntimeError("Clé API refusée (401)")
        if r.status_code == 429:
            raise QuotaExceeded("Quota The Odds API dépassé (429)")
        r.raise_for_status()
        return r.json()

    def sports(self) -> list[dict]:
        """Compétitions actives (gratuit selon la documentation)."""
        return self._get("/sports")

    def events(self, sport: str, hours_ahead: int = 72) -> list[dict]:
        """Liste des matchs à venir. Cet endpoint ne consomme pas de crédit selon la documentation."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return self._get(f"/sports/{sport}/events", dateFormat="iso",
                         commenceTimeFrom=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         commenceTimeTo=(now + timedelta(hours=hours_ahead)).strftime("%Y-%m-%dT%H:%M:%SZ"))

    def odds(self, sport: str, markets: str | None = None, bookmakers: list[str] | None = None) -> list[dict]:
        # Jusqu'à 10 bookmakers = 1 « région » : les bookmakers de consensus ne coûtent rien de plus
        books = bookmakers or ([settings.sharp_book] + settings.comparison_books())[:10]
        return self._get(f"/sports/{sport}/odds", markets=markets or settings.markets,
                         bookmakers=",".join(books), oddsFormat="decimal", dateFormat="iso")

    def event_odds(self, sport: str, event_id: str, markets: str) -> dict:
        books = [settings.target_book, settings.sharp_book]
        return self._get(f"/sports/{sport}/events/{event_id}/odds", markets=markets,
                         bookmakers=",".join(books), oddsFormat="decimal", dateFormat="iso")

    def scores(self, sport: str, days_from: int = 3) -> list[dict]:
        return self._get(f"/sports/{sport}/scores", daysFrom=days_from, dateFormat="iso")


def normalize_events(raw: list[dict], league: str, fetched_at: str) -> tuple[list[dict], list[dict]]:
    """Réponse /odds -> (événements, instantanés de cotes) au format de la base."""
    events, snaps = [], []
    for ev in raw if isinstance(raw, list) else [raw]:
        home, away = ev["home_team"], ev["away_team"]
        events.append({"id": ev["id"], "league": league, "home": home, "away": away,
                       "commence_time": parse_time(ev["commence_time"]).isoformat(), "source": "the-odds-api"})
        for bk in ev.get("bookmakers", []):
            for mk in bk.get("markets", []):
                for oc in mk.get("outcomes", []):
                    key = parse_outcome(mk["key"], oc, home, away)
                    if key is None or not oc.get("price"):
                        continue
                    snaps.append({"event_id": ev["id"], "bookmaker": bk["key"], "market": key.market,
                                  "selection": key.selection, "line": key.line, "price": float(oc["price"]),
                                  "fetched_at": fetched_at, "source": "the-odds-api"})
    return events, snaps
