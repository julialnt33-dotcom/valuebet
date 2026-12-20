"""Prix de la bourse de paris Smarkets : lecture seule de son API publique, sans clé ni compte.

Sur une bourse, ce sont les parieurs qui fixent les prix entre eux : il n'y a presque pas de marge. Elle ne sert ici que de
référence : ValueBet n'y joue pas et n'y renvoie jamais (ce n'est pas un site agréé en France).

  matchs à venir (50 par page) → marchés d'un match → issues de ces marchés (gardés 12 h) → carnets d'ordres (à chaque passage)

Robot identifié, et au plus près de ce que l'API demande : elle annonce dans ses réponses combien d'appels il reste (20 carnets
par minute, constaté le 20 décembre 2026). Arrivé à la limite, on attend ou on s'arrête, jamais on n'insiste. Un refus (401, 403,
429) met la source en pause (voir `bourse.refresh`).
"""
from __future__ import annotations

import difflib
import re
import time
from datetime import datetime, timedelta

import requests

from ..teams import normalize, same_team
from .direct import UA, _check

BASE = "https://api.smarkets.com/v3"
CHUNK, CONTRACTS = 200, 80           # marchés par appel (300 : refusé, adresse trop longue) ; issues : réponses plus lourdes
PAUSE_S, MAX_WAIT_S = 0.12, 62       # pause entre deux appels ; attente totale acceptée par passage quand la limite est atteinte
OTHER = re.compile(r"women|femin|ladies|frauen|-u-?\d\d|youth|reserve|primavera|-ii\b|esport|simulated|virtual")
# Marchés lus, et l'issue qui sert à reconnaître s'ils sont suivis. Pas les scores exacts, mi-temps / fin de match ni résultat +
# buts : sur 11 700 cotes françaises de ces types relevées en décembre 2026, presque aucune ne payait 95 % du juste prix. Ni la 2e
# mi-temps, peu échangée. Leur juste prix se calcule à partir des autres (`implied`), à un demi-point près.
PROBE = {"WINNER_3_WAY": "HOME", "OVER_UNDER": "OVER", "HOME_TEAM_OVER_UNDER": "OVER", "AWAY_TEAM_OVER_UNDER": "OVER", "BTTS": "YES",
         "ASIAN_HANDICAP": "HOME", "HANDICAP_3_WAY": "HOME", "CLEAN_SHEET": "YES", "WIN_TO_NIL": "YES",
         "HALF_TIME_WINNER_3_WAY": "HOME", "FIRST_HALF_OVER_UNDER": "OVER", "FIRST_HALF_HOME_TEAM_OVER_UNDER": "OVER",
         "FIRST_HALF_AWAY_TEAM_OVER_UNDER": "OVER", "BTTS_FIRST_HALF": "YES"}


class Busy(RuntimeError):
    """Limite d'appels atteinte : le reste attendra le prochain passage."""


class Client:
    """Appels à l'API, au rythme qu'elle annonce."""

    def __init__(self, session=None, sleep=time.sleep, clock=time.time):
        self.s, self.sleep, self.clock = session or requests.Session(), sleep, clock
        self.calls, self.waited, self.left = 0, 0.0, {}

    def get(self, path: str, **params) -> dict:
        kind = path.strip("/").split("?")[0].rstrip("/").split("/")[-1]           # events, markets, contracts, quotes
        n, until = self.left.get(kind, (99, 0.0))
        if n <= 1 and (wait := until - self.clock()) > 0:
            if self.waited + wait > MAX_WAIT_S:
                raise Busy(kind)
            self.waited += wait
            self.sleep(wait)
        elif self.calls:
            self.sleep(PAUSE_S)
        self.calls += 1
        r = self.s.get(BASE + path, params=params or None, headers={**UA, "Accept": "application/json"}, timeout=25)
        _check(r)                               # 401, 403, 429 : Refused
        try:
            self.left[kind] = int(r.headers["x-ratelimit-remaining"]), self.clock() + float(r.headers["x-ratelimit-reset"]) + 1
        except (KeyError, TypeError, ValueError):
            pass
        return r.json() or {}


# ------------------------------------------------------------------ matchs et marchés
def events(api: Client, now: datetime, hours: float, pages: int = 20) -> list[dict]:
    """Matchs de football à venir : [{id, home, away, start (UTC, sans fuseau), slug}], compétitions féminines et de jeunes exclues."""
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    par = {"state": "upcoming", "type": "football_match", "sort": "start_datetime,id", "limit": 50,
           "start_datetime_min": iso(now), "start_datetime_max": iso(now + timedelta(hours=hours))}
    out, query = [], None
    for _ in range(pages):
        j = api.get("/events/" + (query or ""), **({} if query else par))
        for e in j.get("events") or []:
            teams = re.split(r"\s+vs\.?\s+", e.get("name") or "", maxsplit=1)
            if len(teams) != 2 or OTHER.search(e.get("full_slug") or "") or not e.get("start_datetime"):
                continue
            out.append({"id": str(e["id"]), "home": teams[0].strip(), "away": teams[1].strip(), "slug": e.get("full_slug") or "",
                        "start": datetime.fromisoformat(e["start_datetime"].replace("Z", "+00:00")).replace(tzinfo=None)})
        query = (j.get("pagination") or {}).get("next_page")
        if not query or not query.startswith("?"):
            break
    return out


def pair(found: list[dict], matches: dict) -> dict[str, dict]:
    """{match ValueBet: match Smarkets} : mêmes équipes dans le même ordre, coups d'envoi à 20 minutes près au plus. Entre deux
    candidats, les noms les plus proches ; à égalité, aucun (mieux vaut pas de référence qu'une fausse)."""
    out = {}
    like = lambda a, b: difflib.SequenceMatcher(None, normalize(a), normalize(b)).ratio()
    for eid, e in matches.items():
        near = [(like(x["home"], e["home"]) + like(x["away"], e["away"]), x) for x in found
                if abs((x["start"] - e["start"]).total_seconds()) <= 1200 and same_team(x["home"], e["home"]) and same_team(x["away"], e["away"])]
        near.sort(key=lambda c: -c[0])
        if near and (len(near) == 1 or near[0][0] - near[1][0] > 0.15):
            out[eid] = near[0][1]
    return out


def _line(x) -> str | None:
    try:
        return f"{float(x) + 0.0:g}"
    except (TypeError, ValueError):
        return None


def selection(kind: str, param, contract: str) -> tuple[str, str, str, str] | None:
    """(marché, période, ligne, issue) de ValueBet pour une issue Smarkets, ou None si ce pari n'est pas suivi."""
    if kind not in PROBE:
        return None
    period, k = "FULL_TIME", kind
    if k == "BTTS_FIRST_HALF":
        period, k = "FIRST_HALF", "BTTS"
    elif k.startswith(("FIRST_HALF_", "HALF_TIME_")):
        period, k = "FIRST_HALF", re.sub(r"^(FIRST_HALF|HALF_TIME)_", "", k)
    side = contract in ("HOME", "DRAW", "AWAY")
    if k == "WINNER_3_WAY" and side:
        return "MATCH_RESULT", period, "", contract
    if k.endswith("OVER_UNDER") and contract in ("OVER", "UNDER") and _line(param):
        return k.replace("_TEAM", ""), period, _line(param), contract
    if k == "BTTS" and contract in ("YES", "NO"):
        return "BOTH_TEAMS_TO_SCORE", period, "", contract
    if k == "ASIAN_HANDICAP" and contract in ("HOME", "AWAY") and _line(param):
        return "ASIAN_HANDICAP", period, _line(float(param) * (1 if contract == "HOME" else -1)), contract      # ligne de l'équipe choisie
    if k == "HANDICAP_3_WAY" and side and _line(param):
        return "EUROPEAN_HANDICAP", period, _line(param), contract                                      # ligne du domicile
    if k in ("CLEAN_SHEET", "WIN_TO_NIL") and param in ("HOME", "AWAY") and contract in ("YES", "NO"):
        return f"{param}_{k}", period, "", contract
    return None


def book_map(api: Client, event_id: str) -> dict[str, list]:
    """Marchés suivis d'un match : {identifiant du marché: [[identifiant de l'issue, marché, période, ligne, issue], …]}."""
    info = {}
    for m in api.get(f"/events/{event_id}/markets/").get("markets") or []:
        t = m.get("market_type") or {}
        kind, param = t.get("name") or "", t.get("param")
        if m.get("state") == "open" and kind in PROBE and selection(kind, param, PROBE[kind]):
            info[str(m["id"])] = (kind, param)
    ids, out = list(info), {}
    for a in range(0, len(ids), CONTRACTS):
        for c in api.get(f"/markets/{','.join(ids[a:a + CONTRACTS])}/contracts/").get("contracts") or []:
            mid = str(c.get("market_id"))
            if mid in info:
                s = selection(*info[mid], (c.get("contract_type") or {}).get("name") or "")
                out.setdefault(mid, []).append([str(c["id"]), *(s or ("", "", "", ""))])
    return {k: v for k, v in out.items() if all(x[1] for x in v) and len(v) >= 2}


# ------------------------------------------------------------------ carnets d'ordres → chances
def books(api: Client, market_ids: list[str]) -> dict[str, dict]:
    """Carnet d'ordres de chaque issue : {identifiant de l'issue: {"bids": […], "offers": […]}}. Limite atteinte : ce qui a pu
    être lu (les premiers marchés de la liste)."""
    out: dict[str, dict] = {}
    for a in range(0, len(market_ids), CHUNK):
        try:
            out.update(api.get(f"/markets/{','.join(market_ids[a:a + CHUNK])}/quotes/"))
        except Busy:
            break
    return out


def _best(q: dict) -> tuple[float, float] | None:
    b = [x["price"] for x in q.get("bids") or [] if x.get("price")]
    o = [x["price"] for x in q.get("offers") or [] if x.get("price")]
    if not b or not o or max(b) > min(o):
        return None
    return max(b) / 10000, min(o) / 10000


def chances(mapping: dict[str, list], quotes: dict[str, dict]) -> dict[tuple, tuple[float, float]]:
    """{(marché, période, ligne, issue): (chance, écart entre le meilleur prix acheteur et vendeur)}.

    La chance est le milieu de l'écart, ramenée pour que les issues d'un même marché totalisent 100 %. Un marché dont une issue
    n'a pas de prix des deux côtés, ou dont le total s'éloigne trop de 100 %, est ignoré."""
    out = {}
    for rows in mapping.values():
        got = {r[0]: _best(quotes.get(r[0]) or {}) for r in rows}
        if not all(got.values()):
            continue
        total = sum((b + o) / 2 for b, o in got.values())
        if not 0.96 <= total <= 1.04:
            continue
        for cid, market, period, line, outcome in rows:
            b, o = got[cid]
            p = (b + o) / 2 / total
            if 0.002 < p < 0.998:
                out[(market, period, line, outcome)] = (p, o - b)
    return out
