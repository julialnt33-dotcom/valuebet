"""Relevés directs du 1N2, sans quota PulseScore ni The Odds API.

  - Unibet : pages publiques des compétitions (autorisées par son robots.txt), une requête par compétition, robot
    identifié, quelques secondes entre deux pages ;
  - Winamax : Actor Apify « oddsfrance/winamax-odds-scraper » (secret APIFY_TOKEN, facultatif) ;
  - Betclic : refuse les robots (erreur 403). Aucun contournement : Betclic reste relevé par PulseScore et The Odds API.

Lecture seule : aucun compte, aucun pari. Un refus (401, 403, 429, captcha) met la source en pause (voir cloud.py).
"""
from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

UA = {"User-Agent": "ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)",
      "Accept-Language": "fr-FR,fr;q=0.9"}
PARIS = ZoneInfo("Europe/Paris")
UNIBET_PAGES = {
    "soccer_france_ligue_one": "france/ligue-1-mcdonalds", "soccer_france_ligue_two": "france/ligue-2-bkt",
    "soccer_epl": "angleterre/premier-league", "soccer_spain_la_liga": "espagne/laliga",
    "soccer_italy_serie_a": "italie/serie-a", "soccer_uefa_champs_league": "coupes-d-europe/ligue-des-champions",
    "soccer_uefa_europa_league": "coupes-d-europe/ligue-europa",
    # vérifiés sur le site le 15 décembre 2026
    "soccer_spain_copa_del_rey": "espagne/copa-del-rey", "soccer_italy_coppa_italia": "italie/coupe-d-italie",
    "soccer_england_efl_cup": "angleterre/efl-cup", "soccer_germany_bundesliga": "allemagne/bundesliga-1",
    "soccer_spain_segunda_division": "espagne/laliga-2", "soccer_greece_super_league": "grece/d1-grece",
    # vérifié le 18 décembre 2026 : « coupe-de-france-fff », que le motif exact « france/coupe-de-france » ne reconnaissait
    # pas. La Coupe de France n'était donc jamais lue sur Unibet, et faute d'autre calendrier ses matchs n'existaient pas.
    "soccer_france_coupe_de_france": "france/coupe-de-france-fff",
    # vérifiés le 20 décembre 2026. Ces championnats étaient attendus par motif, mais les pages de pays ne citent leurs matchs que
    # par des liens plus longs (« angleterre/championship/123/… »), que le motif ignorait : aucun de leurs matchs n'était jugé.
    "soccer_efl_champ": "angleterre/championship", "soccer_fa_cup": "angleterre/fa-cup",
    "soccer_netherlands_eredivisie": "pays-bas/d1-pays-bas", "soccer_portugal_primeira_liga": "portugal/liga-portugal",
    "soccer_belgium_first_div": "belgique/d1-belgique", "soccer_turkey_super_league": "turquie/d1-turquie",
    "soccer_spl": "ecosse/d1-ecosse", "soccer_italy_serie_b": "italie/serie-b", "soccer_germany_bundesliga2": "allemagne/bundesliga-2",
}
# Autres compétitions : chemin reconnu par motif sur les pages d'Unibet (accueil football, page de chaque pays)
UNIBET_PATTERNS = {
    "soccer_germany_bundesliga2": r"allemagne/(bundesliga-2|2-bundesliga)",
    "soccer_efl_champ": r"angleterre/championship",
    "soccer_netherlands_eredivisie": r"pays-bas/(eredivisie|d1-pays-bas)",
    "soccer_portugal_primeira_liga": r"portugal/(liga-portugal|primeira-liga)(-betclic)?",
    "soccer_belgium_first_div": r"belgique/(pro-league|jupiler-pro-league|d1-belgique)",
    "soccer_turkey_super_league": r"turquie/(super-lig|d1-turquie)",
    "soccer_spl": r"ecosse/(premiership|d1-ecosse)",
    "soccer_italy_serie_b": r"italie/serie-b",
    "soccer_fa_cup": r"angleterre/(fa-cup|coupe-d-angleterre)",
    "soccer_france_coupe_de_france": r"france/coupe-de-france(-fff)?",
    "soccer_germany_dfb_pokal": r"allemagne/(coupe-d-allemagne|dfb-pokal)",
    "soccer_uefa_europa_conference_league": r"coupes-d-europe/(ligue-conference|conference-league|ligue-europa-conference)",
}
UNIBET_COUNTRIES = ["allemagne", "angleterre", "pays-bas", "portugal", "belgique", "turquie", "ecosse", "italie", "france",
                    "coupes-d-europe"]
# Début du nom affiché par Winamax. Les « Premier League » ou « Serie A » d'autres pays sont écartées ensuite : seuls les
# matchs déjà connus (équipes et heure) de la compétition sont retenus.
WINAMAX_WORDS = {"soccer_france_ligue_one": "Ligue 1", "soccer_france_ligue_two": "Ligue 2", "soccer_epl": "Premier League",
                 "soccer_spain_la_liga": "LaLiga", "soccer_italy_serie_a": "Serie A",
                 "soccer_uefa_champs_league": "Ligue des Champions", "soccer_uefa_europa_league": "Ligue Europa"}
APIFY_ACTOR = "oddsfrance~winamax-odds-scraper"


class Refused(RuntimeError):
    """Le site refuse le relevé : on n'insiste pas."""


def _odds(s) -> float | None:
    try:
        v = float(str(s).replace("\xa0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None
    return v if 1.0 < v < 1000 else None


def _check(r: requests.Response) -> None:
    if r.status_code in (401, 402, 403, 429):
        raise Refused(f"refus {r.status_code}")
    r.raise_for_status()


def parse_unibet(page: str) -> list[dict]:
    """Matchs à venir d'une page Unibet : [{home, away, startTime (UTC), odds: (1, N, 2)}].

    Les équipes et l'heure viennent des données structurées schema.org ; les cotes, du premier tableau du match. Un
    match n'est gardé que si ce tableau est bien un 1N2 : trois cotes, « N » au milieu, équipes dans le bon ordre."""
    m = re.search(r'<script id="sport-main-jsonLd"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return []
    info = {}
    for e in json.loads(m[1]):
        mid = re.search(r"/(\d+)/[^/]*$", e.get("url") or "")
        if mid and e.get("startDate") and (e.get("homeTeam") or {}).get("name") and (e.get("awayTeam") or {}).get("name"):
            start = datetime.fromisoformat(e["startDate"])
            start = start if start.tzinfo else start.replace(tzinfo=PARIS)       # heure de Paris, sans fuseau écrit
            info[mid[1]] = (html.unescape(e["homeTeam"]["name"]), html.unescape(e["awayTeam"]["name"]),
                            start.astimezone(timezone.utc), e["url"])
    out, seen = [], set()
    for block in page.split('class="psel-event__link"')[1:]:
        mid = re.search(r'href="[^"]*/(\d+)/[^"/]*"', block)
        if not mid or mid[1] not in info or mid[1] in seen:
            continue
        table = re.search(r"<table.*?</table>", block, re.S)
        if not table:
            continue
        cells = re.findall(r'psel-outcome__label">\s*(.*?)\s*</span>.*?psel-outcome__data">\s*(.*?)\s*</span>', table[0], re.S)
        home, away, start, url = info[mid[1]]
        if len(cells) != 3 or len(re.findall(r"psel-outcome__data", table[0])) != 3:
            continue
        labels = [html.unescape(c[0]) for c in cells]
        odds = tuple(_odds(c[1]) for c in cells)
        if labels[1] != "N" or labels[0] != home or labels[2] != away or None in odds or not _plausible(odds):
            continue
        seen.add(mid[1])
        out.append({"home": home, "away": away, "startTime": start.isoformat(), "odds": odds, "url": url})
    return out


def _plausible(odds: tuple) -> bool:
    """La somme des 1/cote d'un vrai 1N2 vaut 1 + la marge (0 à 25 %)."""
    return 1.0 <= sum(1 / o for o in odds) <= 1.25


def get_unibet(url: str, session=requests) -> str:
    """Page publique d'Unibet (accueil, pays, compétition, match). Captcha ou refus : `Refused`."""
    r = session.get(url, headers=UA, timeout=30)
    _check(r)
    if re.search(r"geo\.captcha-delivery|captcha-delivery\.com/captcha", r.text):
        raise Refused("captcha")
    return r.text


def get_betclic(url: str, session=requests) -> str:
    """Page publique de Betclic (accueil football, compétition, match). Captcha ou refus : `Refused`."""
    r = session.get(url, headers=UA, timeout=30)
    _check(r)
    if re.search(r"captcha-delivery|cf-chl-|/challenge-platform/|Access Denied", r.text[:20000]):
        raise Refused("captcha")
    return r.text


def discover_unibet(pages: list[str]) -> dict[str, str]:
    """{compétition: chemin Unibet} reconnus par motif dans les liens des pages lues."""
    from .unibet_full import competitions
    found = set().union(*(competitions(p) for p in pages)) if pages else set()
    out = {}
    for lg, pat in UNIBET_PATTERNS.items():
        hit = sorted(x for x in found if re.fullmatch(pat, x))
        # Unibet ajoute parfois un sponsor ou un sigle au nom (« coupe-de-france-fff », « ligue-1-mcdonalds ») : à défaut
        # du nom exact, le même nom suivi d'un ou deux mots, jamais une compétition féminine, de jeunes ou de réserves
        hit = hit or sorted(x for x in found if re.fullmatch(f"(?:{pat})(-[a-z0-9]+){{1,2}}", x) and not OTHER_TEAMS.search(x))
        if hit:
            out[lg] = hit[0]
    return out


OTHER_TEAMS = re.compile(r"(-f$|-f-|femin|women|-u\d\d|espoir|reserve|jeunes|amateur|futsal|beach)")


def unibet(league: str, session=requests, path: str | None = None) -> list[dict]:
    r = session.get(f"https://www.unibet.fr/paris-football/{path or UNIBET_PAGES[league]}", headers=UA, timeout=30)
    _check(r)
    if 'id="sport-main-jsonLd"' not in r.text:
        if re.search(r"geo\.captcha-delivery|captcha-delivery\.com/captcha", r.text):
            raise Refused("captcha")
        return []
    return parse_unibet(r.text)


def parse_winamax(rows: list[dict]) -> dict[str, list[dict]]:
    """Lignes de l'Actor (une par issue) → {compétition: [matchs]}. Un match sans ses trois cotes est écarté."""
    ev: dict[str, dict] = {}
    for x in rows:
        if x.get("marketType") != "1x2" or x.get("isLive") or x.get("sport") not in ("football", None) \
                or not x.get("startTime") or not x.get("homeTeam") or not x.get("awayTeam"):
            continue
        lg = next((k for k, w in WINAMAX_WORDS.items() if (x.get("competition") or "").strip().lower().startswith(w.lower())), None)
        if lg is None or x.get("outcome") not in ("home", "draw", "away") \
                or re.search(r"(?i)\bf[ée]m|women|\bu ?(19|20|21|23)\b", x.get("competition") or ""):
            continue
        e = ev.setdefault(str(x["eventId"]), {"league": lg, "home": x["homeTeam"], "away": x["awayTeam"],
                                               "startTime": x["startTime"], "o": {}})
        e["o"].setdefault(x["outcome"], _odds(x.get("oddsDecimal")))
    out: dict[str, list[dict]] = {}
    for e in ev.values():
        odds = tuple(e["o"].get(k) for k in ("home", "draw", "away"))
        if None in odds or not _plausible(odds):
            continue
        out.setdefault(e["league"], []).append({"home": e["home"], "away": e["away"], "startTime": e["startTime"], "odds": odds})
    return out


def winamax(token: str, leagues: list[str], session=requests) -> dict[str, list[dict]]:
    """Un lancement de l'Actor pour toutes les compétitions demandées. La clé passe dans l'en-tête, jamais dans l'adresse."""
    r = session.post(f"https://api.apify.com/v2/acts/{APIFY_ACTOR}/run-sync-get-dataset-items", timeout=200,
                     params={"timeout": 150, "memory": 256},
                     headers={"Authorization": f"Bearer {token.strip()}"},      # clé parfois collée avec un retour à la ligne
                     json={"country": "FR", "sports": ["football"], "markets": ["1x2"], "includeLive": False,
                           "competitions": [WINAMAX_WORDS[lg] for lg in leagues if lg in WINAMAX_WORDS], "maxItems": 600})
    _check(r)
    rows = r.json()
    return parse_winamax(rows if isinstance(rows, list) else [])


def pause() -> None:
    time.sleep(3)
