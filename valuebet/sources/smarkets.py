"""Prix de la bourse de paris Smarkets : la référence en temps réel de ValueBet, sans clé ni quota.

Sur une bourse, ce sont les parieurs qui fixent les prix entre eux : il n'y a presque pas de marge. Test du 20 décembre 2026
sur 12 321 matchs passés : le prix d'une bourse (Betfair) est aussi précis que celui de Pinnacle (log loss 0,9892 contre 0,9888
avant le match, 0,9851 contre 0,9851 à la clôture) et la moyenne des deux fait au moins aussi bien. Le même jour, sur la Premier
League, Smarkets et Pinnacle étaient à un demi-point l'un de l'autre.

Lecture seule de l'API publique (https://docs.smarkets.com), robot identifié, une pause entre deux appels, aucun compte, aucun
pari. Un refus met la source en pause (voir cloud.fetch_exchange) et ValueBet retrouve son fonctionnement d'avant.

  événements (50 par page) → marchés d'un match → issues de ces marchés (gardés 12 h) → carnets d'ordres (à chaque passage)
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
OTHER = re.compile(r"women|femin|ladies|frauen|-u-?\d\d|youth|reserve|primavera|-ii\b|esport|simulated|virtual")
YESNO = {"CLEAN_SHEET": "CLEAN_SHEET", "WIN_TO_NIL": "WIN_TO_NIL", "SCORE_BOTH_HALVES": "SCORE_BOTH_HALVES",
         "WIN_BOTH_HALVES": "WIN_BOTH_HALVES", "TEAM_WIN_EITHER_HALF": "WIN_EITHER_HALF"}
PAUSE_S, CHUNK = 0.12, 80


def _get(path: str, session=requests, **params) -> dict:
    r = session.get(BASE + path, params=params or None, headers={**UA, "Accept": "application/json"}, timeout=25)
    _check(r)                                   # 401, 403, 429 : Refused
    return r.json() or {}


# ------------------------------------------------------------------ matchs et marchés
def events(now: datetime, hours: float, session=requests, pages: int = 20) -> list[dict]:
    """Matchs de football à venir : [{id, home, away, start (UTC, sans fuseau), slug}], compétitions féminines et de jeunes exclues."""
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    par = {"state": "upcoming", "type": "football_match", "sort": "start_datetime,id", "limit": 50,
           "start_datetime_min": iso(now), "start_datetime_max": iso(now + timedelta(hours=hours))}
    out, query = [], None
    for _ in range(pages):
        j = _get("/events/" + (query or ""), session, **({} if query else par))
        for e in j.get("events") or []:
            teams = re.split(r"\s+vs\.?\s+", e.get("name") or "", maxsplit=1)
            if len(teams) != 2 or OTHER.search(e.get("full_slug") or "") or not e.get("start_datetime"):
                continue
            out.append({"id": str(e["id"]), "home": teams[0].strip(), "away": teams[1].strip(), "slug": e.get("full_slug") or "",
                        "start": datetime.fromisoformat(e["start_datetime"].replace("Z", "+00:00")).replace(tzinfo=None)})
        query = (j.get("pagination") or {}).get("next_page")
        if not query or not query.startswith("?"):
            break
        time.sleep(PAUSE_S)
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
        return f"{float(x):g}"
    except (TypeError, ValueError):
        return None


def selection(kind: str, param, contract: str, name: str = "") -> tuple[str, str, str, str] | None:
    """(marché, période, ligne, issue) de ValueBet pour une issue Smarkets, ou None si ce pari n'est pas suivi."""
    period, k = "FULL_TIME", kind or ""
    if k in ("BTTS_FIRST_HALF", "BTTS_SECOND_HALF"):
        period, k = k[5:], "BTTS"
    for pre, p in (("FIRST_HALF_", "FIRST_HALF"), ("SECOND_HALF_", "SECOND_HALF"), ("HALF_TIME_", "FIRST_HALF")):
        if k.startswith(pre):
            period, k = p, k[len(pre):]
            break
    side = contract in ("HOME", "DRAW", "AWAY")
    if k == "WINNER_3_WAY" and side:
        return "MATCH_RESULT", period, "", contract
    if k in ("OVER_UNDER", "HOME_TEAM_OVER_UNDER", "AWAY_TEAM_OVER_UNDER") and contract in ("OVER", "UNDER") and _line(param):
        return k.replace("_TEAM", ""), period, _line(param), contract
    if k == "BTTS" and contract in ("YES", "NO"):
        return "BOTH_TEAMS_TO_SCORE", period, "", contract
    if k == "ASIAN_HANDICAP" and contract in ("HOME", "AWAY") and _line(param):
        return "ASIAN_HANDICAP", period, _line(float(param) * (1 if contract == "HOME" else -1) + 0.0), contract      # ligne de l'équipe choisie
    if k == "HANDICAP_3_WAY" and side and _line(param):
        return "EUROPEAN_HANDICAP", period, _line(param), contract                                              # ligne du domicile
    if k == "CORRECT_SCORE" and (m := re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", name or "")):
        return "CORRECT_SCORE", period, "", f"s:{m[1]}-{m[2]}"
    if period != "FULL_TIME":
        return None
    if k == "WINNER_AND_OVER" and (m := re.fullmatch(r"(HOME|DRAW|AWAY)_(OVER|UNDER)", contract or "")) and _line(param):
        return "RESULT_OVER_UNDER", period, "", f"rt:{m[1]}|{m[2]}|{_line(param)}"
    if k == "WINNER_AND_BTTS" and (m := re.fullmatch(r"(HOME|DRAW|AWAY)_(YES|NO)", contract or "")):
        return "RESULT_BOTH_TEAMS_TO_SCORE", period, "", f"rb:{m[1]}|{m[2]}"
    if k == "HALF_FULL" and (m := re.fullmatch(r"(HOME|DRAW|AWAY)_(HOME|DRAW|AWAY)", contract or "")):
        return "HALF_TIME_FULL_TIME", period, "", f"hf:{m[1]}|{m[2]}"
    if k in YESNO and param in ("HOME", "AWAY") and contract in ("YES", "NO"):
        return f"{param}_{YESNO[k]}", period, "", contract
    if k == "HIGHEST_SCORING_HALF" and contract in ("FIRST_HALF", "EQUAL", "SECOND_HALF"):
        return "HALF_WITH_MOST_GOALS", period, "", contract
    if k == "ODD_EVEN" and contract in ("ODD", "EVEN"):
        return "TOTAL_GOALS_ODD_EVEN", period, "", contract
    return None


PROBE = {"WINNER_3_WAY": "HOME", "OVER_UNDER": "OVER", "HOME_TEAM_OVER_UNDER": "OVER", "AWAY_TEAM_OVER_UNDER": "OVER", "BTTS": "YES",
         "ASIAN_HANDICAP": "HOME", "HANDICAP_3_WAY": "HOME", "WINNER_AND_OVER": "HOME_OVER", "WINNER_AND_BTTS": "HOME_YES",
         "HALF_FULL": "HOME_HOME", "HIGHEST_SCORING_HALF": "EQUAL", "ODD_EVEN": "ODD", **{k: "YES" for k in YESNO}}


def _followed(kind: str, param) -> bool:
    k = re.sub(r"^(FIRST_HALF_|SECOND_HALF_|HALF_TIME_)", "", kind or "")
    k = "BTTS" if k.startswith("BTTS_") and k in ("BTTS_FIRST_HALF", "BTTS_SECOND_HALF") else k
    return k == "CORRECT_SCORE" or (k in PROBE and selection(kind, param, PROBE[k]) is not None)


def book_map(event_id: str, session=requests) -> dict[str, list]:
    """Marchés suivis d'un match : {identifiant du marché: [[identifiant de l'issue, marché, période, ligne, issue], …]}."""
    ids = []
    for m in _get(f"/events/{event_id}/markets/", session).get("markets") or []:
        t = m.get("market_type") or {}
        if m.get("state") == "open" and _followed(t.get("name"), t.get("param")):
            ids.append((str(m["id"]), t.get("name"), t.get("param")))
    info = {i: (k, p) for i, k, p in ids}
    out: dict[str, list] = {}
    for a in range(0, len(ids), CHUNK):
        time.sleep(PAUSE_S)
        for c in _get(f"/markets/{','.join(i for i, _, _ in ids[a:a + CHUNK])}/contracts/", session).get("contracts") or []:
            mid = str(c.get("market_id"))
            if mid not in info:
                continue
            s = selection(*info[mid], (c.get("contract_type") or {}).get("name") or "", c.get("name") or "")
            out.setdefault(mid, []).append([str(c["id"]), *(s or ("", "", "", ""))])
    return {k: v for k, v in out.items() if any(x[1] for x in v)}


# ------------------------------------------------------------------ carnets d'ordres → chances
def books(market_ids: list[str], session=requests) -> dict[str, dict]:
    """Carnet d'ordres de chaque issue : {identifiant de l'issue: {"bids": […], "offers": […]}}."""
    out: dict[str, dict] = {}
    for a in range(0, len(market_ids), CHUNK):
        if a:
            time.sleep(PAUSE_S)
        out.update(_get(f"/markets/{','.join(market_ids[a:a + CHUNK])}/quotes/", session))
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
    n'a pas de prix des deux côtés n'est gardé que pour les scores exacts (beaucoup d'issues, total inconnu)."""
    out = {}
    for rows in mapping.values():
        got = {r[0]: _best(quotes.get(r[0]) or {}) for r in rows}
        full = all(got.values())
        total = sum((b + o) / 2 for b, o in got.values()) if full else 1.0
        if full and not 0.96 <= total <= 1.04:
            continue
        for cid, market, period, line, outcome in rows:
            if not market or not got[cid] or (not full and market != "CORRECT_SCORE"):
                continue
            b, o = got[cid]
            p = (b + o) / 2 / total
            if 0.003 < p < 0.997:
                out[(market, period, line, outcome)] = (p, o - b)
    return out
