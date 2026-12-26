"""Version en ligne, sans ordinateur : un passage toutes les 15 minutes sur GitHub Actions.

    python -m valuebet.cloud --out live        (live/ = page web + état, publié sur GitHub Pages)

À chaque passage :
  1. une fois par jour : historique des résultats (football-data.co.uk) et réentraînement des modèles ;
  2. calendrier des matchs (gratuit) ; choix des compétitions à vérifier selon l'heure du prochain match
     et les crédits gratuits restants (répartis sur le mois, priorité aux avant-matchs) ;
  3. cotes : tableaux complets PulseScore (tous les paris : 1N2, buts, buteurs, scores…) de Betclic,
     Winamax, Unibet et PS3838 (Pinnacle), relevés au même moment ; 1N2 rapide via The Odds API ;
     entre-temps, 1N2 lu directement sur Unibet et Winamax (sources/direct.py), sans quota : une cote qui bouge
     déclenche un relevé complet du 1N2 chez les 4 bookmakers ;
  4. calcul des deux volets et de la page « À jouer » (board_engine.py) ;
  5. notification ntfy pour chaque nouveau pari à jouer (jamais deux fois le même) ;
  6. règlement des paris conseillés terminés et bilan ;
  7. apprentissage (learning.py) : chaque pronostic est suivi jusqu'à la clôture (CLV) et au résultat, et le
     modèle corrige ses probabilités et ses mises par type de pari ;
  8. écriture de data.json, lu par la page web.
Clés : variables d'environnement (secrets GitHub), jamais écrites dans les fichiers ni dans les journaux.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import board_engine, db, learning, pipeline, push
from .oddsmaker import service as om, tracker as om_tracker, stretch as om_stretch
from . import stats_picks, stats_track, elo, boost_tool, boosts, bourse, cloture, combines, joueurs, membres, prix, proches, resume, team_stats
from .boards import EventIndex, Quote, _utc, event_quotes
from .config import CUPS, LEAGUES, settings
from .sources import betclic_full, boost_pages, direct, winamax_full
from .teams import match_team, same_team

log = logging.getLogger("valuebet.cloud")
BOOKS = ("betclic", "winamax", "unibet-fr", "ps3838")
SHARP_BOOK = "ps3838"
ODDSAPI_BOOKS = {"betclic_fr": "betclic", "winamax_fr": "winamax", "unibet_fr": "unibet-fr", "pinnacle": "ps3838"}
# Noms exacts des compétitions chez chaque bookmaker (PulseScore), vérifiés par les équipes au premier usage
LEAGUE_NAMES = {
    "soccer_france_ligue_one": {"betclic": ["Ligue 1 McDonald’s®", "Ligue 1 McDonald's®"], "winamax": ["Ligue 1 McDonald's®"],
                                "unibet-fr": ["Ligue 1 McDonalds"], "ps3838": ["France - Ligue 1"]},
    "soccer_france_ligue_two": {"betclic": ["Ligue 2 BKT®"], "winamax": ["Ligue 2 BKT®"], "unibet-fr": ["Ligue 2 BKT"],
                                "ps3838": ["France - Ligue 2"]},
    "soccer_epl": {"betclic": ["Angl. Premier League"], "winamax": ["Premier League", "Premier League "],
                   "unibet-fr": ["Premier League"], "ps3838": ["England - Premier League"]},
    "soccer_spain_la_liga": {"betclic": ["Espagne LaLiga"], "winamax": ["LaLiga"], "unibet-fr": ["LaLiga", "Liga"],
                             "ps3838": ["Spain - La Liga", "Spain - LaLiga"]},
    "soccer_italy_serie_a": {"betclic": ["Italie Serie A"], "winamax": ["Serie A"], "unibet-fr": ["Serie A"],
                             "ps3838": ["Italy - Serie A"]},
    "soccer_uefa_champs_league": {"betclic": ["Ligue des Champions"], "winamax": ["Ligue des Champions"],
                                  "unibet-fr": ["Ligue des Champions"], "ps3838": ["UEFA - Champions League"]},
    "soccer_uefa_europa_league": {"betclic": ["Ligue Europa"], "winamax": ["Ligue Europa"], "unibet-fr": ["Ligue Europa"],
                                  "ps3838": ["UEFA - Europa League"]},
    # Coupe du Roi (Espagne) : noms essayés dans l'ordre, le bon est retenu ; un nom introuvable n'est pas réessayé avant 24 h
    "soccer_spain_copa_del_rey": {"betclic": ["Espagne Coupe du Roi", "Coupe du Roi", "Espagne Copa del Rey"],
                                  "winamax": ["Coupe du Roi", "Copa del Rey"], "unibet-fr": ["Coupe du Roi", "Copa del Rey"],
                                  "ps3838": ["Spain - Copa del Rey", "Spain - Cup", "Spain - Copa Del Rey"]},
}
# relevées le jour des matchs seulement : Ligue Europa (un jeudi, quand les autres se reposent), Coupe du Roi (en semaine)
DAY_ONLY = {"soccer_uefa_europa_league", "soccer_spain_copa_del_rey"}
# Coupes à élimination directe sans source de score à 90 minutes ni de mi-temps (score final par The Odds API seulement) :
# score accepté seulement s'il est forcément celui du temps réglementaire, et pas de paris de mi-temps (invérifiables)
KNOCKOUT_NO_REG = CUPS | {"soccer_uefa_europa_league", "soccer_uefa_europa_conference_league"}
# Compétitions lues seulement sur les pages publiques d'Unibet (tous les types de paris), sans quota : ni PulseScore ni
# crédit The Odds API (seul son calendrier gratuit sert). Nos statistiques (OddsMaker, ou Elo pour les coupes) les jugent.
UNIBET_ONLY = [lg for lg in LEAGUES if lg not in LEAGUE_NAMES]
ALL_LEAGUES = list(LEAGUE_NAMES) + UNIBET_ONLY
CUP_DAY = CUPS | {"soccer_uefa_europa_conference_league"}      # relevées le jour des matchs seulement
UB_PAGES_PASS = int(os.environ.get("UNIBET_PAGES_PASS", 24) or 24)   # pages de match Unibet lues au plus par passage
UB_COMP_PASS = 12                                                    # pages de compétition au plus par passage
BC_PAGES_PASS = int(os.environ.get("BETCLIC_PAGES_PASS", 24) or 24)  # pages de match Betclic lues au plus par passage
BC_COMP_PASS = 12
WX_PAGES_PASS = int(os.environ.get("WINAMAX_PAGES_PASS", 12) or 12)  # pages de match Winamax ouvertes au plus par passage
BROWSER = None          # navigateur de la veille des boosts (loop.py) : Winamax ne livre ses cotes qu'à une page ouverte
REG_MAX_MIN = 125
PS_BASE = "https://api.pulsescore.net/api"
PS_MONTHLY = int(os.environ.get("PULSESCORE_MONTHLY", 500))
PS_RESERVE = 15
PLAY_MIN_STAKE = float(os.environ.get("PLAY_MIN_STAKE", 0.01) or 0.01)   # notification seulement à partir de 1 % de bankroll
NEAR_MIN, MID_MIN, FAR_MIN = 15, 120, 480     # rythme visé : < 90 min du match, < 6 h, au-delà

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_events (id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, start TEXT, radar TEXT);
CREATE TABLE IF NOT EXISTS c_quotes (event TEXT, book TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT,
  label TEXT, odds REAL, fetched_at TEXT, PRIMARY KEY (event, book, market, period, line, outcome));
CREATE TABLE IF NOT EXISTS c_notifs (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, title TEXT, body TEXT, kind TEXT, tag TEXT);
CREATE TABLE IF NOT EXISTS c_picks (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, event TEXT, match TEXT,
  league TEXT, start TEXT, market TEXT, label TEXT, book TEXT, odds REAL, prob REAL, value REAL, stake_pct REAL,
  confidence TEXT, boost INTEGER, kind TEXT, notified INTEGER DEFAULT 0, result TEXT, profit_pct REAL, settled_at TEXT,
  period TEXT, line TEXT, outcome TEXT,
  UNIQUE(event, label, book));
CREATE TABLE IF NOT EXISTS c_direct (event TEXT, book TEXT, league TEXT, o1 REAL, ox REAL, o2 REAL, at TEXT,
  b1 REAL, bx REAL, b2 REAL, base_at TEXT, PRIMARY KEY (event, book));
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


# ------------------------------------------------------------------ sources
class PS:
    """PulseScore (requêtes REST) avec compteur mensuel."""

    def __init__(self, con, key: str):
        self.con, self.key, self.last = con, key, 0.0

    def used(self) -> int:
        return db.kv_get(self.con, f"ps_used:{utcnow():%Y-%m}", 0)

    def budget_today(self) -> int:
        now = utcnow()
        nxt = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
        days_left = max(1, (nxt - now).days + 1)
        left = max(0, PS_MONTHLY - PS_RESERVE - self.used())
        spent_today = db.kv_get(self.con, f"ps_day:{now:%Y-%m-%d}", 0)
        return max(0, int(left / days_left + 0.999) - spent_today) if PS_MONTHLY else 10_000

    def get(self, book: str, path: str, **params):
        wait = 1.2 - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        r = requests.get(f"{PS_BASE}/{book}/{path}", params=params, timeout=60,
                         headers={"X-Secret": self.key, "Accept-Encoding": "gzip"})
        self.last = time.time()
        now = utcnow()
        db.kv_set(self.con, f"ps_used:{now:%Y-%m}", self.used() + 1)
        db.kv_set(self.con, f"ps_day:{now:%Y-%m-%d}", db.kv_get(self.con, f"ps_day:{now:%Y-%m-%d}", 0) + 1)
        r.raise_for_status()
        return r.json()

    def events(self, book: str, league_name: str) -> list[dict]:
        from urllib.parse import quote
        return self.get(book, f"soccer/leagues/{quote(league_name, safe='')}/events", page=1, limit=50).get("events") or []


def _reference_teams(con, league: str) -> list[str]:
    m = pipeline.get_model(con, league)
    teams = list(m.teams) if m is not None else []
    teams += [r["home"] for r in db.rows(con, "SELECT home FROM c_events WHERE league=?", (league,))]
    return teams


def _teams_overlap(evs: list[dict], ref: list[str]) -> float:
    if not evs or not ref:
        return 1.0 if evs else 0.0
    hits = sum(1 for e in evs if any(same_team(e.get("home", ""), t) for t in ref))
    return hits / len(evs)


SHARP_DAYS, BOARD_H, BOARD_N = 3, 6, 8


def ps_books(con, idx: EventIndex, league: str, live: set[str], now: datetime) -> tuple[str, ...]:
    """Bookmakers à demander à PulseScore pour une compétition (une requête chacun, sur un quota mensuel).

    Quand la bourse donne le juste prix de tous ses matchs proches, Pinnacle n'est relu que tous les 3 jours ; Unibet et Winamax
    sont sautés si leurs pages viennent d'être lues en entier. Il reste alors surtout Betclic, qui paie le mieux des trois et refuse
    les robots : il est relu 2 à 4 fois plus souvent avec le même quota."""
    ahead = lambda h: [k for k, e in idx.events.items() if e["league"] == league and now < e["start"] <= now + timedelta(hours=h)]
    near = ahead(30) or ahead(72)                       # 30 h : les matchs dont la page Unibet est lue en entier
    if not near or any(k not in live for k in near):
        return BOOKS
    marks = ",".join("?" * len(near))
    last = con.execute("SELECT MAX(c_quotes.fetched_at) FROM c_quotes JOIN c_events ON c_events.id = c_quotes.event WHERE c_events.league=?"
                       " AND book=? AND market <> 'MATCH_RESULT'", (league, SHARP_BOOK)).fetchone()[0]
    if not last or last < (now - timedelta(days=SHARP_DAYS)).isoformat():
        return BOOKS
    since, out = (now - timedelta(hours=BOARD_H)).isoformat(), ["betclic"]
    for book in ("winamax", "unibet-fr"):
        full = con.execute(f"SELECT COUNT(*) FROM (SELECT event FROM c_quotes WHERE book=? AND fetched_at >= ? AND event IN ({marks})"
                           " GROUP BY event HAVING COUNT(DISTINCT market || period) >= ?)", (book, since, *near, BOARD_N)).fetchone()[0]
        if full < len(near):
            out.append(book)
    return tuple(out)


def fetch_league(con, ps: PS, idx: EventIndex, league: str, books: tuple[str, ...] = BOOKS) -> dict:
    """Relève les bookmakers d'une compétition (`books`, les 4 par défaut) au même moment et remplace leurs cotes en base.

    Pinnacle (ps3838) sert de liste officielle des équipes de la compétition : un match dont une équipe n'y figure
    pas (2e division rangée sous le même nom par un bookmaker, équipe réserve…) est écarté. Sans ce filtre, ces
    matchs n'ont ni Pinnacle ni modèle fiable, et les rares cotes disponibles produisent de fausses « erreurs »."""
    rep, now_iso, fetched = {}, utcnow().isoformat(), {}
    for book in sorted(books, key=lambda b: b != SHARP_BOOK):
        names = db.kv_get(con, f"c_name:{book}:{league}")
        cands = [names] if names else LEAGUE_NAMES.get(league, {}).get(book, [])
        miss = db.kv_get(con, f"c_name_miss:{book}:{league}")
        if not names and miss and miss > (utcnow() - timedelta(hours=24)).isoformat():
            continue            # aucun nom trouvé hier : on n'use pas le budget à réessayer
        evs = []
        for name in cands:
            try:
                evs = ps.events(book, name)
            except requests.HTTPError as e:
                rep[book] = f"erreur {e.response.status_code}"
                continue
            if evs and _teams_overlap(evs, _reference_teams(con, league)) >= 0.4:
                db.kv_set(con, f"c_name:{book}:{league}", name)
                break
            evs = []
        if not evs and not names and book not in rep:
            db.kv_set(con, f"c_name_miss:{book}:{league}", now_iso)
        if book in rep and not evs:
            continue            # relevé en échec : on garde les cotes précédentes plutôt que de tout effacer
        fetched[book] = [e for e in evs if not e.get("live")]

    # équipes de la compétition selon Pinnacle, cumulées d'un relevé à l'autre (Pinnacle n'affiche parfois qu'une journée)
    seen = db.kv_get(con, f"c_teams:{league}") or {}
    seen = seen if isinstance(seen, dict) else {}
    for e in fetched.get(SHARP_BOOK, []):
        for t in (e.get("home", ""), e.get("away", "")):
            if t:
                seen[t] = now_iso[:10]
    old = (utcnow() - timedelta(days=60)).isoformat()[:10]
    seen = {t: d for t, d in seen.items() if d >= old}       # équipe absente 60 jours : reléguée ou hors compétition
    db.kv_set(con, f"c_teams:{league}", seen)
    teams = sorted(seen)
    if len(teams) < 10:
        teams = []              # liste trop courte pour servir de filtre

    def in_league(ev: dict) -> bool:
        return not teams or (any(same_team(ev.get("home", ""), t) for t in teams)
                             and any(same_team(ev.get("away", ""), t) for t in teams))

    for book, evs in fetched.items():
        kept = [e for e in evs if book == SHARP_BOOK or in_league(e)]
        quotes = []
        for ev in kept:
            quotes += event_quotes(book, ev, idx.resolve(ev, league), now_iso)
        _store(con, idx, league, book, quotes, replace=True)
        rep[book] = f"{len(kept)} matchs" + (f" ({len(evs) - len(kept)} hors compétition écartés)" if len(kept) < len(evs) else "") \
            + f", {len(quotes)} cotes"
    return rep


def fetch_oddsapi(con, idx: EventIndex, league: str, key: str) -> str:
    """1N2 des 3 bookmakers + Pinnacle en 1 crédit (The Odds API), entre deux relevés complets."""
    books = ",".join(ODDSAPI_BOOKS)
    r = requests.get(f"https://api.the-odds-api.com/v4/sports/{league}/odds", timeout=30,
                     params={"apiKey": key, "markets": "h2h", "bookmakers": books, "oddsFormat": "decimal", "dateFormat": "iso"})
    if r.status_code != 200:
        return f"erreur {r.status_code}"
    db.kv_set(con, "oddsapi_remaining", int(float(r.headers.get("x-requests-remaining", 0) or 0)))
    now_iso, quotes = utcnow().isoformat(), []
    for ev in r.json():
        eid = idx.resolve({"home": ev["home_team"], "away": ev["away_team"], "startTime": ev["commence_time"]}, league)
        for bk in ev.get("bookmakers", []):
            book = ODDSAPI_BOOKS.get(bk["key"])
            for mk in bk.get("markets", []):
                for oc in mk.get("outcomes", []):
                    o = "HOME" if oc["name"] == ev["home_team"] else "AWAY" if oc["name"] == ev["away_team"] else "DRAW"
                    lab = {"HOME": "1 (domicile)", "DRAW": "Nul", "AWAY": "2 (extérieur)"}[o]
                    quotes.append(Quote(eid, book, "MATCH_RESULT", "FULL_TIME", "", o, f"Résultat : {lab}",
                                        float(oc["price"]), now_iso))
    _store(con, idx, league, None, quotes, replace=False)
    return f"{len(quotes)} cotes 1N2"


EXTRA_FD = ["E1", "SP2", "I2", "D2"]          # historiques en plus de ceux du modèle Elo (elo.FD_CODES)


def refresh_history() -> int:
    """Saison en cours (football-data.co.uk) de chaque championnat lu sur Unibet, une fois par jour : 1 fichier chacun.
    Les 7 championnats principaux sont déjà rafraîchis par l'entretien des modèles."""
    from .sources import football_data
    main = {LEAGUES[lg]["fd"] for lg in settings.active_leagues() if LEAGUES.get(lg, {}).get("fd")}
    codes = sorted({LEAGUES[lg]["fd"] for lg in UNIBET_ONLY if LEAGUES.get(lg, {}).get("fd")} - main)
    for code in codes:
        football_data.download(code, seasons=settings.history_seasons[-1:], force_current=True)
    return len(codes)


def save_events(con, idx: EventIndex) -> None:
    for eid, e in idx.events.items():
        con.execute("INSERT OR REPLACE INTO c_events(id, league, home, away, start, radar) VALUES(?,?,?,?,?,?)",
                    (eid, e["league"], e["home"], e["away"], e["start"].isoformat(),
                     next((r for r, i in idx.by_radar.items() if i == eid), None)))


def _store(con, idx: EventIndex, league: str, book: str | None, quotes: list[Quote], replace: bool) -> None:
    for eid, e in idx.events.items():
        con.execute("INSERT OR REPLACE INTO c_events(id, league, home, away, start, radar) VALUES(?,?,?,?,?,?)",
                    (eid, e["league"], e["home"], e["away"], e["start"].isoformat(),
                     next((r for r, i in idx.by_radar.items() if i == eid), None)))
    if replace and book:
        ids = {q.event for q in quotes}
        for eid in ids:          # une cote absente du nouveau tableau n'est plus proposée (retirée ou suspendue)
            con.execute("DELETE FROM c_quotes WHERE event=? AND book=?", (eid, book))
        # matchs de la compétition que ce bookmaker ne propose plus (ou écartés : 2e division, autre pays…)
        con.execute("DELETE FROM c_quotes WHERE book=? AND event IN (SELECT id FROM c_events WHERE league=?)"
                    + (f" AND event NOT IN ({','.join('?' * len(ids))})" if ids else ""), (book, league, *ids))
    con.executemany("INSERT OR REPLACE INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)",
                    [(q.event, q.book, q.market, q.period, q.line, q.outcome, q.label, q.odds, q.fetched_at) for q in quotes])
    con.commit()


def load_index(con) -> EventIndex:
    idx = EventIndex()
    for r in db.rows(con, "SELECT * FROM c_events"):
        idx.events[r["id"]] = {"home": r["home"], "away": r["away"], "start": datetime.fromisoformat(r["start"]),
                               "league": r["league"]}
        if r["radar"]:
            idx.by_radar[r["radar"]] = r["id"]
    return idx


# ------------------------------------------------------------------ planification
def schedule(con, key: str) -> dict[str, float]:
    """Minutes avant le prochain match de chaque compétition (endpoint gratuit /events, toutes les 3 h)."""
    cache = db.kv_get(con, "c_schedule") or {}
    if cache.get("at", "") < (utcnow() - timedelta(hours=3)).isoformat() and key:
        out = {}
        for lg in ALL_LEAGUES:
            try:
                r = requests.get(f"https://api.the-odds-api.com/v4/sports/{lg}/events", timeout=30,
                                 params={"apiKey": key, "dateFormat": "iso"})
                times = sorted(e["commence_time"] for e in r.json()) if r.status_code == 200 else []
            except Exception:
                times = []
            out[lg] = [t for t in times]
        cache = {"at": utcnow().isoformat(), "kickoffs": out}
        db.kv_set(con, "c_schedule", cache)
    now = utcnow()
    mins = {}
    kick = dict(cache.get("kickoffs") or {})
    for lg in ALL_LEAGUES:            # calendrier absent chez The Odds API (coupes, petits championnats) : celui lu sur les
        if not kick.get(lg):          # pages Unibet et Betclic de la compétition, sinon celui d'ESPN (`couverture`)
            kick[lg] = sorted(set(db.kv_get(con, f"ub_kick:{lg}") or []) | set(db.kv_get(con, f"bc_kick:{lg}") or [])) \
                or list(db.kv_get(con, f"espn_kick:{lg}") or [])
    for lg, times in kick.items():
        fut = [(_utc(t) - now).total_seconds() / 60 for t in times if _utc(t) > now]
        if fut:
            mins[lg] = min(fut)
    return mins


PRE_MIN = 75     # relevé complet d'avant-match : dans les 75 min qui précèdent le coup d'envoi


def prematch_reserve(con, mins: dict[str, float], source: str, now: datetime) -> list[str]:
    """Compétitions qui jouent aujourd'hui (jour UTC du budget) et n'ont pas encore eu leur relevé d'avant-match,
    de la plus proche à la plus lointaine. Les crédits du jour leur sont réservés : sans cela, ils partaient tous dès
    le matin, et les cotes complètes (buts, mi-temps, joueurs…) dataient de 12 h au coup d'envoi."""
    out = []
    for lg, m in sorted(mins.items(), key=lambda kv: kv[1]):
        ko = now + timedelta(minutes=m)
        if m < 0 or ko.date() != now.date():
            continue
        last = db.kv_get(con, f"c_last:{source}:{lg}")
        if last is None or datetime.fromisoformat(last) < ko - timedelta(minutes=PRE_MIN):
            out.append(lg)
    return out


def ps_allowed(lg: str, mins: dict[str, float], reserve: list[str], budget: int, cost: int) -> bool:
    """Un relevé d'avant-match passe dans l'ordre des coups d'envoi ; tout autre relevé ne passe que s'il reste
    de quoi faire tous les relevés d'avant-match du jour."""
    if lg in reserve and mins.get(lg, 1e9) <= PRE_MIN:
        return cost * (reserve.index(lg) + 1) <= budget
    return cost * (len(reserve) + 1) <= budget


MORNING = (7.75, 9.25)       # heure de Paris : la liste du jour est figée à 9 h (`prix`), avec des cotes fraîches


def morning(con, mins: dict[str, float], source: str, now: datetime) -> list[str]:
    """Juste avant la liste du jour : compétitions qui jouent aujourd'hui et dont les cotes ont plus de 3 h."""
    here = now.replace(tzinfo=timezone.utc).astimezone(_paris())
    if not MORNING[0] <= here.hour + here.minute / 60 < MORNING[1]:
        return []
    out = []
    for lg, m in sorted(mins.items(), key=lambda kv: kv[1]):
        last = db.kv_get(con, f"c_last:{source}:{lg}")
        if (here + timedelta(minutes=m)).date() == here.date() and (last is None or now - datetime.fromisoformat(last) >= timedelta(hours=3)):
            out.append(lg)
    return out


def morning_allowed(reserve: list[str], budget: int, cost: int) -> bool:
    """Le relevé du matin peut prendre jusqu'à la moitié des crédits réservés à l'avant-match."""
    return budget - cost >= cost * (len(reserve) // 2)


def due(con, mins: dict[str, float], source: str) -> list[str]:
    now, out = utcnow(), []
    for lg, m in sorted(mins.items(), key=lambda kv: kv[1]):
        if m > (14 if lg in DAY_ONLY else 72) * 60:
            continue
        target = NEAR_MIN if m <= max(90, PRE_MIN) else MID_MIN if m <= 360 else FAR_MIN
        last = db.kv_get(con, f"c_last:{source}:{lg}")
        if last is None or (now - datetime.fromisoformat(last)).total_seconds() / 60 >= target:
            out.append(lg)
    return out


# ------------------------------------------------------------------ relevés directs (Unibet, Winamax)
# une issue dont la probabilité affichée (1/cote) bouge de 1,5 point déclenche un relevé The Odds API des 4 bookmakers
# (1,69 → 1,76 compte ; 13 → 12 est un simple cran de cote)
DIRECT_MOVE = 0.015
DIRECT_HORIZON_H = 24             # seuls les matchs des prochaines 24 h peuvent consommer un crédit
DIRECT_SHARP_H = 1                # une cote directe n'est comparée qu'à un prix Pinnacle de moins d'1 h
DIRECT_PAUSE_H = 6                # après un refus du site, aucune nouvelle tentative pendant 6 h
WINAMAX_DAY = int(os.environ.get("WINAMAX_RUNS_DAY", 24) or 24)      # lancements Apify par jour (offre gratuite)


def _direct_every(m: float) -> int:
    """Minutes entre deux relevés directs selon le temps avant le prochain match."""
    return 14 if m <= 360 else 30 if m <= 1440 else 120


def _on(name: str) -> bool:
    return os.environ.get(name, "1") not in ("0", "false", "non")


def fetch_direct(con, mins: dict[str, float], token: str = "") -> tuple[dict, dict]:
    """1N2 lu directement : {(bookmaker, compétition): [matchs]}, et un compte rendu par bookmaker."""
    now, out, rep = utcnow(), {}, {}
    near = [lg for lg, m in sorted(mins.items(), key=lambda kv: kv[1]) if m <= 72 * 60]

    def wanted(book: str, factor: int = 1) -> list[str]:
        w = []
        for lg in near:
            last = db.kv_get(con, f"c_last:direct-{book}:{lg}")
            if last is None or (now - datetime.fromisoformat(last)).total_seconds() / 60 >= _direct_every(mins[lg]) * factor:
                w.append(lg)
        return w

    def paused(book: str) -> str | None:
        p = db.kv_get(con, f"direct_pause:{book}") or {}
        return p.get("why") if p.get("until", "") > now.isoformat() else None

    def refuse(book: str, why: str) -> None:
        db.kv_set(con, f"direct_pause:{book}", {"until": (now + timedelta(hours=DIRECT_PAUSE_H)).isoformat(), "why": why})
        rep[book] = f"{why} : pause de {DIRECT_PAUSE_H} h, relevés habituels conservés"

    if _on("DIRECT_UNIBET"):
        if paused("unibet-fr"):
            rep["unibet-fr"] = f"en pause ({paused('unibet-fr')})"
        else:
            n = 0
            try:
                paths = unibet_paths(con, now)
            except direct.Refused as e:
                refuse("unibet-fr", str(e))
                paths = {}
            # compétitions sans calendrier connu : leur page est relue toutes les 12 h pour découvrir leurs matchs
            unknown = [lg for lg in paths if lg not in mins and (db.kv_get(con, f"ub_kick:{lg}") is None or (
                db.kv_get(con, f"c_last:direct-unibet-fr:{lg}") or "") < (now - timedelta(hours=12)).isoformat())]
            todo = [x for x in wanted("unibet-fr") if x in paths and (x not in CUP_DAY or mins[x] <= 14 * 60)] + unknown
            for i, lg in enumerate(todo[:UB_COMP_PASS]):
                if i:
                    direct.pause()
                try:
                    evs = direct.unibet(lg, path=paths[lg])
                except direct.Refused as e:
                    refuse("unibet-fr", str(e))
                    break
                except Exception as e:
                    log.warning("Unibet %s : %s", lg, type(e).__name__)
                    rep["unibet-fr"] = f"erreur {type(e).__name__}"
                    if lg not in mins:          # page retirée pendant la trêve (404) : nouvel essai dans 12 h, pas à chaque passage
                        db.kv_set(con, f"c_last:direct-unibet-fr:{lg}", utcnow().isoformat())
                        db.kv_set(con, f"ub_kick:{lg}", [])
                    continue
                db.kv_set(con, f"c_last:direct-unibet-fr:{lg}", utcnow().isoformat())
                out[("unibet-fr", lg)] = evs
                n += len(evs)
                # matchs de la compétition (pour lire ensuite leur page complète) et son calendrier
                db.kv_set(con, f"ub_ev:{lg}", [{k: e[k] for k in ("home", "away", "startTime", "url")} for e in evs])
                db.kv_set(con, f"ub_kick:{lg}", sorted(e["startTime"] for e in evs))    # calendrier de secours
            if n:
                rep["unibet-fr"] = f"{n} matchs"
    if _on("DIRECT_BETCLIC"):
        if paused("betclic"):
            rep["betclic"] = f"en pause ({paused('betclic')})"
        else:
            n, seen = 0, 0
            try:
                paths = betclic_paths(con, now)
            except direct.Refused as e:
                refuse("betclic", str(e))
                paths = {}
            unknown = [lg for lg in paths if lg not in mins and (db.kv_get(con, f"bc_kick:{lg}") is None or (
                db.kv_get(con, f"c_last:direct-betclic:{lg}") or "") < (now - timedelta(hours=12)).isoformat())]
            todo = [x for x in wanted("betclic") if x in paths and (x not in CUP_DAY or mins[x] <= 14 * 60)]
            todo += [x for x in unknown if x not in todo]
            for i, lg in enumerate(todo[:BC_COMP_PASS]):
                if i:
                    time.sleep(1.5)
                try:
                    evs = betclic_full.parse_competition(direct.get_betclic(betclic_full.url(paths[lg])), now)
                except direct.Refused as e:
                    refuse("betclic", str(e))
                    break
                except Exception as e:
                    log.warning("Betclic %s : %s", lg, type(e).__name__)
                    rep["betclic"] = f"erreur {type(e).__name__}"
                    continue
                seen += 1
                db.kv_set(con, f"c_last:direct-betclic:{lg}", utcnow().isoformat())
                db.kv_set(con, f"bc_ev:{lg}", [{k: e[k] for k in ("home", "away", "startTime", "url", "names")} for e in evs])
                db.kv_set(con, f"bc_kick:{lg}", sorted(e["startTime"] for e in evs))     # calendrier de secours
                withodds = [e for e in evs if e["odds"]]
                if withodds:
                    out[("betclic", lg)] = withodds
                n += len(withodds)
            if seen:
                rep["betclic"] = f"{n} matchs ({seen} compétitions lues)"
    if token and _on("DIRECT_WINAMAX"):
        day, want = f"direct_wx:{now:%Y-%m-%d}", [x for x in wanted("winamax", 2) if x in direct.WINAMAX_WORDS]
        runs = db.kv_get(con, day, 0)
        if paused("winamax"):
            rep["winamax"] = f"en pause ({paused('winamax')})"
        elif want and runs >= WINAMAX_DAY:
            rep["winamax"] = "lancements du jour utilisés"
        elif want:
            db.kv_set(con, day, runs + 1)
            try:
                got = direct.winamax(token, near)
                for lg in near:
                    db.kv_set(con, f"c_last:direct-winamax:{lg}", utcnow().isoformat())
                    if got.get(lg):
                        out[("winamax", lg)] = got[lg]
                rep["winamax"] = f"{sum(map(len, got.values()))} matchs"
            except direct.Refused as e:
                refuse("winamax", str(e))
            except Exception as e:      # le message d'erreur n'est pas écrit : il pourrait contenir des détails du compte
                log.warning("Winamax (Apify) : %s", type(e).__name__)
                rep["winamax"] = f"erreur {type(e).__name__}"
    elif not token:
        rep["winamax"] = "relevé direct inactif (secret APIFY_TOKEN absent)"
    con.commit()
    return out, rep


def unibet_paths(con, now: datetime) -> dict[str, str]:
    """{compétition: chemin de sa page Unibet}. Chemins vérifiés, plus ceux trouvés par motif sur l'accueil football et
    les pages des pays (relues toutes les 12 h : 11 pages)."""
    got = db.kv_get(con, "ub_paths") or {}
    if (got.get("at") or "") < (now - timedelta(hours=12)).isoformat():
        pages = []
        for i, url in enumerate(["https://www.unibet.fr/paris-football"]
                                + [f"https://www.unibet.fr/paris-football/{c}" for c in direct.UNIBET_COUNTRIES]):
            if i:
                direct.pause()
            try:
                pages.append(direct.get_unibet(url))
            except direct.Refused:
                raise
            except Exception as e:
                log.warning("Unibet %s : %s", url, type(e).__name__)
        found = direct.discover_unibet(pages)
        got = {"at": now.isoformat(), "paths": {**(got.get("paths") or {}), **found}}
        db.kv_set(con, "ub_paths", got)
    return {**(got.get("paths") or {}), **direct.UNIBET_PAGES}


def betclic_paths(con, now: datetime) -> dict[str, str]:
    """{compétition: chemin de sa page Betclic}. Numéros vérifiés, plus ceux trouvés par motif dans les liens de l'accueil
    football et du Top européen (relus toutes les 12 h : 2 pages)."""
    got = db.kv_get(con, "bc_paths") or {}
    if (got.get("at") or "") < (now - timedelta(hours=12)).isoformat():
        found = {}
        for i, u in enumerate(betclic_full.HUB):
            if i:
                time.sleep(1.5)
            try:
                found.update(betclic_full.competitions(direct.get_betclic(u)))
            except direct.Refused:
                raise
            except Exception as e:
                log.warning("Betclic %s : %s", u, type(e).__name__)
        got = {"at": now.isoformat(), "paths": {**(got.get("paths") or {}), **found}}
        db.kv_set(con, "bc_paths", got)
    return {lg: p for lg, p in {**(got.get("paths") or {}), **betclic_full.PAGES}.items() if lg in LEAGUES}


def _full_every(m: float) -> float:
    """Minutes entre deux lectures complètes de la page d'un match, selon le temps avant le coup d'envoi."""
    return 40 if m <= 120 else 90 if m <= 360 else 360 if m <= 1440 else 720


class Market:
    """Ce que la bourse sait au moment de relire les bookmakers : `live`, matchs dont le juste prix est connu en temps réel (une cote
    fraîche y est toujours comparable) ; `moved`, matchs dont ce prix a bougé depuis la dernière lecture, à relire tout de suite."""

    def __init__(self, con=None, idx: EventIndex | None = None, now: datetime | None = None):
        books = bourse.load(con, now) if con is not None else {}
        self.live = {k for k, b in books.items() if (now - datetime.fromisoformat(b.at)) <= timedelta(hours=4)}
        self.moved = bourse.moved(con, books, idx.events, now) if books else {}

    def every(self, eid: str, m: float, now: datetime) -> float:
        """Minutes entre deux lectures de la page d'un match."""
        here = now.replace(tzinfo=timezone.utc).astimezone(_paris())
        if eid in self.moved:
            return URGENT_MIN
        if MORNING[0] <= here.hour + here.minute / 60 < MORNING[1] and m <= 16 * 60:
            return 60                                       # avant la liste de 9 h : les cotes du jour sont relues
        return _full_every(m)


URGENT_MIN = 12


def fetch_unibet_full(con, idx: EventIndex, now: datetime, market: Market | None = None) -> dict:
    """Tous les types de paris d'Unibet, page par page, pour les matchs des 30 prochaines heures (les plus proches d'abord)."""
    from .sources import unibet_full
    return fetch_full(con, idx, now, unibet_full.BOOK, "ub", direct.get_unibet,
                      lambda page, ev: unibet_full.parse_event(page, ev["home"], ev["away"]), "DIRECT_UNIBET", UB_PAGES_PASS, market)


def fetch_betclic_full(con, idx: EventIndex, now: datetime, market: Market | None = None) -> dict:
    """Tous les types de paris affichés par Betclic sur la page de chaque match des 30 prochaines heures."""
    return fetch_full(con, idx, now, betclic_full.BOOK, "bc", direct.get_betclic,
                      lambda page, ev: betclic_full.parse_event(page, ev["home"], ev["away"], tuple(ev.get("names") or ())),
                      "DIRECT_BETCLIC", BC_PAGES_PASS, market)


def fetch_full(con, idx: EventIndex, now: datetime, book: str, pre: str, get, parse, env: str, per_pass: int,
               market: Market | None = None) -> dict:
    """Page de chaque match proche d'un bookmaker (matchs listés sous kv `{pre}_ev:<compétition>`), lue en entier. D'abord les matchs
    dont le marché vient de bouger, puis les plus proches.

    Match suivi par la bourse : toujours lu, son juste prix est connu en temps réel. Sinon, une cote n'est enregistrée que si le
    match n'a aucun prix Pinnacle, ou un prix Pinnacle de moins d'1 h sur tous ses paris : comparer une cote fraîche à un vieux
    prix Pinnacle créerait de faux avantages (même règle que le 1N2 direct)."""
    market = market or Market()
    if not _on(env) or (db.kv_get(con, f"direct_pause:{book}") or {}).get("until", "") > now.isoformat():
        return {}
    limit = (now - timedelta(hours=DIRECT_SHARP_H)).isoformat()
    sharp = {r["event"]: r["t"] for r in db.rows(con, "SELECT event, MIN(fetched_at) t FROM c_quotes WHERE book=? GROUP BY event",
                                                    (SHARP_BOOK,))}
    cands = []
    for lg in ALL_LEAGUES:
        for ev in db.kv_get(con, f"{pre}_ev:{lg}") or []:
            eid = idx.resolve(ev, lg, create=False)
            if eid is None or not ev.get("url"):
                continue
            m = (idx.events[eid]["start"] - now).total_seconds() / 60
            if not 5 < m <= 30 * 60 or (eid not in market.live and eid in sharp and sharp[eid] < limit):
                continue
            last = db.kv_get(con, f"{pre}_full:{eid}") or ""
            if last and (now - datetime.fromisoformat(last)).total_seconds() / 60 < market.every(eid, m, now):
                continue
            cands.append((eid not in market.moved, m, eid, ev))
    rep = {"matchs lus": 0, "cotes": 0}
    for i, (_, m, eid, ev) in enumerate(sorted(cands, key=lambda c: c[:2])[:per_pass]):
        if i:
            time.sleep(1.5)
        try:
            page = get(ev["url"])
        except direct.Refused as e:
            db.kv_set(con, f"direct_pause:{book}", {"until": (now + timedelta(hours=DIRECT_PAUSE_H)).isoformat(), "why": str(e)})
            rep["refus"] = str(e)
            break
        except Exception as e:
            log.warning("%s (page du match) : %s", book, type(e).__name__)
            continue
        at = utcnow().isoformat()
        e = idx.events[eid]
        rows = parse(page, ev)
        db.kv_set(con, f"{pre}_full:{eid}", at)
        if not rows:
            rep["pages sans cote comprise"] = rep.get("pages sans cote comprise", 0) + 1
            continue
        for mk, per in {(r[0], r[1]) for r in rows}:        # ce tableau remplace l'ancien (issue retirée = plus proposée)
            con.execute("DELETE FROM c_quotes WHERE event=? AND book=? AND market=? AND period=?", (eid, book, mk, per))
        con.executemany("INSERT OR REPLACE INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [(eid, book, *r, at) for r in rows])
        rep["matchs lus"] += 1
        name = LEAGUES.get(e["league"], {}).get("name", e["league"])
        rep.setdefault("par compétition", {})
        rep["par compétition"][name] = rep["par compétition"].get(name, 0) + 1
        rep["cotes"] += len(rows)
    con.execute(f"DELETE FROM kv WHERE key LIKE '{pre}_full:%' AND value < ?", (json.dumps((now - timedelta(days=3)).isoformat()),))
    con.commit()
    rep["en attente"] = max(0, len(cands) - per_pass)
    return rep


def fetch_winamax_full(con, idx: EventIndex, now: datetime, market: Market | None = None) -> dict:
    """Paris de Winamax pour les matchs des 30 prochaines heures, lus dans le navigateur de la veille.

    1. La page football (relue toutes les 30 min) donne les matchs de Winamax et leur pari principal : rapprochés des
       nôtres par équipes et heure, leurs cotes comprises sont enregistrées.
    2. La page de chaque match proche, si Winamax l'accepte, donne tous ses paris. Refusée (403 le 15 déc. 2026 depuis
       GitHub) : pause de 6 h pour ces pages seulement, sans contournement ; la page football continue.
    Mêmes règles que les autres relevés complets (match suivi par la bourse, ou Pinnacle de moins d'1 h ; intervalle selon l'heure du
    match). Ce qui n'est pas compris est compté dans le compte rendu, pour être corrigé."""
    market = market or Market()
    br = BROWSER
    if br is None or not _on("DIRECT_WINAMAX_FULL"):
        return {"état": "navigateur indisponible" if br is None else "désactivé"}
    rep: dict = {"matchs lus": 0, "cotes": 0}
    paused = lambda k: (db.kv_get(con, f"direct_pause:{k}") or {}).get("until", "") > now.isoformat()

    def refuse(k, why):
        db.kv_set(con, f"direct_pause:{k}", {"until": (now + timedelta(hours=DIRECT_PAUSE_H)).isoformat(), "why": why})
        rep[f"refus ({'page football' if k == 'winamax-sport' else 'pages de match'})"] = why
    limit = (now - timedelta(hours=DIRECT_SHARP_H)).isoformat()
    sharp = {r["event"]: r["t"] for r in db.rows(con, "SELECT event, MIN(fetched_at) t FROM c_quotes WHERE book=? GROUP BY event",
                                                    (SHARP_BOOK,))}
    unknown = Counter()

    def ours(wx):
        """[(minutes avant le match, notre match, match Winamax)] pour nos matchs des 30 prochaines heures."""
        out = []
        for eid, e in idx.events.items():
            m = (e["start"] - now).total_seconds() / 60
            if e["league"] not in LEAGUES or not 5 < m <= 30 * 60:
                continue
            w = next((x for x in wx if abs((x["start"] - e["start"]).total_seconds()) <= 3 * 3600
                      and winamax_full.same(x["home"], e["home"]) and winamax_full.same(x["away"], e["away"])), None)
            if w is not None:
                out.append((m, eid, w))
        return out

    def store(eid, rows, at):
        for mk, per in {(r[0], r[1]) for r in rows}:
            con.execute("DELETE FROM c_quotes WHERE event=? AND book=? AND market=? AND period=?", (eid, winamax_full.BOOK, mk, per))
        con.executemany("INSERT OR REPLACE INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [(eid, winamax_full.BOOK, *r, at) for r in rows])

    known = db.kv_get(con, "wx_matches") or {}
    if not paused("winamax-sport") and (known.get("at") or "") < (now - timedelta(minutes=12 if market.moved else 28)).isoformat():
        try:
            objs = br.frames(winamax_full.SPORT_PAGE, wait_s=10, enough=lambda g: sum(len(d.get("matches") or {}) for d in g) > 40)
        except direct.Refused as e:
            refuse("winamax-sport", str(e))
            objs = None
        except Exception as e:
            log.warning("Winamax (page football) : %s", type(e).__name__)
            rep["erreur page football"] = type(e).__name__
            objs = None
        if objs is not None:
            st = winamax_full.merge(objs)
            ms = winamax_full.matches(st)
            known = {"at": now.isoformat(), "list": [{**m, "start": m["start"].isoformat()} for m in ms]}
            db.kv_set(con, "wx_matches", known)
            if not ms:
                rep["structure reçue"] = winamax_full.describe(objs)
            at, n = utcnow().isoformat(), 0          # pari principal de chaque match, lu sur la page football
            for m, eid, w in ours([{**x, "start": x["start"]} for x in ms]):
                if eid not in market.live and eid in sharp and sharp[eid] < limit:
                    continue
                e = idx.events[eid]
                rows = winamax_full.parse_match(st, w["id"], e["home"], e["away"], (w["home"], w["away"]), unknown)
                if rows:
                    store(eid, rows, at)
                    n += 1
                    rep["cotes"] += len(rows)
            rep["matchs cotés (page football)"] = n
    wx = [{**m, "start": datetime.fromisoformat(m["start"])} for m in known.get("list") or []]
    rep["matchs Winamax vus"] = len(wx)
    near = ours(wx)
    rep["rapprochés des nôtres"] = len(near)
    if paused("winamax-match") or paused("winamax-full"):         # « winamax-full » : pause posée par la version du 15 déc.
        why = (db.kv_get(con, "direct_pause:winamax-match") or db.kv_get(con, "direct_pause:winamax-full") or {}).get("why")
        rep["pages de match"] = f"en pause ({why})"
        near = []
    cands = []
    for m, eid, w in near:
        if eid not in market.live and eid in sharp and sharp[eid] < limit:
            continue
        last = db.kv_get(con, f"wx_full:{eid}") or ""
        if last and (now - datetime.fromisoformat(last)).total_seconds() / 60 < market.every(eid, m, now):
            continue
        cands.append((eid not in market.moved, m, eid, w))
    for _, m, eid, w in sorted(cands, key=lambda c: c[:2])[:WX_PAGES_PASS]:
        try:
            objs = br.frames(winamax_full.match_url(w["id"]), wait_s=8,
                             enough=lambda g: sum(len(d.get("bets") or {}) for d in g) > 15)
        except direct.Refused as e:
            refuse("winamax-match", str(e))
            break
        except Exception as e:
            log.warning("Winamax (page du match) : %s", type(e).__name__)
            continue
        at, e = utcnow().isoformat(), idx.events[eid]
        rows = winamax_full.parse_match(winamax_full.merge(objs), w["id"], e["home"], e["away"], (w["home"], w["away"]), unknown)
        db.kv_set(con, f"wx_full:{eid}", at)
        if not rows:
            rep["pages sans cote comprise"] = rep.get("pages sans cote comprise", 0) + 1
            rep.setdefault("structure reçue", winamax_full.describe(objs))
            continue
        store(eid, rows, at)
        rep["matchs lus"] += 1
        rep["cotes"] += len(rows)
        name = LEAGUES.get(e["league"], {}).get("name", e["league"])
        rep.setdefault("par compétition", {})
        rep["par compétition"][name] = rep["par compétition"].get(name, 0) + 1
    if unknown:
        rep["paris non compris"] = dict(unknown.most_common(20))
    con.execute("DELETE FROM kv WHERE key LIKE 'wx_full:%' AND value < ?", (json.dumps((now - timedelta(days=3)).isoformat()),))
    con.commit()
    rep["en attente"] = max(0, len(cands) - WX_PAGES_PASS)
    return rep


def direct_moves(con, idx: EventIndex, got: dict) -> tuple[list[Quote], dict[str, str]]:
    """Rattache les relevés directs aux matchs déjà connus et repère les cotes qui ont bougé.

    La cote de comparaison est celle du dernier relevé commun aux 4 bookmakers : on mesure le mouvement depuis la
    dernière fois que Pinnacle a été lu. Renvoie les cotes et {match dont une cote a bougé: compétition}."""
    quotes, moved, now = [], {}, utcnow()
    for (book, lg), evs in got.items():
        synced = max((db.kv_get(con, f"c_last:{s}:{lg}") or "" for s in ("ps", "oa")), default="")
        for ev in evs:
            eid = idx.resolve(ev, lg, create=lg in UNIBET_ONLY or lg in CUPS)     # coupe : match créé sans attendre PulseScore
            if eid is None or idx.events[eid]["start"] <= now:
                continue
            o, at = ev["odds"], now.isoformat()
            old = con.execute("SELECT * FROM c_direct WHERE event=? AND book=?", (eid, book)).fetchone()
            base, base_at = o, at
            if old is None:         # premier relevé direct du match : on part de la cote déjà en base
                st = {r["outcome"]: r["odds"] for r in db.rows(
                    con, "SELECT outcome, odds FROM c_quotes WHERE event=? AND book=? AND market='MATCH_RESULT'"
                         " AND period='FULL_TIME'", (eid, book))}
                if len(st) == 3:
                    base = (st["HOME"], st["DRAW"], st["AWAY"])
            elif old["base_at"] >= synced:
                base, base_at = (old["b1"], old["bx"], old["b2"]), old["base_at"]
            if max(abs(1 / a - 1 / b) for a, b in zip(o, base)) >= DIRECT_MOVE:
                moved[eid] = lg
            con.execute("INSERT OR REPLACE INTO c_direct VALUES(?,?,?,?,?,?,?,?,?,?,?)", (eid, book, lg, *o, at, *base, base_at))
            for k, lab, price in zip(("HOME", "DRAW", "AWAY"), ("1 (domicile)", "Nul", "2 (extérieur)"), o):
                quotes.append(Quote(eid, book, "MATCH_RESULT", "FULL_TIME", "", k, f"Résultat : {lab}", price, at))
    con.execute("DELETE FROM c_direct WHERE event NOT IN (SELECT id FROM c_events WHERE start > ?)", (now.isoformat(),))
    con.commit()
    return quotes, moved


def fetch_boosts(con, live: dict | None = None) -> tuple[list[dict], dict]:
    """Cotes boostées publiées. `live` : bookmakers suivis en direct (veille.py). Pour les autres : Unibet sur son site et
    Winamax sur Coteur.com, toutes les 30 min en journée."""
    live = live or {}
    now, rep, out = utcnow(), {}, []
    every = 28 if 7 <= datetime.now(_paris()).hour < 23 else 100
    got = {}
    for src, env, fn in (("unibet", "BOOST_UNIBET", boost_pages.unibet), ("coteur", "BOOST_COTEUR", boost_pages.coteur)):
        last, stop = db.kv_get(con, f"c_last:boost-{src}"), db.kv_get(con, f"direct_pause:boost-{src}") or {}
        if not _on(env) or (src == "unibet" and "unibet-fr" in live) or (last and (now - datetime.fromisoformat(last)).total_seconds() / 60 < every):
            continue
        if stop.get("until", "") > now.isoformat():
            rep[src] = f"en pause ({stop.get('why')})"
            continue
        db.kv_set(con, f"c_last:boost-{src}", now.isoformat())
        try:
            got[src] = fn()
            rep[src] = f"{len(got[src])} boosts"
        except direct.Refused as e:
            db.kv_set(con, f"direct_pause:boost-{src}", {"until": (now + timedelta(hours=DIRECT_PAUSE_H)).isoformat(), "why": str(e)})
            rep[src] = f"{e} : pause de {DIRECT_PAUSE_H} h"
        except Exception as e:
            log.warning("Boosts %s : %s", src, type(e).__name__)
            rep[src] = f"erreur {type(e).__name__}"
    out = list(got.get("unibet", [])) + [b for rows in live.values() for b in rows]
    # Coteur reprend aussi Unibet, avec un texte un peu différent : seulement si le site d'Unibet n'a rien donné
    direct_ok = "unibet" in got or "unibet-fr" in live or (_on("BOOST_UNIBET") and not (db.kv_get(con, "direct_pause:boost-unibet") or {}).get("until", "") > now.isoformat())
    for b in got.get("coteur", []):
        if b["book"] in live:               # suivi en direct : Coteur n'apporte plus que la mise maximale
            if b["max"]:
                con.execute("UPDATE c_boosts SET max_stake=COALESCE(max_stake, ?) WHERE book=? AND title=? AND text=?", (b["max"], b["book"], b["title"], b["text"]))
        elif b["book"] != "unibet-fr" or not direct_ok:
            out.append(b)
    con.commit()
    return out, rep


def playable_boosts(con, now: datetime) -> list[dict]:
    """Cotes boostées qui vont dans « À jouer » et sont notifiées : toutes celles jugées à jouer, même pour une mise sous
    1 % (demande de l'utilisateur), dans le plafond de 10 % de bankroll par jour. Les déjà notifiées y restent."""
    day0 = datetime.now(_paris()).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    used = sum(r["stake_pct"] or 0 for t in ("c_picks WHERE notified=1 AND created_at", "c_boosts WHERE notified=1 AND first_at")
               for r in db.rows(con, f"SELECT stake_pct FROM {t} >= ?", (day0,)))
    good = [r for r in boosts.active(con, now) if r["verdict"] == "jouer" and r["start"]
            and (not boosts.NEEDS_MATCH or (r["legs"] or "[]") != "[]")]     # seulement si le résultat pourra être vérifié
    out = [r for r in good if r["notified"]]
    for r in sorted((r for r in good if not r["notified"]), key=lambda r: -r["stake_pct"]):
        if used + r["stake_pct"] <= 0.10:
            used += r["stake_pct"]
            out.append(r)
    return out


def notify_boosts(con, play: list[dict]) -> int:
    """Une seule notification par cote boostée à jouer."""
    n = 0
    for r in play:
        if r["notified"]:
            continue
        start, book = datetime.fromisoformat(r["start"]).replace(tzinfo=timezone.utc).astimezone(_paris()), boosts.NAMES.get(r["book"], r["book"])
        body = [f"{r['title']} ({start:%d/%m %H:%M})", f"Pari : {r['text']}",
                f"Cote boostée {book} : {_fr(r['odds'])} (ne pas jouer sous {_fr(1.02 / r['prob_low'])})",
                f"Mise : {_fr(r['stake_pct'] * 100, 1)} % de ta bankroll" + (f", {r['max_stake']} € au plus" if r["max_stake"] else ""),
                f"Chance de gagner {_fr(r['prob'] * 100, 0)} % · avantage {_fr(r['value'] * 100, 1)} %"]
        if notify(f"À jouer sur {book} : cote boostée, {_fr(r['stake_pct'] * 100, 1)} % de ta bankroll", "\n".join(body), con=con, tag=f"boost|{r['id']}",
                  kind="boost", book=r["book"], stake=r["stake_pct"]):
            con.execute("UPDATE c_boosts SET notified=1, sent_at=?, sent_odds=?, sent_stake=? WHERE id=?", (utcnow().isoformat(), r["odds"], r["stake_pct"], r["id"]))
            n += 1
    con.commit()
    return n


GONE_S = 45          # un boost qui disparaît un instant (page rechargée) n'est pas un boost retiré


def notify_drops(con, now: datetime) -> int:
    """Un boost notifié vient d'être baissé sous sa limite, ou retiré : on prévient une fois, en remplaçant la première notification."""
    n = 0
    for r in db.rows(con, "SELECT * FROM c_boosts WHERE notified=1 AND dropped=0 AND sent_odds IS NOT NULL AND start > ? AND sent_at > ?",
                     ((now + timedelta(minutes=5)).isoformat(), (now - timedelta(hours=12)).isoformat())):
        cut = r["odds"] < r["sent_odds"] - 0.005 and r["verdict"] != "jouer"
        gone = bool(r["gone_at"]) and datetime.fromisoformat(r["gone_at"]) <= now - timedelta(seconds=GONE_S)
        if not (cut or gone):
            continue
        book = boosts.NAMES.get(r["book"], r["book"])
        body = f"{r['title']} : {r['text']}\n" + (f"La cote {book} est passée de {_fr(r['sent_odds'])} à {_fr(r['odds'])} : elle ne vaut plus la mise." if cut
                                                 else f"{book} a retiré cette cote boostée ({_fr(r['sent_odds'])}).")
        con.execute("UPDATE c_boosts SET dropped=1 WHERE id=?", (r["id"],))
        n += bool(notify(f"Trop tard : boost {book} {'baissé' if cut else 'retiré'}", body + "\nSi tu l'as déjà joué, ton pari garde sa cote.", con=con, tag=f"boost|{r['id']}", kind="baisse", book=r["book"], stake=r["sent_stake"]))
    con.commit()
    return n


LIVE: dict = {}         # chances du dernier passage, gardées en mémoire pour juger un boost à la seconde où il paraît


def judge_boosts(con, found: list[dict], complete: set) -> tuple[list[dict], dict, int]:
    """Juge les boosts, notifie les bons. Renvoie (liste pour la page, comptes, notifications envoyées)."""
    n = boosts.update(con, found, LIVE["events"], LIVE["quotes"], LIVE["mps"], LIVE["imps"], utcnow(), complete, LIVE.get("pstats"))
    sent = notify_boosts(con, play := playable_boosts(con, utcnow()))
    notify_drops(con, utcnow())
    return boosts.export(con, utcnow(), {r["id"] for r in play}), n, sent


def quick_boosts(out: Path, live: dict) -> bool:
    """Entre deux passages : des boosts ont paru, changé ou disparu. Vrai si « À jouer » change (le site est alors à republier)."""
    if not LIVE or not (out / "data.json").exists():
        return False
    settings.db_path = str(out / "state.db")
    con = db.connect()
    try:
        rows, _, sent = judge_boosts(con, [b for r in live.values() for b in r], set(live))
        data = json.loads((out / "data.json").read_text())
        key = lambda l: {(b["book"], b["title"], b["text"], b["odds"]) for b in l if b.get("play")}
        moved = key(rows) != key(data.get("boosts", []))
        data.update(boosts=rows, boosts_bilan=boosts.summary(con), generated_at=utcnow().isoformat() + "Z")
        tmp = out / "data.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")))
        tmp.replace(out / "data.json")
        con.commit()
        return moved or sent > 0
    finally:
        con.close()


QUICK_MIN, QUICK_S = 120, 180        # veille d'avant-match : matchs à moins de 2 h, bourse relue toutes les 3 minutes


def playable(res: dict) -> list:
    """Les paris de « À jouer » : mise suffisante, résultat vérifiable, hors cotes boostées (onglet Cotes boostées)."""
    return [b for b in res["play"] if b.stake_pct >= PLAY_MIN_STAKE and getattr(b, "market", "") not in learning.UNSETTLEABLE
            and learning.verifiable(b.market, b.period, b.league) and not getattr(b, "boost", False)]


def quick_market(out: Path) -> bool:
    """Entre deux passages, pour les matchs à moins de 2 h : la bourse est relue, et si le marché vient de bouger (composition,
    blessure), les pages d'Unibet et de Winamax aussi. C'est là qu'un bookmaker en retard paie trop, quelques minutes seulement :
    un nouveau pari à jouer est notifié tout de suite. Vrai si la page est à republier."""
    if not LIVE or not _on("BOURSE") or not (out / "data.json").exists():
        return False
    now = utcnow()
    soon = {k: e for k, e in LIVE["events"].items() if now + timedelta(minutes=4) < e["start"] <= now + timedelta(minutes=QUICK_MIN)}
    if not soon:
        return False
    settings.db_path = str(out / "state.db")
    con = db.connect()
    try:
        if not bourse.refresh(con, soon, now, only=set(soon)).get("matchs"):
            return False
        idx, near = load_index(con), EventIndex()
        near.events = {k: e for k, e in idx.events.items() if k in soon}
        market = Market(con, near, now)
        if not market.moved:
            return False
        read = fetch_unibet_full(con, near, now, market).get("matchs lus", 0)
        rep = fetch_winamax_full(con, near, now, market)
        read += rep.get("matchs lus", 0) + rep.get("matchs cotés (page football)", 0)
        log.info("Marché en mouvement sur %d match(s) proche(s), %d page(s) relue(s)", len(market.moved), read)
        if not read:
            return False
        # calcul sur tous les matchs : repérer un pari défini autrement chez un bookmaker demande de le comparer sur plusieurs matchs
        res = compute(con, idx, learning.Learner(db.kv_get(con, "c_learning")))
        _, _, LIVE["quotes"], LIVE["imps"] = res["_om"]
        play = [b for b in playable(res) if b.event in soon]
        learning.record(con, res["stats"] + res["errors"], play, now)
        sent = record_picks(con, play)
        data = json.loads((out / "data.json").read_text())
        old = [b for b in data.get("play", []) if b.get("event") in soon]
        new = [b.to_dict() for b in play]
        key = lambda L: {(b["event"], b["label"], b["book"], b["odds"]) for b in L}
        if key(old) == key(new) and not sent:
            return False
        data.update(play=([b for b in data.get("play", []) if b.get("event") not in soon] + new)[:15], generated_at=utcnow().isoformat() + "Z",
                    notifs=recent_notifs(con, utcnow()))
        tmp = out / "data.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")))
        tmp.replace(out / "data.json")
        return True
    finally:
        con.commit()
        con.close()


def leagues_to_resync(idx: EventIndex, moved: dict[str, str]) -> set[str]:
    """Compétitions dont un match proche a vu sa cote bouger : un crédit The Odds API y est utile tout de suite."""
    end = utcnow() + timedelta(hours=DIRECT_HORIZON_H)
    return {lg for eid, lg in moved.items() if idx.events[eid]["start"] <= end}


def store_direct(con, quotes: list[Quote], moved: dict[str, str], synced: set[str], live: set[str] = frozenset()) -> int:
    """Enregistre les cotes directes comparables à un juste prix récent : match suivi par la bourse (`live`), ou prix Pinnacle de
    moins d'1 h.

    Comparer une cote fraîche à un vieux prix Pinnacle créerait de faux avantages, et de fausses notifications, dès que
    le marché bouge. Si la cote a bougé et que les 4 bookmakers n'ont pas été relus pendant ce passage, elle ne sert
    qu'à détecter le mouvement."""
    limit = (utcnow() - timedelta(hours=DIRECT_SHARP_H)).isoformat()
    sharp = {r["event"]: r["t"] for r in db.rows(con, "SELECT event, MIN(fetched_at) t FROM c_quotes WHERE book=? AND market='MATCH_RESULT'"
                                                    " AND period='FULL_TIME' GROUP BY event", (SHARP_BOOK,))}
    ok = {eid for eid, t in sharp.items() if t >= limit}
    ok -= {eid for eid, lg in moved.items() if lg not in synced}
    ok |= {q.event for q in quotes if q.event not in sharp}     # aucun prix Pinnacle : rien de périmé à comparer
    ok |= set(live)                                             # juste prix connu en temps réel
    keep = [q for q in quotes if q.event in ok]
    con.executemany("INSERT OR REPLACE INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)",
                    [(q.event, q.book, q.market, q.period, q.line, q.outcome, q.label, q.odds, q.fetched_at) for q in keep])
    con.commit()
    return len(keep) // 3


# ------------------------------------------------------------------ calcul, notifications, bilan
def matrices(con, idx: EventIndex, events: dict) -> dict:
    """Probabilités du modèle par match : OddsMaker quand il connaît les deux équipes, sinon Dixon-Coles."""
    try:
        out = om.match_probs(con, events)
    except Exception:
        log.exception("OddsMaker indisponible, retour au modèle de buts")
        out = {}
    try:                     # coupes d'Europe : modèle Elo (ClubElo), clubs de championnats différents
        out.update({k: v for k, v in elo.match_probs(con, {i: e for i, e in events.items() if i not in out}).items()})
    except Exception:
        log.exception("Modèle Elo indisponible")
    for eid, e in events.items():
        if eid in out:
            continue
        m = pipeline.get_model(con, e["league"])
        if m is None:
            continue
        h, a = match_team(e["home"], m.teams), match_team(e["away"], m.teams)
        if h and a:
            out[eid] = m.score_matrix(h, a)
    return out


def implied_models(con, quotes: list) -> dict:
    """Distribution des scores implicite au prix de référence de chaque match (implied.py), mise en cache tant que ces prix
    ne changent pas. Avec la bourse, ils changent à chaque passage : l'ajustement repart alors du précédent."""
    from . import implied
    con.execute("CREATE TABLE IF NOT EXISTS c_implied (event TEXT PRIMARY KEY, stamp TEXT, params TEXT, err REAL)")
    ps = defaultdict(list)
    for q in quotes:
        if q.book == "ps3838":
            ps[q.event].append(q)
    cache = {r["event"]: r for r in db.rows(con, "SELECT * FROM c_implied")}
    out = {}
    for ev, qs in ps.items():
        stamp = max(q.fetched_at for q in qs) + f"|{len(qs)}"
        c = cache.get(ev)
        if c and c["stamp"] == stamp:
            if c["params"]:
                out[ev] = implied.build(json.loads(c["params"]))
                out[ev].fit_error = c["err"] or 0.0
            continue
        sharp = {sel[1:]: v["ps3838"] for sel, v in board_engine.no_vig(bourse.tight(qs)).items() if "ps3838" in v}
        start = json.loads(c["params"]) if c and c["params"] else None
        imp = implied.fit(sharp, start)
        if start and (imp is None or imp.fit_error > 0.01):          # le prix a beaucoup changé : on repart aussi de zéro
            other = implied.fit(sharp)
            imp = min((x for x in (imp, other) if x), key=lambda x: x.fit_error, default=None)
        con.execute("INSERT OR REPLACE INTO c_implied VALUES(?,?,?,?)",
                    (ev, stamp, json.dumps(imp.params) if imp else None, imp.fit_error if imp else None))
        if imp:
            out[ev] = imp
    for q in quotes:                      # prix de la bourse, en temps réel : plus précis qu'un relevé Pinnacle de quelques heures
        if q.book == "ps3838" and q.err and q.event in out:
            out[q.event].live = True
    con.execute("DELETE FROM c_implied WHERE event NOT IN (SELECT DISTINCT event FROM c_quotes)")
    con.commit()
    return out


def record_open(con, quotes: list) -> dict:
    """Première cote vue de chaque pari chez chaque bookmaker, et première probabilité Pinnacle sans marge
    (principe 6 : mouvement des cotes de l'ouverture au coup d'envoi). Renvoie {pari: {bookmaker: cote, "pin": p}}."""
    con.execute("CREATE TABLE IF NOT EXISTS c_open (event TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT,"
                " book TEXT, odds REAL, p REAL, at TEXT, PRIMARY KEY (event, market, period, line, outcome, book))")
    rows = [(q.event, q.market, q.period, q.line, q.outcome, q.book, q.odds, None, q.fetched_at) for q in quotes]
    ps = [q for q in quotes if q.book == board_engine.SHARP]
    at = {q.event: q.fetched_at for q in ps}
    rows += [(*sel, "pin", None, b[board_engine.SHARP], at.get(sel[0], "")) for sel, b in board_engine.no_vig(ps).items()
             if board_engine.SHARP in b]
    con.executemany("INSERT OR IGNORE INTO c_open VALUES(?,?,?,?,?,?,?,?,?)", rows)
    con.execute("DELETE FROM c_open WHERE event NOT IN (SELECT id FROM c_events)")
    out = defaultdict(dict)
    evs = {q.event for q in quotes}
    for r in db.rows(con, "SELECT * FROM c_open"):
        if r["event"] in evs:
            out[(r["event"], r["market"], r["period"], r["line"], r["outcome"])][r["book"]] = \
                r["p"] if r["book"] == "pin" else r["odds"]
    con.commit()
    return out


def compute(con, idx: EventIndex, learner: "learning.Learner | None" = None) -> dict:
    now = utcnow()
    events = {k: v for k, v in idx.events.items() if v["start"] > now}
    quotes = [Quote(r["event"], r["book"], r["market"], r["period"], r["line"], r["outcome"], r["label"], r["odds"],
                    r["fetched_at"]) for r in db.rows(con, "SELECT * FROM c_quotes")
              if r["event"] in events]
    exchange = bourse.load(con, now)
    quotes = bourse.blend(quotes, exchange)         # « Pinnacle » devient le juste prix du moment : bourse et Pinnacle réunis
    cfg = {"min_value": float(os.environ.get("MIN_VALUE", 0.03)), "kelly": float(os.environ.get("KELLY", 0.25)),
           "max_stake": float(os.environ.get("MAX_STAKE", 0.025)), "max_day": float(os.environ.get("MAX_DAY", 0.10)),
           "learner": learner}
    # paris déjà conseillés aujourd'hui (heure de Paris) : le plafond de 10 % par jour vaut sur la journée entière
    day0 = datetime.now(_paris()).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    done = db.rows(con, "SELECT event, label, stake_pct FROM c_picks WHERE notified=1 AND created_at >= ? AND stake_pct >= ?",
                   (day0.replace(tzinfo=None).isoformat(), PLAY_MIN_STAKE))
    cfg["day_used"] = sum(r["stake_pct"] or 0 for r in done)
    cfg["already"] = {(r["event"], r["label"]) for r in db.rows(
        con, "SELECT event, label FROM c_picks WHERE notified=1 AND start > ?", (utcnow().isoformat(),))}
    if learner is not None:
        cfg.update({k: v for k, v in learner.weights.items() if k.startswith("w_")})
    cfg["implied"] = implied_models(con, quotes)
    try:
        cfg["open"] = record_open(con, quotes)
    except Exception:
        log.exception("Cotes d'ouverture indisponibles")
    quotes = bourse.fresh(quotes, exchange)         # cotes lues avant un mouvement du marché : ignorées jusqu'à leur relecture
    cfg["om"] = om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS)
    mps = matrices(con, idx, events)
    # le modèle Elo (coupes d'Europe) sert aux onglets Stats, Nos cotes et Boosts, pas aux paris jugés sur Pinnacle :
    # moins précis que le marché (log loss 1N2 1,00 contre 0,97) et non validé sur les buts et les scores
    res = board_engine.evaluate(quotes, events, {k: v for k, v in mps.items() if not hasattr(v, "elo")}, now, cfg)
    res["_om"] = (events, {k: v for k, v in mps.items() if hasattr(v, "prob")}, quotes, cfg["implied"])
    res["_mps"] = mps
    return res


def notify(title: str, body: str, priority: str = "high", con=None, tag: str | None = None, kind: str = "info",
           book: str | None = None, stake: float | None = None) -> bool:
    """Notification de l'application ValueBet sur les appareils abonnés ; ntfy en secours s'il n'y en a aucun.
    Chaque notification envoyée est gardée (`c_notifs`) et relisible dans « À jouer » : une notification touchée disparaît
    du téléphone, et le site n'a le nouveau pari qu'une à deux minutes plus tard (publication en fin de passage)."""
    sent = False
    if con is not None and push.count(con):
        site = os.environ.get("SITE_URL")
        page = "#boost" if kind in ("boost", "baisse") else "#play"
        sent = bool(push.send(con, title, body, url=(site + page) if site else None, tag=tag, kind=kind, book=book, stake=stake))
    url = os.environ.get("NTFY_URL")
    if not sent and url:
        try:
            requests.post(url, data=body.encode("utf-8"), timeout=20,
                          params={"title": title, "priority": priority, "tags": "soccer",
                                  **({"click": os.environ["SITE_URL"]} if os.environ.get("SITE_URL") else {})})
            sent = True
        except Exception:
            pass
    if sent and con is not None and kind != "test":
        try:
            con.execute("CREATE TABLE IF NOT EXISTS c_notifs (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, title TEXT, body TEXT, kind TEXT, tag TEXT)")
            con.execute("INSERT INTO c_notifs(at, title, body, kind, tag) VALUES(?,?,?,?,?)", (utcnow().isoformat(), title, body, kind, tag))
            con.execute("DELETE FROM c_notifs WHERE at < ?", ((utcnow() - timedelta(days=7)).isoformat(),))
            con.commit()
        except Exception:
            log.exception("Historique des notifications")
    return sent


def recent_notifs(con, now: datetime, hours: int = 48, n: int = 30) -> list[dict]:
    """Notifications envoyées ces dernières heures, la plus récente d'abord (relisibles sur le site)."""
    try:
        return db.rows(con, "SELECT at, title, body, kind FROM c_notifs WHERE at >= ? ORDER BY id DESC LIMIT ?",
                       ((now - timedelta(hours=hours)).isoformat(), n))
    except Exception:
        return []


def _fr(x: float, d: int = 2) -> str:
    return f"{x:.{d}f}".replace(".", ",")


def record_picks(con, play: list) -> int:
    """Enregistre les nouveaux paris à jouer et envoie une notification pour chacun (une seule fois)."""
    sent = 0
    bankroll = float(os.environ.get("BANKROLL", 0) or 0)
    for b in play:
        if db.rows(con, "SELECT 1 FROM c_picks WHERE event=? AND label=? AND book<>?", (b.event, b.label, b.book)):
            continue            # déjà conseillé chez un autre bookmaker : pas de deuxième notification pour le même pari
        cur = con.execute("INSERT OR IGNORE INTO c_picks(created_at, event, match, league, start, market, label, book, odds,"
                          " prob, value, stake_pct, confidence, boost, kind, period, line, outcome)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (utcnow().isoformat(), b.event, b.match, b.league, b.start, b.market, b.label, b.book, b.odds,
                           b.prob, b.value, b.stake_pct, b.confidence, int(b.boost), b.kind, b.period, b.line, b.outcome))
        if cur.rowcount == 0:
            continue
        start = datetime.fromisoformat(b.start).replace(tzinfo=timezone.utc).astimezone(_paris())
        jours = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
        book = board_engine.NAMES.get(b.book, b.book)
        min_odds = 1.03 / b.prob
        lines = [f"{b.match} ({LEAGUES.get(b.league, {}).get('name', b.league)}, {jours[start.weekday()]} {start:%d/%m %H:%M})",
                 f"Pari : {b.label}",
                 f"Cote {book} : {_fr(b.odds)}, relevée à {datetime.fromisoformat(b.fetched_at).replace(tzinfo=timezone.utc).astimezone(_paris()):%H:%M}"
                 f" (ne pas jouer sous {_fr(min_odds)})",
                 f"Mise : {_fr(b.stake_pct * 100, 1)} % de ta bankroll" + (f", soit {_fr(b.stake_pct * bankroll)} €" if bankroll else ""),
                 f"Chance de gagner {_fr(b.prob * 100, 0)} % · avantage {_fr(b.value * 100, 1)} % · fiabilité {b.confidence}"]
        if b.boost:
            lines.append(f"Cote {_fr(b.above_market * 100, 0)} % au-dessus des autres bookmakers : cote boostée ou erreur")
        if b.others:
            lines.append("Ailleurs : " + " · ".join(f"{board_engine.NAMES.get(k, k)} {_fr(v)}" for k, v in
                                                    sorted(b.others.items(), key=lambda kv: -kv[1])))
        if notify(f"À jouer sur {book} : {_fr(b.stake_pct * 100, 1)} % de ta bankroll", "\n".join(lines), con=con,
                  tag=f"{b.event}|{b.label}|{b.book}"[:60], kind="pari", book=b.book, stake=b.stake_pct):
            con.execute("UPDATE c_picks SET notified=1 WHERE event=? AND label=? AND book=?", (b.event, b.label, b.book))
            sent += 1
    con.commit()
    return sent


def _paris():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Paris")
    except Exception:
        return timezone(timedelta(hours=1))


def final_scores(con, events: set[str]) -> dict:
    """Score final et score à la mi-temps des matchs terminés : {event: (fh, fa, hh, ha)}. Sources, dans l'ordre :
    football-data.org, ESPN, football-data.co.uk, The Odds API."""
    from .sources import football_data
    out, frames = {}, {}
    old = (utcnow() - timedelta(days=15)).strftime("%Y%m%d")
    for r in db.rows(con, "SELECT key FROM kv WHERE key LIKE 'espn:%'"):
        if r["key"].rsplit(":", 1)[-1] < old:
            con.execute("DELETE FROM kv WHERE key=?", (r["key"],))
    for eid in events:
        e = db.rows(con, "SELECT * FROM c_events WHERE id=?", (eid,))
        if not e:
            continue
        e = e[0]
        sc = _fdo_score(con, e)
        if sc:
            out[eid] = sc
            continue
        sc = _espn_score(con, e)          # toutes nos compétitions, mi-temps comprise, quelques minutes après le match
        if sc:
            out[eid] = sc
            continue
        code = LEAGUES.get(e["league"], {}).get("fd")
        if not code:
            sc = _oa_score(con, e)
            if sc:
                out[eid] = sc
            continue
        if code not in frames:
            try:
                df = football_data.load(code)
                frames[code] = df[df["date"] >= datetime.now() - timedelta(days=40)] if not df.empty else None
            except Exception:
                frames[code] = None
        df = frames[code]
        day = datetime.fromisoformat(e["start"]).date()
        for _, r in (df.iterrows() if df is not None and not df.empty else []):
            if abs((r["date"].date() - day).days) <= 1 and same_team(str(r["home"]), e["home"]) \
                    and same_team(str(r["away"]), e["away"]):
                try:
                    hh = int(r["HTHG"]) if "HTHG" in r and r["HTHG"] == r["HTHG"] else None
                    ha = int(r["HTAG"]) if "HTAG" in r and r["HTAG"] == r["HTAG"] else None
                    out[eid] = (int(r["hg"]), int(r["ag"]), hh, ha)
                except (TypeError, ValueError):
                    pass
                break
        # football-data.co.uk n'est mis à jour que deux fois par semaine (Ligue 2 et matchs du dimanche soir restaient « en
        # attente » plusieurs jours) : score final de secours par The Odds API, au plus toutes les 12 h par compétition,
        # tant qu'il reste des crédits (la mi-temps attend le fichier)
        started = utcnow() - datetime.fromisoformat(e["start"])
        if eid not in out and timedelta(hours=3) < started < timedelta(days=3) and (db.kv_get(con, "oddsapi_remaining") or 0) > 150:
            sc = _oa_score(con, e, every_h=12)
            if sc:
                out[eid] = sc
    return out


FDO_RESULTS = {"soccer_epl": "PL", "soccer_spain_la_liga": "PD", "soccer_italy_serie_a": "SA", "soccer_france_ligue_one": "FL1",
               "soccer_uefa_champs_league": "CL", "soccer_germany_bundesliga": "BL1", "soccer_netherlands_eredivisie": "DED",
               "soccer_portugal_primeira_liga": "PPL", "soccer_efl_champ": "ELC"}
_FDO_CALLS = []


def _fdo_score(con, e) -> tuple | None:
    """Score final et mi-temps par football-data.org (gratuit, avec clé), disponible le soir même, au lieu d'attendre le
    fichier football-data.co.uk (1 à 3 jours). Relu au plus toutes les 30 min par compétition ; 10 requêtes par minute permises."""
    comp, key = FDO_RESULTS.get(e["league"]), (os.environ.get("FOOTBALL_DATA_KEY") or "").strip()
    if not comp or not key:
        return None
    k = f"fdo_res:{comp}"
    cache = db.kv_get(con, k) or {}
    start = datetime.fromisoformat(e["start"])
    if cache.get("at", "") < (utcnow() - timedelta(minutes=30)).isoformat() and start > utcnow() - timedelta(days=12):
        try:
            if _FDO_CALLS and time.time() - _FDO_CALLS[-1] < 7:
                time.sleep(7 - (time.time() - _FDO_CALLS[-1]))
            _FDO_CALLS.append(time.time())
            r = requests.get(f"https://api.football-data.org/v4/competitions/{comp}/matches", timeout=30, headers={"X-Auth-Token": key},
                             params={"status": "FINISHED", "dateFrom": (utcnow() - timedelta(days=12)).date().isoformat(), "dateTo": utcnow().date().isoformat()})
            if r.status_code == 200:
                games = []
                for m in r.json().get("matches", []):
                    sc = m.get("score") or {}
                    ft, ht = sc.get("regularTime") or sc.get("fullTime") or {}, sc.get("halfTime") or {}
                    if ft.get("home") is not None:
                        games.append({"h": m["homeTeam"].get("name") or "", "a": m["awayTeam"].get("name") or "", "t": m["utcDate"],
                                      "s": [ft["home"], ft["away"], ht.get("home"), ht.get("away")]})
                old = {(g["h"], g["t"]): g for g in cache.get("games", [])}
                old.update({(g["h"], g["t"]): g for g in games})
                cache = {"at": utcnow().isoformat(), "games": sorted(old.values(), key=lambda g: g["t"])[-300:]}
            else:
                cache = {**cache, "at": utcnow().isoformat()}
            db.kv_set(con, k, cache)
        except Exception:
            log.exception("Résultats football-data.org indisponibles")
    for g in cache.get("games", []):
        t = datetime.fromisoformat(g["t"].replace("Z", "+00:00")).replace(tzinfo=None)
        if abs((t - start).total_seconds()) < 36 * 3600 and same_team(g["h"], e["home"]) and same_team(g["a"], e["away"]):
            return tuple(g["s"])
    return None


def _espn_score(con, e) -> tuple | None:
    """Score à 90 minutes et à la mi-temps par ESPN (`sources/espn.py`), relu au plus toutes les 20 min par compétition et
    par jour tant que le match date de moins de 12 jours. Score de mi-temps inconnu : (fh, fa, None, None)."""
    from .sources import espn
    slug = espn.SLUGS.get(e["league"])
    if not slug:
        return None
    start = datetime.fromisoformat(e["start"])
    if not timedelta(hours=1, minutes=45) < utcnow() - start < timedelta(days=12):
        return None
    for day in dict.fromkeys((espn.day_param(start), start.strftime("%Y%m%d"))):
        k = f"espn:{slug}:{day}"
        cache = db.kv_get(con, k) or {}
        if cache.get("at", "") < (utcnow() - timedelta(minutes=20)).isoformat() and not cache.get("final"):
            try:
                r = requests.get(espn.URL.format(slug=slug), params={"dates": day}, timeout=20, headers=direct.UA)
                if r.status_code == 200:
                    games = espn.parse(r.json())
                    # page figée : tous ses matchs finis depuis plus de 6 h, elle n'est plus relue
                    final = bool(games) and all(g["done"] or g["void"] for g in games) and all(
                        utcnow() - _utc(g["t"]) > timedelta(hours=6) for g in games if g["t"])
                    cache = {"at": utcnow().isoformat(), "games": games, "final": final}
                else:
                    cache = {**cache, "at": utcnow().isoformat()}
                db.kv_set(con, k, cache)
            except Exception:
                log.exception("Résultats ESPN indisponibles")
        for g in cache.get("games", []):
            try:
                near = abs((_utc(g["t"]) - start).total_seconds()) <= 3 * 3600
            except (TypeError, ValueError):
                continue
            if near and g.get("s") and same_team(g["h"], e["home"]) and same_team(g["a"], e["away"]):
                return tuple(g["s"])
    return None


def _oa_score(con, e, every_h: int = 6) -> tuple | None:
    """Score final d'un match sans fichier football-data (Ligue des champions) : endpoint « scores » de The Odds API
    (2 crédits, 3 derniers jours), interrogé au plus une fois toutes les 6 h par compétition."""
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        return None
    lg = e["league"]
    cache = db.kv_get(con, f"oa_scores:{lg}") or {}
    if cache.get("at", "") < (utcnow() - timedelta(hours=every_h)).isoformat():
        try:
            r = requests.get(f"https://api.the-odds-api.com/v4/sports/{lg}/scores", timeout=30,
                             params={"apiKey": key, "daysFrom": 3, "dateFormat": "iso"})
            if r.status_code == 200:
                if r.headers.get("x-requests-remaining"):
                    db.kv_set(con, "oddsapi_remaining", int(float(r.headers["x-requests-remaining"])))
                games = [{"home": g["home_team"], "away": g["away_team"], "t": g["commence_time"], "u": g.get("last_update"),
                          "s": {x["name"]: x["score"] for x in (g.get("scores") or [])}}
                         for g in r.json() if g.get("completed") and g.get("scores")]
                old = {(g["home"], g["t"]): g for g in cache.get("games", [])}
                old.update({(g["home"], g["t"]): g for g in games})
                cache = {"at": utcnow().isoformat(), "games": list(old.values())[-200:]}
                db.kv_set(con, f"oa_scores:{lg}", cache)
        except Exception:
            log.exception("Scores The Odds API indisponibles")
    start = datetime.fromisoformat(e["start"])
    for g in cache.get("games", []):
        if abs((_utc(g["t"]) - start).total_seconds()) <= 3 * 3600 and same_team(g["home"], e["home"]) \
                and same_team(g["away"], e["away"]):
            if lg in KNOCKOUT_NO_REG and not regulation_only(g):
                return None         # prolongation possible : le score à 90 minutes n'est pas sûr, pari laissé en attente
            try:
                return int(g["s"][g["home"]]), int(g["s"][g["away"]]), None, None
            except (KeyError, TypeError, ValueError):
                return None
    return None


def regulation_only(g: dict) -> bool:
    """Score d'un match à élimination directe sûrement acquis dans le temps réglementaire : sa dernière mise à jour est
    arrivée moins de 2 h 05 après le coup d'envoi (fin du temps réglementaire vers 1 h 55 ; une prolongation commence vers
    2 h). Que The Odds API compte ou non la prolongation, un score figé avant cette heure est celui des 90 minutes : s'il
    y a eu prolongation sans but, il est identique ; un but ou une séance de tirs au but après 2 h 05 le rend « pas sûr »."""
    try:
        return (_utc(g["u"]) - _utc(g["t"])).total_seconds() <= REG_MAX_MIN * 60
    except (KeyError, TypeError, ValueError):
        return False


def reopen_unverified(con, now: datetime) -> int:
    """Une fois, le 14 décembre : remet en attente les paris des 10 derniers jours classés « non vérifiables » à tort
    (handicaps et écarts de buts sans score de mi-temps, mi-temps pas encore publiée). Les paris sur des matchs hors
    championnat (`membres.purge`) le restent : leur résultat est introuvable."""
    since, n = (now - timedelta(days=10)).isoformat(), 0
    n += con.execute("UPDATE c_statpicks SET settled_at=NULL WHERE result IS NULL AND settled_at IS NOT NULL AND start >= ?", (since,)).rowcount
    cache = {}
    for p in db.rows(con, "SELECT c_picks.id, c_events.league, c_events.home, c_events.away FROM c_picks JOIN c_events ON c_events.id = c_picks.event"
                          " WHERE c_picks.result = 'non vérifiable' AND c_picks.start >= ?", (since,)):
        if p["league"] not in cache:
            cache[p["league"]] = membres.teams(con, p["league"], now)
        T = cache[p["league"]]
        if T is None or membres.belongs(p, T):     # liste d'équipes inconnue (coupes) : `purge` n'a rien classé
            n += con.execute("UPDATE c_picks SET result=NULL, settled_at=NULL, profit_pct=NULL WHERE id=?", (p["id"],)).rowcount
    con.commit()
    return n


def settle(con, scores: dict) -> int:
    """Règle les paris conseillés terminés quand le pari se déduit du score (final ou mi-temps)."""
    n = 0
    for p in db.rows(con, "SELECT * FROM c_picks WHERE result IS NULL AND start < ?",
                     ((utcnow() - timedelta(hours=3)).isoformat(),)):
        sc = scores.get(p["event"])
        if sc is None:
            if datetime.fromisoformat(p["start"]) < utcnow() - timedelta(days=learning.GIVE_UP_DAYS):
                con.execute("UPDATE c_picks SET result='non vérifiable', settled_at=? WHERE id=?", (utcnow().isoformat(), p["id"]))
            continue
        r = learning.outcome_result(p["market"], p["period"] or "FULL_TIME", p["line"] or "", p["outcome"] or "", sc)
        if r is None and learning.needs_halves(p["market"], p["period"]) and (len(sc) < 4 or sc[2] is None) \
                and datetime.fromisoformat(p["start"]) > utcnow() - timedelta(days=learning.GIVE_UP_DAYS):
            continue                    # score de mi-temps pas encore publié : on attend
        if r is None:
            res, profit = "non vérifiable", None
        elif r == 1.0:
            res, profit = "gagné", p["stake_pct"] * (p["odds"] - 1)
        elif r == 0.0:
            res, profit = "perdu", -p["stake_pct"]
        else:
            res, profit = "remboursé", 0.0
        con.execute("UPDATE c_picks SET result=?, profit_pct=?, settled_at=? WHERE id=?", (res, profit, utcnow().isoformat(), p["id"]))
        n += 1
    con.commit()
    return n


TRY_STAKE, TRY_PER_DAY, TRY_FLOOR = 0.005, 5, 0.97
TRY_STOP_N, TRY_STOP_ROI = 40, -0.10


def try_record(con) -> dict:
    """Bilan des paris « À tenter » réglés, à mise égale. Ils s'arrêtent seuls s'ils perdent trop (voir `tries`)."""
    rows = db.rows(con, "SELECT odds, result FROM c_picks WHERE kind='tenter' AND result IN ('gagné','perdu','remboursé')")
    g = sum((r["odds"] - 1) if r["result"] == "gagné" else -1 if r["result"] == "perdu" else 0 for r in rows)
    n = len(rows)
    out = {"réglés": n, "gagnés": sum(r["result"] == "gagné" for r in rows), "rendement": round(g / n, 4) if n else None}
    out["arrêt"] = n >= TRY_STOP_N and g / n < TRY_STOP_ROI
    return out


def tries(con, top: list[dict], played: set, now: datetime) -> tuple[list[dict], dict]:
    """Paris « À tenter » : sûrs selon nos statistiques (avantage prudent suffisant), et au plus 3 % sous le juste prix de Pinnacle.
    Mise fixe de 0,5 % de bankroll, 5 nouveaux par jour au plus, notifiés, suivis à part (demande de l'utilisateur du 9 décembre
    2026, après des jours sans pari « À jouer »). Ils s'arrêtent seuls après 40 paris si le rendement passe sous −10 %.
    Tolérance ramenée de 8 % à 3 % le 20 décembre 2026 : sur 12 442 matchs, ce qu'un pari rapporte suit son prix face au marché,
    et un désaccord entre nos statistiques et le marché se règle en faveur du marché."""
    st = try_record(con)
    if st["arrêt"]:
        return [], st
    day0 = datetime.now(_paris()).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    used = db.rows(con, "SELECT COUNT(*) n FROM c_picks WHERE kind='tenter' AND created_at >= ?", (day0.isoformat(),))[0]["n"]
    out = []
    for c in top:
        if c["of"] != "team" or not c["solid"] or c.get("wild") or not c.get("pinnacle") or (c["event"], c["label"]) in played:
            continue
        if c["odds"] * c["pinnacle"] < TRY_FLOOR or datetime.fromisoformat(c["start"]) <= now + timedelta(minutes=5):
            continue
        known = db.rows(con, "SELECT book FROM c_picks WHERE event=? AND label=?", (c["event"], c["label"]))
        if known:
            out.append(dict(c, stake_pct=TRY_STAKE))              # déjà proposé (ici ou ailleurs) : reste affiché, sans nouvelle notification
            continue
        if used >= TRY_PER_DAY:
            continue
        con.execute("INSERT OR IGNORE INTO c_picks(created_at, event, match, league, start, market, label, book, odds, prob, value, stake_pct,"
                    " confidence, boost, kind, notified, period, line, outcome) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (now.isoformat(), c["event"], c["match"], c["league"], c["start"], c["market"], c["label"], c["book"], c["odds"], c["prob"],
                     c["value"], TRY_STAKE, "à tenter", 0, "tenter", 1, c["period"], c["line"], c["outcome"]))
        used += 1
        out.append(dict(c, stake_pct=TRY_STAKE))
        start = datetime.fromisoformat(c["start"]).replace(tzinfo=timezone.utc).astimezone(_paris())
        bankroll = float(os.environ.get("BANKROLL", 0) or 0)
        body = "\n".join([f"{c['match']} ({LEAGUES.get(c['league'], {}).get('name', c['league'])}, {start:%d/%m %H:%M})", f"Pari : {c['label']}",
                          f"Cote {c['book_name']} : {_fr(c['odds'])} (ne pas jouer sous {_fr(1.03 / c['prob'])})",
                          f"Mise : 0,5 % de ta bankroll" + (f", soit {_fr(TRY_STAKE * bankroll)} €" if bankroll else ""),
                          f"Nos stats : {_fr(c['prob'] * 100, 0)} % de chances, avantage {_fr(c['value'] * 100, 1)} %. Le marché : {_fr(c['pinnacle'] * 100, 0)} %.",
                          "Avantage non confirmé par le marché : petite mise seulement."])
        notify(f"À tenter sur {c['book_name']} : 0,5 % de ta bankroll", body, con=con, tag=f"{c['event']}|{c['label']}|{c['book']}"[:60],
               kind="pari", book=c["book"], stake=TRY_STAKE)
    # un pari notifié reste visible jusqu'au coup d'envoi, même s'il ne passe plus (cote ou chances qui bougent, autre jour
    # de match dans Stats) : sinon la notification renvoie vers un pari introuvable
    shown = {(c["event"], c["label"]) for c in out} | set(played)
    day = lambda x: datetime.fromisoformat(x).replace(tzinfo=timezone.utc).astimezone(_paris()).date()
    checked = {day(c["start"]) for c in top}            # jours de match que Stats vient de revérifier
    for r in db.rows(con, "SELECT * FROM c_picks WHERE kind='tenter' AND notified=1 AND start > ? ORDER BY start", (now.isoformat(),)):
        if (r["event"], r["label"]) in shown:
            continue
        shown.add((r["event"], r["label"]))
        out.append({"event": r["event"], "label": r["label"], "match": r["match"], "league": r["league"], "start": r["start"],
                    "book": r["book"], "book_name": board_engine.NAMES.get(r["book"], r["book"]), "odds": r["odds"], "prob": r["prob"],
                    "value": r["value"], "stake_pct": TRY_STAKE, "proposed_at": r["created_at"], "still": False,
                    "checked": day(r["start"]) in checked})
    con.commit()
    return out, st


def summary(con) -> dict:
    rows = db.rows(con, "SELECT * FROM c_picks WHERE result IN ('gagné','perdu','remboursé') AND COALESCE(kind,'') <> 'tenter' AND COALESCE(boost, 0) = 0")
    staked = sum(r["stake_pct"] for r in rows)
    profit = sum(r["profit_pct"] or 0 for r in rows)
    return {"paris": len(rows), "gagnés": sum(r["result"] == "gagné" for r in rows),
            "perdus": sum(r["result"] == "perdu" for r in rows), "bénéfice_pct_bankroll": round(profit * 100, 2),
            "rendement": round(profit / staked, 4) if staked else None,
            "en_attente": db.rows(con, "SELECT COUNT(*) n FROM c_picks WHERE result IS NULL AND COALESCE(kind,'') <> 'tenter' AND COALESCE(boost, 0) = 0")[0]["n"]}


def results(con, now: datetime, days: int = 21) -> dict:
    """Résultats récents de tout ce que le site a affiché : l'appareil y trouve ceux de « Mes paris » (1 gagné, 0 perdu, 0,5 remboursé)."""
    since, won = (now - timedelta(days=days)).isoformat(), {"gagné": 1, "perdu": 0, "remboursé": 0.5}
    have = {r["name"] for r in db.rows(con, "SELECT name FROM sqlite_master WHERE type='table'")}
    paris = {}
    for t, col in (("c_track", "won"), ("c_proches", "result"), ("c_statpicks", "result"), ("c_picks", "result")):
        for r in db.rows(con, f"SELECT event, label, {col} AS r FROM {t} WHERE {col} IS NOT NULL AND start >= ?", (since,)) if t in have else []:
            x = won.get(r["r"]) if isinstance(r["r"], str) else r["r"]
            if x is not None:
                paris.setdefault(r["event"], {})[r["label"]] = int(x) if x in (0, 1) else x
    for r in db.rows(con, "SELECT event, market, outcome, result FROM c_joueurs WHERE result IS NOT NULL AND start >= ?", (since,)) if "c_joueurs" in have else []:
        paris.setdefault(r["event"], {})[f"{r['market']}|{r['outcome']}"] = r["result"]
    bo = {str(r["id"]): r["result"] for r in db.rows(con, "SELECT id, result FROM c_boosts WHERE result IS NOT NULL AND start >= ?", (since,))} if "c_boosts" in have else {}
    return {"paris": paris, "boosts": bo}


def _verdict(r) -> tuple[str | None, float]:
    """Verdict et avantage prudent d'un pari joueur gardé (`c_joueurs`), recalculés comme dans `joueurs`."""
    from .joueurs import SIGMA, _logit, _sig
    if not r["prob"] or r["value"] is None or not r["odds"]:
        return None, -9.0
    gap = abs(_logit(r["p_stats"]) - _logit(r["p_cotes"])) if r["p_stats"] and r["p_cotes"] else 0.2
    vl = _sig(_logit(r["prob"]) - SIGMA.get(r["src"], 0.22) - min(0.2, 0.25 * gap)) * r["odds"] - 1
    return ("cher" if r["value"] <= 0 else "rentable" if vl > 0 else "limite"), vl


def _team_low(r) -> tuple[str, float, bool]:
    """Famille, avantage prudent et « sûr » d'un pari d'équipe gardé (`c_statpicks`), recalculés comme dans `stats_picks`."""
    from .oddsmaker.tracker import group
    try:
        g = group(r["market"], r["period"] or "FULL_TIME")
    except Exception:
        g = "autres"
    is_elo = r["league"] in elo.ELO_LEAGUES
    sigma = stats_picks.SIGMA.get(g.split(" · ")[0], 0.22) + (0.03 if "mi-temps" in g else 0.0) + (stats_picks.ELO_EXTRA if is_elo else 0.0)
    vl = r["odds"] * stats_picks._sig(stats_picks._logit(r["prob"]) - sigma) - 1
    return g, vl, vl >= stats_picks.need(r["odds"])


def past_bets(con, now: datetime, days: int = 30, cap: int = 1500) -> list[dict]:
    """Tous les paris proposés dont le match est joué, par catégorie, du plus récent au plus ancien, résultat connu ou non.
    t : catégorie (tenter = À tenter, play = À jouer, stats = Stats, boost = cotes boostées) ; s : sous-catégorie
    (Stats : équipes, joueurs, écarts énormes ; cotes boostées : jouer, juste, éviter, le verdict de l'outil) ;
    r : 1 passé, 0 raté, 0,5 remboursé, None en attente ; nv : résultat impossible à vérifier ; p : chance calculée ;
    c : prix payé face au marché au coup d'envoi (`cloture`) ; n : pari de la liste figée (règle du 20 décembre)."""
    since, names = (now - timedelta(days=days)).isoformat(), boosts.NAMES
    have = {r["name"] for r in db.rows(con, "SELECT name FROM sqlite_master WHERE type='table'")}
    out = []
    q = lambda t, sql: db.rows(con, sql + " AND start >= ? AND start < ? ORDER BY start DESC LIMIT ?",
                               (since, (now - timedelta(hours=2)).isoformat(), cap)) if t in have else []     # match terminé
    won, last = {"gagné": 1, "perdu": 0, "remboursé": 0.5}, cloture.table(con)
    paid = lambda r: {"c": x} if (x := cloture.clv(last, r)) is not None else {}      # prix payé face au marché au coup d'envoi
    # demande de l'utilisateur (14 décembre) : les cotes boostées ne servent qu'à l'onglet Cotes boostées et à son verdict,
    # jamais aux résultats passés, aux gains ou pertes, aux bilans ni à l'apprentissage
    for r in q("c_picks", "SELECT * FROM c_picks WHERE COALESCE(boost, 0) = 0"):
        out.append({"t": "tenter" if r["kind"] == "tenter" else "play", "d": r["start"], "m": r["match"], "l": r["label"],
                    "b": names.get(r["book"], r["book"]), "o": r["odds"], "p": r["prob"], "r": won.get(r["result"]),
                    **paid(r), **({"nv": 1} if r["result"] == "non vérifiable" else {})})
    # Stats : le Top du jour tel qu'il a été affiché (`c_top`, gardé depuis le 14 décembre), dans son ordre ; avant, reconstitué
    # avec les paris d'équipe passés par le Top (`c_statpicks`) et les joueurs jugés rentables ou limites (8 au plus par jour)
    base = db.kv_get(con, "joueurs_base") or {}

    def player_result(r):
        res, nv, start = r["result"], False, datetime.fromisoformat(r["start"])
        if res is None and r["settled_at"]:
            # réglé sans résultat : le joueur n'a pas joué (pari remboursé), sauf abandon après 8 jours sans données
            if datetime.fromisoformat(r["settled_at"]) - start < timedelta(days=learning.GIVE_UP_DAYS):
                res = 0.5
            else:
                nv = True
        elif res is None and r["league"] != "soccer_epl" and str(r["id"]) not in base and now - start > timedelta(hours=14):
            nv = True                   # compteurs d'avant-match jamais relevés (football-data.org) : impossible à régler
        return res, nv

    team = {(r["event"], r["label"]): r for r in q("c_statpicks", "SELECT * FROM c_statpicks WHERE 1")}
    players = {(r["event"], r["market"], r["outcome"]): r for r in q("c_joueurs", "SELECT * FROM c_joueurs WHERE 1")}
    tops = q("c_top", "SELECT * FROM c_top WHERE 1")
    first = min((r["seen_at"] for r in tops), default=None)          # début du Top gardé tel quel
    days = defaultdict(list)
    for r in tops:
        if r["of"] == "player":
            p = players.get((r["event"], r["market"], r["outcome"]))
            res, nv = player_result(p) if p else (None, False)
        else:
            t = team.get((r["event"], r["label"]))
            res, nv = (t["result"], t["result"] is None and bool(t["settled_at"])) if t else (None, False)
        days[r["day"]].append(({"t": "stats", "s": "joueurs" if r["of"] == "player" else "équipes", "d": r["start"], "m": r["match"],
                                "l": r["label"], "b": names.get(r["book"], r["book"]), "o": r["odds"], "p": r["prob"], "r": res,
                                **(paid(r) if r["of"] != "player" else {}), **({"n": 1} if r["added"] in ("liste", "ajout") else {"q": 1} if r["added"] == "proche" else {}),
                                **({"nv": 1} if nv else {})}, (r["added"] == "proche", not r["solid"], -(r["value_low"] if r["value_low"] is not None else -9))))
    old_team, old_players = defaultdict(list), defaultdict(list)     # jours d'avant le Top gardé : reconstitués
    for r in team.values():
        if r["wild"]:
            out.append({"t": "stats", "s": "écarts énormes", "d": r["start"], "m": r["match"], "l": r["label"],
                        "b": names.get(r["book"], r["book"]), "o": r["odds"], "p": r["prob"], "r": r["result"],
                        **({"nv": 1} if r["result"] is None and r["settled_at"] else {})})
        elif (first is None or r["start"] < first) and r["prob"] and r["odds"]:
            g, vl, solid = _team_low(r)
            old_team[stats_track.paris_day(r["start"])].append({"event": r["event"], "type": g, "value_low": vl, "solid": solid, "row": r})
    for r in players.values():
        if (first is not None and r["start"] >= first) or not r["odds"]:
            continue
        verdict, vl = _verdict(r)
        if verdict in ("rentable", "limite"):
            old_players[stats_track.paris_day(r["start"])].append({"event": r["event"], "verdict": verdict, "value_low": vl, "row": r})
    old = defaultdict(list)
    for d in set(old_team) | set(old_players):
        for k, c in enumerate(stats_picks.top(old_team[d], old_players[d], strict_players=False), 1):
            r = c["row"]
            if c["of"] == "player":
                res, nv = player_result(r)
                kind, _, who = (r["label"] or "").partition(" : ")
                lab, sub = (f"{who}, {kind.lower()}" if who else r["label"]), "joueurs"
            else:
                res, nv, lab, sub = r["result"], r["result"] is None and bool(r["settled_at"]), r["label"], "équipes"
            old[d].append(({"t": "stats", "s": sub, "d": r["start"], "m": r["match"], "l": lab, "b": names.get(r["book"], r["book"]),
                            "o": r["odds"], "p": r["prob"], "r": res, "a": 1, **({"nv": 1} if nv else {})}, k))
    for d, L in list(days.items()) + list(old.items()):
        for k, (x, _) in enumerate(sorted(L, key=lambda y: y[1]), 1):
            out.append({**x, "k": k})                                # place dans le classement du jour
    # demande de l'utilisateur (14 décembre) : seulement les paris qu'on peut vérifier, et pas les « écarts énormes »
    # (hors du Top de Stats) ; les paris impossibles à vérifier ne sont plus proposés
    # demande de l'utilisateur (16 décembre) : plus de paris « en attente ». Un pari apparaît dès que son résultat est connu
    # (quelques minutes après le match en général) ; un pari encore sans résultat 24 h après le match n'est montré que
    # parce que c'est une vraie panne (signalée dans l'état du site), et il est classé non vérifiable au bout de 3 jours.
    late = (now - timedelta(hours=PENDING_SHOWN_H)).isoformat()
    return sorted((x for x in out if not x.get("nv") and x.get("s") != "écarts énormes" and (x.get("r") is not None or x["d"] < late)),
                  key=lambda x: x["d"], reverse=True)


PENDING_SHOWN_H = 24


def stuck(con, now: datetime) -> dict:
    """Paris proposés toujours sans résultat 24 h après leur match, par catégorie : ne devrait jamais arriver (affiché dans
    l'état du site et le bilan de santé pour être corrigé)."""
    out = Counter(x["t"] for x in past_bets(con, now) if x.get("r") is None)
    out.update({"combinés": sum(x["r"] is None for x in combines.past(con, now))})
    return {k: v for k, v in out.items() if v}


def export(con, res: dict, out: Path, status: dict, learn: dict | None = None, vapid_pub: str | None = None,
           om_pub: list | None = None) -> None:
    def pack(lst, n):
        return [b.to_dict() for b in lst[:n]]
    recent = db.rows(con, "SELECT * FROM c_picks ORDER BY id DESC LIMIT 40")
    data = {"generated_at": utcnow().isoformat() + "Z", "status": status, "stats": pack(res["stats"], 30),
            "errors": pack([b for b in res["errors"] if b.market_edge > 0] or res["errors"], 30),
            "play": pack(res["play"], 15), "small": len(res.get("small", [])), "tenter": res.get("tenter", []), "tenter_bilan": res.get("tenter_bilan", {}),
            "combines": res.get("combines", []), "mymatch": res.get("mymatch", []), "combines_info": res.get("combines_info", {}),
            "notifs": recent_notifs(con, utcnow()),
            "top": res.get("top", []), "liste": res.get("liste", {}), "liste_bilan": prix.bilan(con), "proches_bilan": prix.bilan(con, ("proche",)), "history": recent,
            "statpicks": res.get("statpicks", []), "statpicks_jour": res.get("jour"), "stats_matchs": res.get("stats_matchs", []), "statpicks_fix": db.kv_get(con, "om_stretch") or {},
            "statpicks_bilan": stats_track.summary(con), "boost": res.get("boost", []),
            "freebets": res.get("freebets", []), "boosts": res.get("boosts", []), "boosts_bilan": boosts.summary(con), "boosts_detail": boosts.breakdown(con), "teams": res.get("teams", {}),
            "joueurs": res.get("joueurs", []), "joueurs_bilan": joueurs.summary(con), "joueurs_cle": bool((os.environ.get("FOOTBALL_DATA_KEY") or "").strip()),
            "summary": summary(con), "resultats": results(con, utcnow()), "passes": past_bets(con, utcnow()), "passes_combines": combines.past(con, utcnow()), "learning": learn or {}, "min_stake": PLAY_MIN_STAKE,
            "push": {"key": vapid_pub, "topic": push.topic(vapid_pub), "devices": push.count(con)} if vapid_pub else None,
            "attribution": "Juste prix : bourse Smarkets et Pinnacle · Cotes : PulseScore, The Odds API, pages publiques Unibet et Winamax · Cotes boostées : Winamax, Unibet, Coteur.com · Résultats : football-data.co.uk · Joueurs : Fantasy Premier League, football-data.org",
            "oddsmaker": {"cotes": om_pub or [], "bilan": db.kv_get(con, "om_learn") or {},
                          "version": db.kv_get(con, "om_version"), "réglage": om.config(con).to_dict(),
                          "historique": (db.kv_get(con, "om_cfg_hist") or [])[-6:],
                          "test_passé": db.kv_get(con, "om_backtest")}}
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "data.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")))
    tmp.replace(out / "data.json")


# ------------------------------------------------------------------ un passage
def run(out: Path, live: dict | None = None) -> dict:
    """`live` : cotes boostées affichées à l'instant par les bookmakers suivis en direct."""
    t0 = time.time()
    settings.db_path = str(out / "state.db")
    con = db.connect()
    con.executescript(SCHEMA)
    con.executescript(learning.SCHEMA)
    con.executescript(stats_track.SCHEMA)
    boosts.prepare(con)
    con.executescript(joueurs.SCHEMA)
    push.prepare(con)
    con.executescript(om_tracker.SCHEMA)
    ps_key, oa_key = os.environ.get("PULSESCORE_KEY", ""), os.environ.get("ODDS_API_KEY", "")
    now = utcnow()
    status = {"passage": now.isoformat() + "Z", "étapes": {}}
    _, vapid_pub = push.keys()
    if vapid_pub:
        status["application"] = {"nouveaux appareils": push.collect(con, vapid_pub)}

    # 1. entretien quotidien
    if db.kv_get(con, "c_daily") != f"{now:%Y-%m-%d}":
        try:
            status["étapes"]["modèles"] = pipeline.cycle_prepare(con)
        except Exception as e:
            status["étapes"]["modèles"] = f"erreur : {e}"
        try:        # saison en cours des autres championnats suivis (modèle, équipes de la saison, résultats)
            status["étapes"]["historiques à jour"] = refresh_history()
        except Exception as e:
            status["étapes"]["historiques à jour"] = f"erreur : {e}"
        con.execute("DELETE FROM c_quotes WHERE event IN (SELECT id FROM c_events WHERE start < ?)",
                    ((now - timedelta(hours=6)).isoformat(),))
        con.execute("DELETE FROM c_events WHERE start < ?", ((now - timedelta(days=14)).isoformat(),))
        db.kv_set(con, "c_daily", f"{now:%Y-%m-%d}")
        con.commit()

    # OddsMaker : entraînement quotidien, et tout de suite s'il n'a encore aucun modèle (première mise en service)
    if db.kv_get(con, "om_daily") != f"{now:%Y-%m-%d}" or not db.kv_get(con, "om_version"):
        try:
            status["étapes"]["OddsMaker"] = om.daily(con, ALL_LEAGUES, now)
            db.kv_set(con, "om_daily", f"{now:%Y-%m-%d}")
        except Exception as e:
            log.exception("OddsMaker : entraînement en échec")
            status["étapes"]["OddsMaker"] = f"erreur : {e}"
    if not db.kv_get(con, "mig_elo_statpicks"):      # une fois : paris Elo enregistrés avant les garde-fous du 8/12
        con.execute("DELETE FROM c_statpicks WHERE league='soccer_uefa_champs_league' AND first_at < '2026-12-08T11:50'"
                    " AND settled_at IS NULL")
        db.kv_set(con, "mig_elo_statpicks", 1)
        con.commit()
    try:                     # fichiers d'historique manquants (tâche précédente interrompue avant la sauvegarde)
        n = elo.ensure_history(list(elo.FD_CODES) + ["F2"] + EXTRA_FD)
        if n:
            status["étapes"]["historique complété"] = n
    except Exception:
        log.exception("Historique : téléchargement en échec")
    # Ligue des champions : notes Elo du jour (ClubElo) et réajustement hebdomadaire du modèle
    if db.kv_get(con, "elo_jour") != f"{now:%Y-%m-%d}":
        try:
            rep = elo.daily(con, now)
            status["étapes"]["Elo (coupes d'Europe)"] = rep
            if isinstance(rep.get("notes"), int) or "notes" not in rep:   # notes du jour lues : rien à refaire
                db.kv_set(con, "elo_jour", f"{now:%Y-%m-%d}")
        except Exception as e:
            log.exception("Elo : mise à jour en échec")
            status["étapes"]["Elo (coupes d'Europe)"] = f"erreur : {e}"
    # correction du biais « outsider » des stats (onglet Stats), réapprise chaque semaine sur les résultats réels
    st = db.kv_get(con, "om_stretch") or {}
    if not st.get("at") or datetime.fromisoformat(st["at"]) < now - timedelta(days=om_stretch.REFIT_DAYS):
        try:
            st = om_stretch.fit(om._frames(list(LEAGUE_NAMES)), om.config(con), now)
            st = {k: (float(v) if hasattr(v, "item") else v) for k, v in st.items()}
            st["at"] = now.isoformat()
            db.kv_set(con, "om_stretch", st)
            status["étapes"]["correction outsiders"] = st
        except Exception as e:
            log.exception("Correction outsiders en échec")
            status["étapes"]["correction outsiders"] = f"erreur : {e}"

    idx = load_index(con)
    known = set(idx.events)
    mins = schedule(con, oa_key)
    q_mins = {k: v for k, v in mins.items() if k in LEAGUE_NAMES}     # compétitions relevées avec quota
    # 1 bis. la bourse Smarkets (sans quota) : juste prix du moment, et matchs dont le marché vient de bouger
    market = Market()
    if _on("BOURSE"):
        try:
            status["étapes"]["bourse"] = bourse.refresh(con, idx.events, utcnow())
            market = Market(con, idx, utcnow())
            status["étapes"]["bourse"].update({"juste prix en direct": len(market.live), "marché en mouvement": len(market.moved)})
        except Exception:
            log.exception("Bourse indisponible : Pinnacle seul")
            status["étapes"]["bourse"] = "erreur"
    fetched, light = {}, set()                  # `light` : relevées sans Pinnacle, la bourse donnant déjà le juste prix
    # 2. tableaux complets PulseScore : 4 requêtes par compétition, budget réparti sur le mois
    if ps_key:
        ps = PS(con, ps_key)
        early = morning(con, q_mins, "ps", utcnow())
        for lg in early + [x for x in due(con, q_mins, "ps") if x not in early]:
            budget = ps.budget_today()
            reserve = prematch_reserve(con, q_mins, "ps", utcnow())
            books = ps_books(con, idx, lg, market.live, utcnow())
            if budget < len(books):
                status["étapes"]["PulseScore"] = "crédits du jour utilisés"
                continue
            if not ps_allowed(lg, q_mins, reserve, budget, len(books)) and not (lg in early and morning_allowed(reserve, budget, len(books))):
                status["étapes"]["PulseScore"] = "crédits gardés pour les relevés d'avant-match"
                continue
            try:
                light |= set() if SHARP_BOOK in books else {lg}
                fetched[lg] = fetch_league(con, ps, idx, lg, books)
            except Exception as e:
                fetched[lg] = f"erreur : {type(e).__name__}"
            db.kv_set(con, f"c_last:ps:{lg}", utcnow().isoformat())
            if len(fetched) >= 2:
                break
        status["PulseScore"] = {"utilisées ce mois": ps.used(), "limite": PS_MONTHLY}
    # 3. 1N2 lu directement sur Unibet et Winamax (sans quota) : sert à voir les cotes bouger entre deux relevés
    direct_quotes, moved, resync = [], {}, set()
    # compétitions relues à l'instant : avec Pinnacle, ou Betclic seul si la bourse donne déjà le juste prix
    synced = {lg for lg, r in fetched.items() if isinstance(r, dict) and not str(r.get("betclic" if lg in light else SHARP_BOOK, "erreur")).startswith("erreur")}
    try:
        got, rep = fetch_direct(con, mins, os.environ.get("APIFY_TOKEN", ""))
        direct_quotes, moved = direct_moves(con, idx, got)
        resync = leagues_to_resync(idx, moved) - synced
        status["relevés directs"] = rep
    except Exception as e:
        log.exception("Relevés directs en échec")
        status["relevés directs"] = f"erreur {type(e).__name__}"
    # 4. 1N2 rapide The Odds API (1 crédit par compétition), surtout avant les matchs et quand une cote a bougé
    if oa_key:
        remaining = db.kv_get(con, "oddsapi_remaining", 500)
        days_left = max(1, ((now.replace(day=28) + timedelta(days=4)).replace(day=1) - now).days + 1)
        per_day = max(0, (remaining - 40) / days_left)
        spent = db.kv_get(con, f"oa_day:{now:%Y-%m-%d}", 0)
        todo = due(con, q_mins, "oa")
        early = morning(con, q_mins, "oa", utcnow())                # 1N2 des 4 bookmakers, relevé ensemble, pour la liste de 9 h
        todo = early + [lg for lg in q_mins if lg in resync and lg not in early] + [lg for lg in todo if lg not in resync and lg not in early]
        for lg in todo:
            if spent + 1 > per_day:
                break
            if lg not in early and not ps_allowed(lg, q_mins, prematch_reserve(con, q_mins, "oa", utcnow()), int(per_day - spent), 1):
                continue        # crédit gardé pour le 1N2 d'avant-match d'une compétition qui joue plus tard
            fetched[f"{lg} (1N2)"] = fetch_oddsapi(con, idx, lg, oa_key)
            if not fetched[f"{lg} (1N2)"].startswith("erreur"):
                synced.add(lg)
            spent += 1
            db.kv_set(con, f"c_last:oa:{lg}", utcnow().isoformat())
        db.kv_set(con, f"oa_day:{now:%Y-%m-%d}", spent)
        status["The Odds API"] = {"crédits restants": db.kv_get(con, "oddsapi_remaining")}
    if direct_quotes:
        save_events(con, idx)       # matchs découverts sur Unibet (compétitions sans autre source)
        n = store_direct(con, direct_quotes, moved, synced, market.live)
        status["étapes"]["relevés directs"] = {"matchs lus": len(direct_quotes) // 3, "enregistrés": n,
                                               "matchs dont une cote a bougé": len(moved)}
    # 4 bis. tous les types de paris d'Unibet, page de chaque match proche (sans quota)
    for name, fn in (("Unibet complet", fetch_unibet_full), ("Betclic complet", fetch_betclic_full),
                     ("Winamax complet", fetch_winamax_full)):
        try:
            status["étapes"][name] = fn(con, idx, utcnow(), market)
        except Exception as e:
            log.exception("%s en échec", name)
            status["étapes"][name] = f"erreur {type(e).__name__}"
    status["étapes"]["relevés"] = fetched or "rien à relever pour l'instant"
    if _on("BOURSE") and (new := {k: e for k, e in idx.events.items() if k not in known}):      # matchs découverts pendant ce passage
        save_events(con, idx)
        status["étapes"]["bourse (nouveaux matchs)"] = bourse.refresh(con, new, utcnow()).get("matchs")

    try:        # un match n'est rangé dans un championnat que si ses deux équipes y jouent (membres.py)
        status["étapes"]["matchs hors championnat écartés"] = membres.purge(con, idx, utcnow())
    except Exception:
        log.exception("Contrôle des championnats en échec")
    # 5. apprentissage : clôture et règlement des pronostics suivis, puis ce qui en est tiré
    try:
        if not db.kv_get(con, "reouverture_nv_1"):
            status["étapes"]["paris non vérifiables réexaminés"] = reopen_unverified(con, utcnow())
            db.kv_set(con, "reouverture_nv_1", utcnow().isoformat())
    except Exception:
        log.exception("Réexamen des paris non vérifiables en échec")
    learning.close(con, utcnow())
    try:
        status["étapes"]["prix de clôture gardés"] = cloture.run(con, utcnow())
    except Exception:
        log.exception("Prix de clôture en échec")
    pending = {r["event"] for r in db.rows(
        con, "SELECT event FROM c_track WHERE settled_at IS NULL AND start < ? UNION SELECT event FROM c_picks"
             " WHERE result IS NULL AND start < ? UNION SELECT event FROM c_statpicks WHERE settled_at IS NULL AND start < ?",
        ((utcnow() - timedelta(hours=3)).isoformat(),) * 3)} | boosts.pending(con, utcnow()) | combines.pending(con, utcnow())
    scores = final_scores(con, pending) if pending else {}
    status["étapes"]["paris réglés"] = settle(con, scores)
    status["étapes"]["pronostics vérifiés"] = learning.settle(con, scores, utcnow())
    status["étapes"]["paris Stats réglés"] = stats_track.settle(con, scores, utcnow())
    status["étapes"]["boosts réglés"] = boosts.settle(con, scores, utcnow())
    status["étapes"]["combinés réglés"] = combines.settle(con, scores, utcnow())
    status["étapes"]["paris sans résultat 24 h après le match"] = stuck(con, utcnow()) or 0
    try:                              # aucune compétition importante ne doit manquer (`couverture`)
        from . import couverture
        gaps = couverture.check(con, utcnow())
        couverture.alert(con, gaps, utcnow())
        status["étapes"]["compétitions importantes mal couvertes"] = gaps or 0
    except Exception as e:
        log.warning("Couverture : %s", type(e).__name__)
    proches.settle(con, scores, utcnow())
    learning.prune(con, utcnow())
    learn = learning.fit(con)
    db.kv_set(con, "c_learning", {k: v for k, v in learn.items() if k != "cats"})
    try:            # auto-contrôle d'OddsMaker : règlement de ses cotes figées et ce qu'il en tire
        status["étapes"]["OddsMaker vérifiées"] = om_tracker.settle(con, utcnow())
        db.kv_set(con, "om_learn", om_tracker.fit(con, om.PRIOR_WEIGHTS))
    except Exception:
        log.exception("OddsMaker : auto-contrôle en échec")

    # 6-7. calcul (avec ce qui a été appris), suivi, notifications à partir de 1 % de bankroll
    res = compute(con, idx, learning.Learner(learn))
    om_events, om_mps, om_quotes, om_imps = res.pop("_om")
    day_events, res["jour"] = stats_picks.match_day(om_events, utcnow())      # onglet Stats : les matchs du jour seulement
    om_pub = []
    try:
        om_only = {k: v for k, v in om_mps.items() if not hasattr(v, "elo")}   # l'auto-contrôle juge OddsMaker seul
        status["étapes"]["OddsMaker cotes figées"] = om_tracker.freeze(con, om_events, om_only, om_quotes, utcnow(),
                                                                         db.kv_get(con, "om_version") or "om", om_imps)
        nv = board_engine.no_vig([q for q in om_quotes if q.book == board_engine.SHARP])
        om_pub = om.published(con, om_events, om_mps, {s: b[board_engine.SHARP] for s, b in nv.items()})
    except Exception:
        log.exception("OddsMaker : suivi en échec")
    # onglet « Selon les stats » : cotes jugées sur OddsMaker seul ; Pinnacle affiché pour information
    try:
        from . import implied
        nv_ps = board_engine.no_vig([q for q in om_quotes if q.book == board_engine.SHARP])
        sharp_ev = defaultdict(dict)
        for sel, b in nv_ps.items():
            sharp_ev[sel[0]][sel[1:]] = b[board_engine.SHARP]

        def sharp_ref(sel):
            p = nv_ps.get(sel, {}).get(board_engine.SHARP)
            if p is None and sharp_ev.get(sel[0]):
                p = implied.derived((om_imps or {}).get(sel[0]), sharp_ev[sel[0]], *sel[1:])
            return p
        s_fix = float((db.kv_get(con, "om_stretch") or {}).get("s") or 0.0)
        stat_mps = om_stretch.apply(con, om_events, s_fix, om_mps)
        res["statpicks"] = stats_picks.picks(om_quotes, day_events, stat_mps,
                                             om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS),
                                             utcnow(), sharp_ref)
        status["étapes"]["selon les stats"] = len(res["statpicks"])
    except Exception:
        log.exception("Onglet « selon les stats » en échec")
        res["statpicks"], stat_mps = [], om_mps
    # outil « Évaluer une cote boostée » (grilles de scores, buteurs) et fiches statistiques des équipes
    all_mps = res.pop("_mps", {})
    try:            # onglet « Combinés » : combinés et My Match aux sélections les mieux payées, sur les 3 prochains jours de match
        res.update(combines.daily(om_events, om_quotes, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS),
                                  om_imps, all_mps, utcnow()))
        combines.record(con, res["combines"], utcnow())
        status["étapes"]["combinés"] = len(res["combines"])
        status["étapes"]["My Match"] = len(res["mymatch"])
    except Exception:
        log.exception("Combinés en échec")
        res.setdefault("combines", []), res.setdefault("mymatch", []), res.setdefault("combines_info", {})
    try:
        res["boost"] = boost_tool.export(om_events, om_quotes, all_mps, om_imps, utcnow())
    except Exception:
        log.exception("Outil boosts en échec")
        res["boost"] = []
    try:            # cotes boostées publiées par les bookmakers : traduites, chiffrées et jugées
        found, status["cotes boostées"] = fetch_boosts(con, live)
        fixed = om_stretch.apply(con, om_events, float((db.kv_get(con, "om_stretch") or {}).get("s") or 0.0), om_mps)
        LIVE.update(events=om_events, quotes=om_quotes, mps={**all_mps, **fixed}, imps=om_imps, pstats={})
        try:
            LIVE["pstats"] = joueurs.stat_chances(con, om_quotes, om_events, om_imps, all_mps, utcnow())
        except Exception:
            log.exception("Statistiques des joueurs indisponibles pour les boosts")
        res["boosts"], status["étapes"]["cotes boostées"], status["étapes"]["notifications de boosts"] = judge_boosts(con, found, set(live or {}))
    except Exception:
        log.exception("Cotes boostées en échec")
        res["boosts"] = []
    try:            # buteurs et décisifs : statistiques des joueurs face aux cotes
        res["joueurs"], status["joueurs"] = joueurs.run(con, om_quotes, day_events, om_imps, all_mps, utcnow())
    except Exception:
        log.exception("Classement des joueurs en échec")
        res["joueurs"] = []
    try:
        shown = {b.event for b in res["stats"][:30] + res["errors"][:30] + res["play"]} | \
                {c["event"] for c in res.get("statpicks", [])} | {r["event"] for r in db.rows(con, "SELECT DISTINCT event FROM c_top WHERE start > ?", (utcnow().isoformat(),))} | {x["event"] for x in res["boost"]} | {x["event"] for x in res["boosts"] if x["event"]}
        res["teams"] = team_stats.profiles(con, om_events, shown, utcnow())
    except Exception:
        log.exception("Fiches équipes en échec")
        res["teams"] = {}
    res["small"] = [b for b in res["play"] if b.stake_pct < PLAY_MIN_STAKE]
    res["play"] = playable(res)
    # onglet Stats : la liste du jour, au meilleur prix, figée à 9 h (`prix`)
    try:
        res["top"], res["liste"] = prix.daily(con, om_events, om_quotes, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS),
                                              om_imps, res.get("joueurs") or [], utcnow())
        status["étapes"]["liste du jour"] = {"paris": len(res["top"]), "dont ajouts": res["liste"]["ajouts"], "dont juste sous le seuil": sum(x["added"] == "proche" for x in res["top"])}
        stats_track.record(con, [c for c in res.get("statpicks") or [] if c.get("wild")], utcnow())      # écarts énormes : suivis, non proposés
    except Exception:
        log.exception("Liste du jour en échec")
        res.setdefault("top", []), res.setdefault("liste", {})
    try:            # où jouer un freebet, bookmaker par bookmaker (onglet Cotes boostées)
        res["freebets"] = prix.freebets(om_quotes, om_events, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS), om_imps, utcnow())
    except Exception:
        log.exception("Freebets en échec")
        res["freebets"] = []
    seen_info, n_pick = (res["liste"] or {}).pop("info", {}), Counter(c["event"] for c in res["top"])
    res["stats_matchs"] = [{"match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(), "n": n_pick[k],
                            **(seen_info.get(k) or {"ref": None, "best": None})}
                           for k, e in sorted(om_events.items(), key=lambda x: x[1]["start"]) if k in seen_info]
    try:            # « À tenter » : petite mise sur les paris sûrs selon nos stats que Pinnacle ne contredit pas
        res["tenter"], res["tenter_bilan"] = tries(con, [dict(c, of="team") for c in res.get("statpicks") or [] if not c.get("wild")],
                                                   {(b.event, b.label) for b in res["play"]}, utcnow())
        status["étapes"]["à tenter"] = len(res["tenter"])
    except Exception:
        log.exception("Paris « À tenter » en échec")
        res["tenter"], res["tenter_bilan"] = [], {}
    status["étapes"]["pronostics suivis (nouveaux)"] = learning.record(con, res["stats"] + res["errors"], res["play"], utcnow())
    status["étapes"]["notifications"] = record_picks(con, res["play"])
    try:
        status["étapes"]["résumé du matin"] = resume.send_once(con, utcnow(), {k: v.get("name", k) for k, v in LEAGUES.items()}, notify)
    except Exception:
        log.exception("Résumé du matin en échec")
    status["prochains matchs (min)"] = {LEAGUES.get(k, {}).get("name", k): round(v) for k, v in sorted(mins.items(), key=lambda kv: kv[1])}
    status["dernières cotes"] = db.rows(con, "SELECT MAX(fetched_at) t FROM c_quotes")[0]["t"]
    status["durée (s)"] = round(time.time() - t0, 1)
    status["apprentissage"] = {"niveau": learn["level"], "vérifiés": learn["n_vérifiés"], "clôturés": learn["n_clôturés"]}
    export(con, res, out, status, learn, vapid_pub, om_pub)
    con.commit()
    con.close()
    return status


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="live")
    a = ap.parse_args()
    st = run(Path(a.out))
    print(json.dumps(st, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
