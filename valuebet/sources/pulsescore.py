"""PulseScore (https://pulsescore.net) : tableau complet des cotes Betclic France + PS3838 (cotes Pinnacle).

Offre gratuite : 500 requêtes par mois, 1 requête par seconde et par bookmaker.
Une requête = une compétition pour un bookmaker. Le budget mensuel est réparti par jour.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

import requests

from .. import db
from ..config import settings
from ..markets import SelKey
from ..teams import normalize, same_team

log = logging.getLogger(__name__)
BASE = "https://api.pulsescore.net/api"
# PS3838 = marque professionnelle de Pinnacle (référence). Ordre = priorité quand le budget est court.
BOOKS = {"betclic": "betclic_fr", "ps3838": "pinnacle", "winamax": "winamax_fr", "unibet-fr": "unibet_fr"}
MONTHLY_LIMIT = 500
RESERVE = 20

# Repérage des compétitions dans les noms PulseScore (minuscules, sans accents). Chaque entrée :
# (mots qui doivent tous apparaître, mots interdits)
LEAGUE_PATTERNS = {
    "soccer_france_ligue_one": {"betclic": (["ligue 1"], ["algerie", "tunisie", "maroc", "cote", "senegal", "feminin", "u19", "cameroun", "benin", "egypte", "roumanie"]),
                                "ps3838": (["france", "ligue 1"], ["women", "u19"])},
    "soccer_france_ligue_two": {"betclic": (["ligue 2"], ["algerie", "tunisie", "maroc", "feminin", "u19", "egypte"]),
                                "ps3838": (["france", "ligue 2"], ["women", "u19"])},
    "soccer_epl": {"betclic": (["angl", "premier league"], ["feminin", "u21", "u18", "2"]),
                   "ps3838": (["england", "premier league"], ["women", "u21", "u18", "2"])},
    "soccer_spain_la_liga": {"betclic": (["espagne", "liga"], ["2", "feminin"]),
                             "ps3838": (["spain", "la liga"], ["women", "2"])},
    "soccer_italy_serie_a": {"betclic": (["italie", "serie a"], ["feminin"]),
                             "ps3838": (["italy", "serie a"], ["women"])},
    "soccer_uefa_champs_league": {"betclic": (["ligue des champions"], ["afrique", "caf", "asie", "afc", "concacaf", "feminin", "u19", "qualif"]),
                                  "ps3838": (["uefa", "champions league"], ["women", "qualif", "youth"])},
}


# Winamax et Unibet nomment les compétitions en français, avec ou sans pays : motifs souples,
# le nom le plus court est retenu (la compétition principale) et un match n'est rattaché que s'il existe déjà.
_FR_GENERIC = {
    "soccer_france_ligue_one": (["ligue 1"], ["algerie", "tunisie", "maroc", "cote", "senegal", "feminin", "u19", "cameroun", "benin", "egypte", "roumanie", "arabie", "women"]),
    "soccer_france_ligue_two": (["ligue 2"], ["algerie", "tunisie", "maroc", "feminin", "u19", "egypte", "women"]),
    "soccer_epl": (["premier league"], ["feminin", "u21", "u18", "2", "russie", "ukraine", "egypte", "ecosse", "kazakh", "armenie", "israel", "bahrein", "koweit", "liban", "malte", "jordanie", "irak", "eau", "emirats", "ghana", "nigeria", "kenya", "ouganda", "zambie", "tanzanie", "afrique", "pays de galles", "irlande", "biélorussie", "bielorussie", "syrie", "palestine", "bangladesh", "pakistan", "hong", "canada", "women", "russia", "egypt", "scotland"]),
    "soccer_spain_la_liga": (["liga"], ["2", "feminin", "women", "portugal", "mexique", "argentine", "colombie", "equateur", "perou", "venezuela", "bolivie", "chili", "uruguay", "paraguay", "costa", "honduras", "guatemala", "salvador", "panama", "nicaragua", "promises", "hypermotion", "f "]),
    "soccer_italy_serie_a": (["serie a"], ["feminin", "women", "bresil", "equateur", "brazil", "ecuador"]),
    "soccer_uefa_champs_league": (["champions"], ["afrique", "caf", "asie", "afc", "concacaf", "feminin", "women", "u19", "qualif", "youth", "jeunes", "arabe", "conference", "europa"]),
}
for _lg, _pat in _FR_GENERIC.items():
    LEAGUE_PATTERNS.setdefault(_lg, {})
    LEAGUE_PATTERNS[_lg].setdefault("winamax", _pat)
    LEAGUE_PATTERNS[_lg].setdefault("unibet-fr", _pat)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PulseScore:
    def __init__(self, key: str | None = None):
        self.key = key or settings.pulsescore_key
        if not self.key:
            raise RuntimeError("PULSESCORE_KEY manquante")
        self._last = {}

    def _get(self, con, book: str, path: str, **params):
        wait = 1.15 - (time.time() - self._last.get(book, 0))
        if wait > 0:
            time.sleep(wait)
        r = requests.get(f"{BASE}/{book}/{path}", params=params, timeout=40,
                         headers={"X-Secret": self.key, "Accept-Encoding": "gzip"})
        self._last[book] = time.time()
        month = _now().strftime("%Y-%m")
        db.kv_set(con, f"ps_used:{month}", db.kv_get(con, f"ps_used:{month}", 0) + 1)
        if r.status_code == 429:
            raise RuntimeError("PulseScore : limite de requêtes atteinte (429)")
        r.raise_for_status()
        return r.json()

    # ------------------------------------------------------------------ compétitions
    def leagues(self, con, book: str, max_age_days: int = 7) -> list[str]:
        cache = db.kv_get(con, f"ps_leagues:{book}")
        if cache and cache.get("date", "") >= str((_now() - timedelta(days=max_age_days)).date()):
            return cache["names"]
        names, page = [], 1
        while page <= 15:
            j = self._get(con, book, "soccer/leagues", page=page, limit=30)
            items = j.get("leagues") or j.get("data") or j.get("items") or []
            for it in items:
                names.append(it if isinstance(it, str) else (it.get("league") or it.get("name") or it.get("value")))
            if not j.get("hasNextPage"):
                break
            page += 1
        names = [n for n in names if n]
        db.kv_set(con, f"ps_leagues:{book}", {"date": str(_now().date()), "names": names})
        return names

    def league_events(self, con, book: str, league: str) -> list[dict]:
        j = self._get(con, book, f"soccer/leagues/{requests.utils.quote(league, safe='')}/events", page=1, limit=30)
        return j.get("events") or []


def map_league(names: list[str], league_key: str, book: str) -> str | None:
    pat = LEAGUE_PATTERNS.get(league_key, {}).get(book)
    if not pat:
        return None
    must, banned = pat
    cands = []
    for n in names:
        nn = " " + normalize(n) + " "
        if all(m in nn for m in must) and not any(b in nn for b in banned):
            cands.append(n)
    return min(cands, key=len) if cands else None   # le nom le plus court = la compétition principale


def monthly_budget_today(con) -> int:
    """Requêtes PulseScore utilisables aujourd'hui (le mois est réparti équitablement)."""
    now = _now()
    used = db.kv_get(con, f"ps_used:{now:%Y-%m}", 0)
    next_month = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
    days_left = max(1, (next_month - now).days)
    used_today = db.kv_get(con, f"ps_used_day:{now.date()}", 0)
    return max(0, int((MONTHLY_LIMIT - RESERVE - used + used_today) / days_left) - used_today)


MARKETS = {
    "MATCH_RESULT": lambda o, l: SelKey("h2h", {"HOME": "home", "DRAW": "draw", "AWAY": "away"}.get(o)) if o in ("HOME", "DRAW", "AWAY") else None,
    "OVER_UNDER": lambda o, l: SelKey("totals", o.lower(), float(l)) if o in ("OVER", "UNDER") and l is not None else None,
    "BOTH_TEAMS_TO_SCORE": lambda o, l: SelKey("btts", o.lower()) if o in ("YES", "NO") else None,
    "DRAW_NO_BET": lambda o, l: SelKey("dnb", o.lower()) if o in ("HOME", "AWAY") else None,
    "DOUBLE_CHANCE": lambda o, l: SelKey("dc", {"HOME_DRAW": "1X", "DRAW_AWAY": "X2", "HOME_AWAY": "12"}[o]) if o in ("HOME_DRAW", "DRAW_AWAY", "HOME_AWAY") else None,
    "HOME_OVER_UNDER": lambda o, l: SelKey("team_totals", f"home_{o.lower()}", float(l)) if o in ("OVER", "UNDER") and l is not None else None,
    "AWAY_OVER_UNDER": lambda o, l: SelKey("team_totals", f"away_{o.lower()}", float(l)) if o in ("OVER", "UNDER") and l is not None else None,
    "ASIAN_HANDICAP": lambda o, l: SelKey("spreads", o.lower(), float(l)) if o in ("HOME", "AWAY") and l is not None else None,
}


def parse_markets(ev: dict) -> dict[SelKey, float]:
    out = {}
    for m in ev.get("markets") or []:
        if m.get("period") != "FULL_TIME" or not m.get("isActive", True):
            continue
        conv = MARKETS.get(m.get("canonicalMarket"))
        if not conv:
            continue
        for s in m.get("selections") or []:
            if not s.get("isActive", True) or not s.get("odds") or float(s["odds"]) <= 1:
                continue
            try:
                key = conv(s.get("canonicalOutcome"), s.get("line"))
            except (KeyError, TypeError, ValueError):
                key = None
            if key is not None and key not in out:
                out[key] = float(s["odds"])
    return out


def _find_event(con, league: str, home: str, away: str, start: datetime) -> str | None:
    """Rattache un match PulseScore à un match déjà connu (noms d'équipes + horaire à ±3 h)."""
    rows = db.rows(con, "SELECT id, home, away FROM events WHERE league=? AND commence_time BETWEEN ? AND ?",
                   (league, (start - timedelta(hours=3)).isoformat(), (start + timedelta(hours=3)).isoformat()))
    for r in rows:
        if same_team(home, r["home"]) and same_team(away, r["away"]):
            return r["id"]
    return None


def ingest(con, client: PulseScore, leagues: list[str], max_requests: int | None = None) -> dict:
    """Récupère Betclic + PS3838 pour chaque compétition et enregistre les cotes. Renvoie un compte rendu."""
    from ..pipeline import store_odds
    report, used = {}, 0
    budget = monthly_budget_today(con) if max_requests is None else max_requests
    names = {}
    for book in BOOKS:
        if used >= budget and not db.kv_get(con, f"ps_leagues:{book}"):
            names[book] = []
            continue
        try:
            before = db.kv_get(con, f"ps_used:{_now():%Y-%m}", 0)
            names[book] = client.leagues(con, book)
            used += db.kv_get(con, f"ps_used:{_now():%Y-%m}", 0) - before
        except Exception as e:
            report[f"compétitions {book}"] = f"erreur : {e}"
            names[book] = []
    now_iso = db.now_iso()
    for league in leagues:
        msgs = []
        for book, our_book in BOOKS.items():
            ps_league = map_league(names.get(book, []), league, book)
            if not ps_league:
                msgs.append(f"{book} : compétition introuvable")
                continue
            if used >= budget:
                msgs.append(f"{book} : budget du jour atteint")
                continue
            try:
                events = client.league_events(con, book, ps_league)
                used += 1
            except Exception as e:
                msgs.append(f"{book} : erreur {e}")
                continue
            evs, snaps, n = [], [], 0
            for ev in events:
                if ev.get("live"):
                    continue
                start = datetime.fromisoformat(ev["startTime"].replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
                if start < _now():
                    continue
                eid = _find_event(con, league, ev["home"], ev["away"], start)
                if eid is None:
                    if book != "betclic":
                        continue  # PS3838 seul ne crée pas de match : il sert de référence
                    eid = f"ps:{ev['eventId']}"
                    evs.append({"id": eid, "league": league, "home": ev["home"], "away": ev["away"],
                                "commence_time": start.isoformat(), "source": "pulsescore"})
                    store_odds(con, evs[-1:], [])
                for key, price in parse_markets(ev).items():
                    snaps.append({"event_id": eid, "bookmaker": our_book, "market": key.market, "selection": key.selection,
                                  "line": key.line, "price": price, "fetched_at": now_iso, "source": "pulsescore"})
                n += 1
            store_odds(con, [], snaps)
            msgs.append(f"{book} : {n} matchs, {len(snaps)} cotes")
        report[league] = " · ".join(msgs)
    day = _now().date()
    db.kv_set(con, f"ps_used_day:{day}", db.kv_get(con, f"ps_used_day:{day}", 0) + used)
    if used:
        db.kv_set(con, "last_odds_fetch", db.now_iso())
    return report
