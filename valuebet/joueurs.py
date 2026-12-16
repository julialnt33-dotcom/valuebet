"""Buteurs et décisifs : chance de chaque joueur à partir de ses statistiques, confrontée aux cotes.

Sources (gratuites, une lecture toutes les 6 à 12 h)
  - Premier League : données publiques du jeu officiel Fantasy Premier League (minutes, buts et passes attendus, tireur de
    penalty, blessures, et qui a joué, marqué ou passé dans chaque match). Aucune clé.
  - Ligue 1, Liga, Serie A, Ligue des champions, Bundesliga, Pays-Bas, Portugal : buteurs de football-data.org, avec le
    secret FOOTBALL_DATA_KEY. Pas de buts attendus ni de minutes : estimation plus prudente.

Calcul
  part des buts de son équipe que marque le joueur quand il joue (rapprochée de la moyenne de son poste tant qu'il a peu
  joué) × buts attendus de son équipe dans ce match (Pinnacle, sinon nos modèles) × temps de jeu habituel d'un titulaire.
  De même pour les passes décisives. Chance de marquer = 1 − e^(−buts attendus du joueur).
  Cette chance est ensuite mélangée à celle des cotes, marge retirée : une estimation maison seule serait trop sûre d'elle.

Chaque pari affiché est suivi jusqu'au résultat (`c_joueurs`) : c'est ce bilan qui dira ce que vaut la méthode.
"""
from __future__ import annotations

import difflib
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta
from statistics import median

import numpy as np
import requests

from . import db
from .learning import GIVE_UP_DAYS
from .boards import player_key
from .sources.direct import UA
from .teams import normalize, same_team

log = logging.getLogger("valuebet.joueurs")
FPL = "https://fantasy.premierleague.com/api/"
FDO = "https://api.football-data.org/v4/competitions/"
FDO_COMPS = {"FL1": "soccer_france_ligue_one", "PD": "soccer_spain_la_liga", "SA": "soccer_italy_serie_a",
             "CL": "soccer_uefa_champs_league", "BL1": None, "DED": None, "PPL": None}
SETTLED_LEAGUES = {"soccer_epl", *(v for v in FDO_COMPS.values() if v)}
FPL_TEAMS = {"Spurs": "Tottenham Hotspur", "Man City": "Manchester City", "Man Utd": "Manchester United", "Nott'm Forest": "Nottingham Forest",
             "Wolves": "Wolverhampton Wanderers"}
BOOKS = {"betclic": "Betclic", "winamax": "Winamax", "unibet-fr": "Unibet"}
# part habituelle des buts et des passes décisives de l'équipe, par poste, pour un match entier
PRIOR = {"G": (0.001, 0.004), "D": (0.045, 0.065), "M": (0.105, 0.115), "A": (0.26, 0.10)}
MARKETS = {"ANYTIME_GOALSCORER": "Buteur", "PLAYER_TO_SCORE_OR_ASSIST": "Marque ou passe décisive", "PLAYER_TO_ASSIST": "Passe décisive",
           "PLAYER_TO_SCORE_2_PLUS": "Marque 2 buts ou plus"}
W_STATS = {"fpl": 0.40, "fdo": 0.25}               # poids de nos statistiques face aux cotes
SIGMA = {"fpl": 0.16, "fdo": 0.22}
HORIZON_H, TOP, MAX_ODDS, MIN_STARTS = 96, 100, 9.0, 0.55
# Recalage sur les résultats réels (16 décembre 2026, 646 paris joueurs réglés) : 118 gagnés pour 175 annoncés par les cotes
# (1/cote) et 150 par nos statistiques. La marge des bookmakers sur les joueurs est d'environ un tiers, pas 18 % comme
# supposé (SCORER_KEEP = 0,82), et nos statistiques surestimaient les chances d'un cinquième. D'où des « avantages »
# qui n'existaient pas, surtout sur les grosses cotes (6,5 et plus : 11 gagnés pour 22 annoncés par les cotes).
# Les deux sont maintenant recalés par type de pari sur les paris réglés des 90 derniers jours, rapprochés d'un a priori
# tant qu'il y en a peu (`calibration`). Nos statistiques brutes restent gardées (`p_stats`) pour que le recalage ne se
# corrige pas lui-même.
KEEP_PRIOR, STATS_PRIOR, CAL_WEIGHT = 0.68, 0.80, 30.0      # a priori, et son poids en paris gagnés « fictifs »
CAL_DAYS = 90

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_joueurs (id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, match TEXT, league TEXT, start TEXT,
  market TEXT, outcome TEXT, label TEXT, book TEXT, odds REAL, prob REAL, p_stats REAL, p_cotes REAL, value REAL, src TEXT, pid TEXT,
  first_at TEXT, result REAL, settled_at TEXT, UNIQUE(event, market, outcome));
"""


# ------------------------------------------------------------------ lecture des statistiques
def _f(x) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def aliases(first: str, last: str, *other) -> list[str]:
    """Clés « initiale + nom » sous lesquelles un bookmaker peut écrire le joueur."""
    ws = normalize(last or "").split()
    out = {player_key(f"{first} {last}".strip())}
    if first:
        out |= {player_key(f"{first} {w}") for w in ws if len(w) >= 4}
    for o in other:
        o = re.sub(r"^([A-Za-zÀ-ÿ])\.(?=\S)", r"\1. ", (o or "").strip())
        if o:
            out.add(player_key(o if len(o.split()) > 1 or not first or normalize(o) == normalize(first) else f"{first} {o}"))
            if len(o.split()) == 1 and len(o) >= 4:
                out.add(player_key(o))
    return sorted(x for x in out if x)


def parse_fpl(d: dict) -> list[dict]:
    teams = {t["id"]: FPL_TEAMS.get(t["name"], t["name"]) for t in d["teams"]}
    out = []
    for e in d["elements"]:
        chance = e.get("chance_of_playing_next_round")
        out.append({"src": "fpl", "comp": "PL", "id": str(e["id"]), "team": teams[e["team"]], "name": f"{e['first_name']} {e['second_name']}",
                    "short": e.get("web_name"), "keys": aliases(e["first_name"], e["second_name"], e.get("known_name"), e.get("web_name")),
                    "pos": "GDMA"[min(int(e["element_type"]), 4) - 1], "n90": _f(e["minutes"]) / 90, "starts": int(_f(e.get("starts"))),
                    "min": int(_f(e["minutes"])), "g": int(_f(e["goals_scored"])), "a": int(_f(e["assists"])), "xg": _f(e.get("expected_goals")),
                    "xa": _f(e.get("expected_assists")), "pen": e.get("penalties_order"),
                    "ok": (100 if chance is None else chance) if e.get("status") in ("a", "d") else 0, "news": e.get("news") or ""})
    return out


def parse_fdo(d: dict, comp: str) -> list[dict]:
    out = []
    for x in d.get("scorers") or []:
        p, t = x.get("player") or {}, x.get("team") or {}
        played = int(_f(x.get("playedMatches")))
        pos = str(p.get("section") or p.get("position") or "").lower()
        first, last = p.get("firstName") or "", p.get("lastName") or ""
        name = p.get("name") or f"{first} {last}".strip()
        if not name or not t.get("name"):
            continue
        ws = name.split()
        out.append({"src": "fdo", "comp": comp, "id": str(p.get("id")), "team": t["name"], "name": name, "short": name,
                    "keys": aliases(ws[0] if len(ws) > 1 else "", " ".join(ws[1:]) if len(ws) > 1 else name, name),
                    "pos": "G" if "keeper" in pos else "D" if "defen" in pos or "back" in pos else "M" if "midfield" in pos else "A",
                    "n90": 0.85 * played, "starts": played, "min": None, "played": played, "g": int(_f(x.get("goals"))),
                    "a": int(_f(x.get("assists"))), "xg": None, "xa": None,
                    "pen": 1 if _f(x.get("penalties")) >= 2 else None, "pens": int(_f(x.get("penalties"))), "ok": 100, "news": ""})
    return out


def refresh(con, now: datetime, session=requests, wait=time.sleep) -> dict:
    """Relit les statistiques trop anciennes. Un échec garde la dernière version connue."""
    rep = {}
    key = (os.environ.get("FOOTBALL_DATA_KEY") or "").strip()
    jobs = [("PL", 6, lambda: parse_fpl(_get(session, FPL + "bootstrap-static/", {})))]
    if key:
        jobs += [(c, 11, lambda c=c: parse_fdo(_get(session, f"{FDO}{c}/scorers?limit=500", {"X-Auth-Token": key}), c)) for c in FDO_COMPS]
    for i, (comp, hours, fn) in enumerate(jobs):
        last = db.kv_get(con, f"joueurs_at:{comp}")
        if last and now - datetime.fromisoformat(last) < timedelta(hours=hours):
            continue
        db.kv_set(con, f"joueurs_at:{comp}", now.isoformat())
        try:
            rows = fn()
            if rows:
                db.kv_set(con, f"joueurs:{comp}", rows)
            rep[comp] = f"{len(rows)} joueurs"
        except Exception as e:
            log.warning("Joueurs %s : %s", comp, type(e).__name__)
            rep[comp] = f"erreur {getattr(getattr(e, 'response', None), 'status_code', type(e).__name__)}"
        if comp != "PL":
            wait(7)                          # offre gratuite : 10 requêtes par minute
    if not key:
        rep["football-data.org"] = "clé FOOTBALL_DATA_KEY absente : Premier League seulement"
    con.commit()
    return rep


def _get(session, url: str, headers: dict) -> dict:
    r = session.get(url, headers={**UA, **headers}, timeout=40)
    r.raise_for_status()
    return r.json()


# ------------------------------------------------------------------ chance d'un joueur
class Squads:
    """Effectifs et part de chaque joueur dans les buts de son équipe."""

    def __init__(self, rows: list[dict]):
        self.teams: dict[tuple, list] = {}
        for p in rows:
            self.teams.setdefault((p["comp"], p["team"]), []).append(p)
        for L in self.teams.values():
            fpl = L[0]["src"] == "fpl"
            games = sum(p["starts"] for p in L) / 11 if fpl else max((p["played"] for p in L), default=0)
            goals = sum(p["xg"] for p in L) if fpl else sum(p["g"] for p in L)
            if games < 3 or goals <= 0:
                continue
            rate, w = goals / games, 4.0 if fpl else 10.0 if L[0]["comp"] == "CL" else 7.0
            for p in L:
                pg, pa = PRIOR[p["pos"]]
                g = 0.75 * p["xg"] + 0.25 * p["g"] if fpl else p["g"]
                p["a"] = p["a"] or 0                     # vide chez football-data.org : aucune passe
                a = p["xa"] if fpl else p["a"]
                p["sg"] = (g + w * pg * rate) / (p["n90"] + w) / rate
                p["sa"] = None if a is None else (a + w * pa * rate) / (p["n90"] + w) / rate
                p["reg"] = p["starts"] / games
                p["frac"] = min(0.96, max(0.6, p["n90"] / p["starts"])) if fpl and p["starts"] else 0.88

    def squads(self, home: str, away: str, keys: set[str]) -> tuple[list, list]:
        """Effectifs des deux équipes d'un match. Les noms de clubs varient d'une source à l'autre : une équipe n'est retenue que
        si plusieurs de ses joueurs sont cotés dans ce match. Le championnat passe avant la coupe (plus de matchs)."""
        order = {"PL": 0, "CL": 2}
        cand = []
        for name in (home, away):
            L = []
            for (comp, team), P in self.teams.items():
                if same_team(team, name):
                    n = sum("sg" in p and any(k in keys for k in p["keys"]) for p in P)
                    if n >= 3:
                        L.append((difflib.SequenceMatcher(None, normalize(team), normalize(name)).ratio(), -order.get(comp, 1), comp, team))
            cand.append(L)
        pick = lambda L: max(L, key=lambda x: (x[1], x[0]), default=None)
        best, top = (pick(cand[0]), pick(cand[1])), -1.0
        for a in cand[0]:                    # derby : deux clubs aux noms proches, il faut deux équipes différentes
            for b in cand[1]:
                v = a[0] + b[0] + 0.5 * (a[1] + b[1])
                if a[3] != b[3] and v > top:
                    best, top = (a, b), v
        if best[0] and best[1] and best[0][3] == best[1][3]:
            best = (best[0], None) if best[0][0] >= best[1][0] else (None, best[1])
        return tuple([p for p in self.teams[(x[2], x[3])] if "sg" in p] if x else [] for x in best)


def find(pair: tuple[list, list], key: str) -> tuple[dict, str] | None:
    hit = [(p, s) for s, P in zip("HA", pair) for p in P if key in p["keys"]]
    return hit[0] if len(hit) == 1 else None


def chances(p: dict, goals: float) -> dict:
    """{marché: chance} si le joueur est titulaire et que son équipe est attendue à `goals` buts."""
    lg = goals * p["sg"] * p["frac"]
    la = None if p["sa"] is None else goals * p["sa"] * p["frac"]
    out = {"ANYTIME_GOALSCORER": 1 - math.exp(-lg), "PLAYER_TO_SCORE_2_PLUS": 1 - math.exp(-lg) * (1 + lg)}
    if la is not None:
        out["PLAYER_TO_ASSIST"], out["PLAYER_TO_SCORE_OR_ASSIST"] = 1 - math.exp(-la), 1 - math.exp(-lg - la)
    return out


def expected_goals(imp, mp) -> tuple[float, float] | None:
    from .boosts import model_grid
    m = np.asarray(imp.ft) if imp is not None and getattr(imp, "ft", None) is not None else (model_grid(mp) or (None, {}))[1].get("ft")
    if m is None:
        return None
    m, n = m / m.sum(), np.arange(m.shape[0])
    return float((m.sum(1) * n).sum()), float((m.sum(0) * np.arange(m.shape[1])).sum())


def calibration(con, now: datetime) -> dict:
    """{marché: {"keep": part de 1/cote qui se réalise, "stats": part de nos chances qui se réalise, "n": paris réglés}},
    sur les paris joueurs réglés des 90 derniers jours. « Marque 2 buts ou plus » suit le marché buteur."""
    con.executescript(SCHEMA)
    rows = db.rows(con, "SELECT market, odds, p_stats, result FROM c_joueurs WHERE result IN (0, 1) AND start >= ? AND odds > 1",
                   ((now - timedelta(days=CAL_DAYS)).isoformat(),))
    out = {}
    for m in MARKETS:
        L = [r for r in rows if r["market"] == ("ANYTIME_GOALSCORER" if m == "PLAYER_TO_SCORE_2_PLUS" else m)]
        won = sum(r["result"] == 1 for r in L)
        implied, own = sum(1 / r["odds"] for r in L), sum(r["p_stats"] or 0 for r in L)
        keep = (won + CAL_WEIGHT * KEEP_PRIOR) / (implied + CAL_WEIGHT)
        stats = (won + CAL_WEIGHT * STATS_PRIOR) / (own + CAL_WEIGHT)
        out[m] = {"keep": round(min(0.95, max(0.4, keep)), 4), "stats": round(min(1.0, max(0.4, stats)), 4), "n": len(L)}
    return out


def _logit(p: float) -> float:
    p = min(max(p, 1e-3), 1 - 1e-3)
    return math.log(p / (1 - p))


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def picks(quotes: list, events: dict, squads: Squads, imps: dict, mps: dict, now: datetime, limit: int = TOP,
          sheets: dict | None = None, cal: dict | None = None) -> list[dict]:
    """Paris joueurs des prochains matchs, du mieux au moins bien payé. `verdict` :
      rentable  l'avantage reste positif une fois l'incertitude retirée ;
      limite    positif en moyenne seulement ;
      cher      la cote paie moins que le risque."""
    by, names = {}, {}
    for q in quotes:
        e = events.get(q.event)
        if q.market in MARKETS and q.period == "FULL_TIME" and q.book in BOOKS and q.odds > 1.05 and str(q.outcome).startswith("p:") \
                and e and now < e["start"] < now + timedelta(hours=HORIZON_H):
            by.setdefault((q.event, q.outcome), {}).setdefault(q.market, {})[q.book] = q.odds
            names[q.outcome] = q.label.split(" : ", 1)[-1]
    goals, best, pairs = {}, {}, {}
    for (eid, outcome), M in by.items():
        e = events[eid]
        if eid not in pairs:
            pairs[eid] = squads.squads(e["home"], e["away"], {o[2:] for x, o in by if x == eid})
        hit = find(pairs[eid], outcome[2:])
        if hit is None:
            continue
        p, side = hit
        if p["reg"] < MIN_STARTS or p["ok"] < 100:           # remplaçant, blessé, suspendu ou incertain
            continue
        sheet, keys = (sheets or {}).get(eid), {outcome[2:], *p["keys"]}
        starter = bool(sheet) and not keys.isdisjoint(sheet["in"])
        if sheet and not starter and not keys.isdisjoint(sheet["out"]):      # feuille de match sortie, il n'y est pas
            continue
        if eid not in goals:
            goals[eid] = expected_goals((imps or {}).get(eid), (mps or {}).get(eid))
        if goals[eid] is None:
            continue
        xg, bets = goals[eid][side == "A"], []
        raw = chances(p, xg)                 # nos statistiques brutes, gardées telles quelles pour le recalage
        C = cal or {}
        keep = lambda m: (C.get(m) or {}).get("keep", KEEP_PRIOR)
        own = {m: min(0.97, v * (C.get(m) or {}).get("stats", STATS_PRIOR)) for m, v in raw.items()}
        any_o = M.get("ANYTIME_GOALSCORER")
        pm_any = keep("ANYTIME_GOALSCORER") * median(1 / o for o in any_o.values()) if any_o and len(any_o) >= 2 else None
        for m, O in M.items():
            if m not in own:
                continue
            if m == "PLAYER_TO_SCORE_2_PLUS":        # marge énorme sur ce pari : la chance vient de la cote « buteur »
                lam = None if pm_any is None else -math.log(1 - min(pm_any, 0.95))
                pm = None if lam is None else 1 - math.exp(-lam) * (1 + lam)
            else:
                pm = keep(m) * median(1 / o for o in O.values()) if len(O) >= 2 else None
            if pm is None or pm < 0.03:
                continue
            book, odds = max(O.items(), key=lambda x: x[1])
            if odds > MAX_ODDS:
                continue
            others = {BOOKS[b]: o for b, o in O.items() if b != book}
            # très au-dessus des autres : leur règle diffère peut-être (« ou son remplaçant »), leurs cotes ne prouvent plus rien.
            # Les statistiques du joueur doivent alors suffire à elles seules.
            odd_one = bool(others) and odds > 1.22 * max(others.values())
            w = W_STATS[p["src"]]
            pr = _sig(w * _logit(own[m]) + (1 - w) * _logit(pm))
            pr, gap = (min(pr, own[m]), 0.2) if odd_one else (pr, abs(_logit(own[m]) - _logit(pm)))
            low = _sig(_logit(pr) - SIGMA[p["src"]] - min(0.2, 0.25 * gap))
            value, vl = pr * odds - 1, low * odds - 1
            c = {"event": eid, "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(), "market": m,
                 "outcome": outcome, "label": MARKETS[m], "player": names[outcome], "team": e["home" if side == "H" else "away"], "book": book,
                 "book_name": BOOKS[book], "odds": odds, "prob": round(pr, 4), "p_stats": round(raw[m], 4), "p_cotes": round(pm, 4),
                 "value": round(value, 4), "value_low": round(vl, 4), "fair": round(1 / pr, 2), "others": others, "odd_one": odd_one,
                 "xg_team": round(xg, 2), "src": p["src"], "pid": p["id"], "g": p["g"], "a": p["a"], "min": p["min"], "games": p["starts"],
                 "xg": p["xg"] and round(p["xg"], 1), "xa": p["xa"] and round(p["xa"], 1), "pen": p["pen"] == 1, "comp": p["comp"], "news": p["news"], "starter": starter,
                 "verdict": "cher" if value <= 0 else "rentable" if vl > 0 else "limite"}
            bets.append(c)
        if bets:                                     # un joueur, une ligne : son pari le mieux payé, les autres en détail
            top = max(bets, key=lambda c: (c["verdict"] == "rentable", c["value"] if c["value"] <= 0 else c["value_low"] + 1))
            best[(eid, outcome)] = {**top, "bets": [{k: c[k] for k in ("label", "odds", "book_name", "prob", "value", "fair")} for c in sorted(bets, key=lambda c: -c["value"])]}
    rank = {"rentable": 0, "limite": 1, "cher": 2}
    L = sorted(best.values(), key=lambda c: (rank[c["verdict"]], -c["value_low"] if c["verdict"] == "rentable" else -c["value"]))[:limit]
    return [{**c, "rank": i} for i, c in enumerate(L, 1)]


# ------------------------------------------------------------------ suivi jusqu'au résultat
def record(con, items: list[dict], now: datetime) -> int:
    n = 0
    for c in items:
        n += con.execute("INSERT OR IGNORE INTO c_joueurs(event, match, league, start, market, outcome, label, book, odds, prob, p_stats, p_cotes,"
                         " value, src, pid, first_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (c["event"], c["match"], c["league"], c["start"], c["market"], c["outcome"], f"{c['label']} : {c['player']}", c["book"], c["odds"],
                          c["prob"], c["p_stats"], c["p_cotes"], c["value"], c["src"], c["pid"], now.isoformat())).rowcount
    return n


def won(market: str, goals: int, assists: int | None) -> float | None:
    if market == "ANYTIME_GOALSCORER":
        return float(goals >= 1)
    if market == "PLAYER_TO_SCORE_2_PLUS":
        return float(goals >= 2)
    if market == "PLAYER_TO_SCORE_OR_ASSIST" and goals >= 1:
        return 1.0
    return None if assists is None else float(assists >= 1)


def _fpl_round(session, start: datetime) -> dict[str, tuple[int, int, int]]:
    """{joueur: (minutes, buts, passes)} des matchs de Premier League joués ce jour-là."""
    ev = [e for e in _get(session, FPL + "bootstrap-static/", {})["events"] if datetime.fromisoformat(e["deadline_time"].rstrip("Z")) <= start]
    if not ev:
        return {}
    gw = max(e["id"] for e in ev)
    fx = {f["id"] for f in _get(session, f"{FPL}fixtures/?event={gw}", {})
          if f.get("finished") and f.get("kickoff_time") and abs(datetime.fromisoformat(f["kickoff_time"].rstrip("Z")) - start) < timedelta(hours=14)}
    out = {}
    for x in _get(session, f"{FPL}event/{gw}/live/", {})["elements"]:
        for part in x["explain"]:
            if part["fixture"] in fx:
                s = {i["identifier"]: i["value"] for i in part["stats"]}
                out[str(x["id"])] = (s.get("minutes", 0), s.get("goals_scored", 0), s.get("assists", 0))
    return out


def _espn_sheet(session, league: str, start: datetime, home: str, away: str, cache: dict) -> dict | None:
    """Feuille de match ESPN (buts et passes des 90 minutes, qui a joué) d'un match fini, {clé joueur: fiche}, ou None."""
    from .sources import espn
    slug = espn.SLUGS.get(league)
    if not slug:
        return None
    k = (slug, home, start.isoformat())
    if k in cache:
        return cache[k]
    cache[k] = None
    for day in dict.fromkeys((espn.day_param(start), start.strftime("%Y%m%d"))):
        games = espn.parse(_get(session, espn.URL.format(slug=slug) + f"?dates={day}", UA))
        g = next((g for g in games if g["done"] and g["id"] and same_team(g["h"], home) and same_team(g["a"], away)
                  and abs((datetime.fromisoformat(g["t"].replace("Z", "+00:00")).replace(tzinfo=None) - start).total_seconds()) <= 3 * 3600), None)
        if g:
            sheet = espn.players(_get(session, espn.SUMMARY.format(slug=slug) + f"?event={g['id']}", UA))
            by = {}
            for name, p in sheet.items():
                by.setdefault(player_key(name), []).append(p)
            cache[k] = {key: L[0] for key, L in by.items() if len(L) == 1} if sheet else None
            break
    return cache[k]


def settle(con, now: datetime, session=requests) -> int:
    """Règle les paris des matchs terminés. Joueur resté sur le banc : pari remboursé (ni gagné ni perdu).
    Sources : ESPN dès la fin du match, toutes compétitions (16 décembre 2026) ; sinon Fantasy Premier League et
    football-data.org."""
    n, rounds, sheets = 0, {}, {}
    comp = {v: k for k, v in FDO_COMPS.items() if v}
    # compteurs juste avant le match (football-data.org ne donne que des totaux) : tenus à jour jusqu'au coup d'envoi
    base = db.kv_get(con, "joueurs_base") or {}
    stats = {c: db.kv_get(con, f"joueurs:{c}") or [] for c in comp.values()}
    tot = lambda c, team_names, key: next((p for p in stats[c] if key in p["keys"] and any(same_team(p["team"], t) for t in team_names)), None)
    for r in db.rows(con, "SELECT * FROM c_joueurs WHERE settled_at IS NULL"):
        start, names, key = datetime.fromisoformat(r["start"]), r["match"].split(" – "), r["outcome"][2:]
        c = comp.get(r["league"])
        if start > now:
            if c and stats[c]:
                p, old = tot(c, names, key), base.get(str(r["id"])) or [None, 0, 0]
                at = db.kv_get(con, f"joueurs_at:{c}")
                # le nombre de matchs joués compte déjà le match du soir dès l'annonce des équipes : lu au moins 3 h avant, ou ignoré
                early = bool(at) and start - datetime.fromisoformat(at) >= timedelta(hours=3)
                base[str(r["id"])] = [(p["played"] if p else 0) if early else old[0], p["g"] if p else 0, (p["a"] or 0) if p else 0]
            continue
        res, done = None, False
        if now - start >= timedelta(hours=2, minutes=45):
            try:
                sheet = _espn_sheet(session, r["league"], start, names[0], names[-1], sheets)
                p = (sheet or {}).get(key)
                if p is not None:
                    res, done = (won(r["market"], p["g"], p["a"]) if p["played"] else None), True
            except Exception as e:
                log.warning("Résultat joueurs ESPN : %s", type(e).__name__)
        if not done and now - start < timedelta(hours=14 if r["league"] != "soccer_epl" else 5):
            continue
        try:
            if done:
                pass
            elif r["league"] == "soccer_epl" and r["src"] == "fpl":
                d = start.date().isoformat()
                if d not in rounds:
                    rounds[d] = _fpl_round(session, start)
                if r["pid"] in rounds[d]:
                    m, g, a = rounds[d][r["pid"]]
                    res, done = (won(r["market"], g, a) if m > 0 else None), True
                elif rounds[d]:
                    done = True                 # matchs du jour terminés, joueur absent de la feuille : pas joué, remboursé
            elif c and str(r["id"]) in base:
                at = db.kv_get(con, f"joueurs_at:{c}")
                if at and datetime.fromisoformat(at) - start >= timedelta(hours=12):
                    p, (n0, g0, a0) = tot(c, names, key), base[str(r["id"])]
                    if p and p["played"] and n0 and p["played"] <= n0 and p["g"] <= g0:
                        done = True                     # n'a pas joué
                    else:
                        g, a = (p["g"] - g0, (p["a"] or 0) - (a0 or 0)) if p else (0, 0)
                        res, done = won(r["market"], g, a), True
        except Exception as e:
            log.warning("Résultat joueurs : %s", type(e).__name__)
        if done or now - start > timedelta(days=GIVE_UP_DAYS):
            con.execute("UPDATE c_joueurs SET result=?, settled_at=? WHERE id=?", (res, now.isoformat(), r["id"]))
            base.pop(str(r["id"]), None)
            n += done
    db.kv_set(con, "joueurs_base", base)
    con.commit()
    return n


def summary(con) -> dict:
    out = {}
    for name, cond in (("rentables", "value > 0"), ("trop chers", "value <= 0")):
        rr = db.rows(con, f"SELECT * FROM c_joueurs WHERE {cond}")
        done = [r for r in rr if r["result"] is not None]
        out[name] = {"suivis": sum(r["settled_at"] is None or r["result"] is not None for r in rr), "réglés": len(done), "gagnés": sum(r["result"] == 1 for r in done),
                     "prévus": round(sum(r["prob"] for r in done), 1), "prévus_stats": round(sum(r["p_stats"] for r in done), 1),
                     "prévus_cotes": round(sum(r["p_cotes"] for r in done), 1),
                     "bénéfice_unités": round(sum((r["odds"] - 1) if r["result"] == 1 else -1 for r in done), 2)}
    return out


def run(con, quotes: list, events: dict, imps: dict, mps: dict, now: datetime) -> tuple[list[dict], dict]:
    from . import feuilles
    rep = refresh(con, now)
    try:
        sheets = feuilles.update(con, now)
    except Exception:
        log.exception("Feuilles de match en échec")
        sheets = {}
    rows = [p for c in ("PL", *FDO_COMPS) for p in db.kv_get(con, f"joueurs:{c}") or []]
    cal = calibration(con, now)
    db.kv_set(con, "joueurs_recalage", cal)
    # toutes les compétitions (demande de l'utilisateur, 16 décembre 2026 : proposer, et trouver le résultat ensuite ;
    # ESPN donne la feuille de match de toutes nos compétitions)
    items = picks(quotes, events, Squads(rows), imps, mps, now, sheets=sheets, cal=cal)
    rep["paris joueurs"] = {"classés": len(items), "rentables": sum(c["verdict"] == "rentable" for c in items), "feuilles de match": len(sheets), "nouveaux suivis": record(con, items, now),
                            "vérifiés": settle(con, now)}
    con.commit()
    return items, rep


def stat_chances(con, quotes: list, events: dict, imps: dict, mps: dict, now: datetime) -> dict:
    """{(match, joueur): (chance de marquer d'après sa saison, poids)} : sert à juger les cotes boostées sur les buteurs."""
    squads = Squads([p for c in ("PL", *FDO_COMPS) for p in db.kv_get(con, f"joueurs:{c}") or []])
    by, out = {}, {}
    for q in quotes:
        if q.market == "ANYTIME_GOALSCORER" and q.period == "FULL_TIME" and q.event in events and events[q.event]["start"] > now:
            by.setdefault(q.event, set()).add(q.outcome)
    for eid, keys in by.items():
        g = expected_goals((imps or {}).get(eid), (mps or {}).get(eid))
        if g is None:
            continue
        pair = squads.squads(events[eid]["home"], events[eid]["away"], {k[2:] for k in keys})
        for k in keys:
            hit = find(pair, k[2:])
            if hit and hit[0]["reg"] >= MIN_STARTS:
                out[(eid, k)] = (chances(hit[0], g[hit[1] == "A"])["ANYTIME_GOALSCORER"], W_STATS[hit[0]["src"]])
    return out
