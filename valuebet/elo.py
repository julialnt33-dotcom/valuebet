"""Matchs entre clubs de championnats différents (Ligue des champions) : modèle à partir des notes Elo de ClubElo.

OddsMaker apprend chaque championnat à partir de ses propres matchs : il ne sait pas comparer un club anglais à un
club français. Les notes Elo de ClubElo (https://clubelo.com, gratuites, citées comme source) placent tous les clubs
d'Europe sur une même échelle, mise à jour après chaque match, coupes d'Europe comprises.

Modèle (statistiques seules, aucune cote de bookmaker) :
    écart Δ = (Elo domicile − Elo extérieur) / 100
    buts attendus domicile  λ = exp(c + h/2 + k·Δ/2)
    buts attendus extérieur μ = exp(c − h/2 − k·Δ/2)
puis deux mi-temps de Poisson avec correction des petits scores (Dixon-Coles) : tous les paris qui se déduisent du
score sont calculés comme par OddsMaker.

c, h, k et la correction sont ajustés sur les matchs de 11 championnats européens des deux dernières saisons, avec
la note Elo de chaque équipe à la veille du match (pages datées de ClubElo). La qualité est mesurée sur le dernier
quart des matchs, jamais vu pendant l'ajustement, et comparée à Pinnacle à la clôture.
L'API de ClubElo refuse les serveurs de GitHub ; on lit donc les notes publiées dans la page du site.
"""
from __future__ import annotations

import html
import json
import logging
import math
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

import numpy as np
import requests

from .teams import normalize, same_team

log = logging.getLogger(__name__)
SITE = "https://clubelo.com/"
UA = {"User-Agent": "Mozilla/5.0 (compatible; valuebet; +https://github.com/julialnt33-dotcom/valuebet)"}
FD_CODES = {"E0": "ENG", "SP1": "ESP", "I1": "ITA", "D1": "GER", "F1": "FRA", "N1": "NED", "P1": "POR", "B1": "BEL",
            "T1": "TUR", "G1": "GRE", "SC0": "SCO"}
F1H = 0.45
DEFAULT = {"c": 0.30, "h": 0.25, "k": 0.33, "rho": -0.06, "n": 0}
_ROW = re.compile(r'<i>\s*Level (?P<lvl>\d+)|<tr><td class="l"><a href="/(?P<c>[A-Z]{3})">(?:(?!</tr>).)*?'
                  r'<span class="Ast">(?P<n>[^<]+)</span></a></td><td class="r">(?P<e>\d{3,4})</td>', re.S)

# Noms ClubElo -> noms usuels des bookmakers (les autres se reconnaissent seuls)
ALIASES = {"internazionale": "inter milan", "atletico": "atletico madrid", "psg": "paris saint germain",
           "paris sg": "paris saint germain", "man city": "manchester city", "man united": "manchester united",
           "bayern": "bayern munich", "dortmund": "borussia dortmund", "leverkusen": "bayer leverkusen",
           "gladbach": "borussia monchengladbach", "frankfurt": "eintracht frankfurt", "rb leipzig": "rb leipzig",
           "sporting": "sporting lisbon", "brugge": "club brugge", "bodoe glimt": "bodo glimt", "forest": "nottingham forest",
           "slavia praha": "slavia prague", "sparta praha": "sparta prague", "betis": "real betis", "psv": "psv",
           "salzburg": "rb salzburg", "crvena zvezda": "red star belgrade", "olympiakos": "olympiacos",
           "fenerbahce": "fenerbahce", "galatasaray": "galatasaray", "shakhtar": "shakhtar donetsk",
           "slovan bratislava": "slovan bratislava", "aek": "aek athens", "qarabag": "qarabag", "kairat": "kairat almaty"}


# ------------------------------------------------------------------ notes
def fetch(day: date | None = None) -> dict[str, dict]:
    """Notes publiées par ClubElo (page du jour, ou page datée) : {nom: {elo, country, level}}."""
    url = SITE + (f"{day:%Y-%m-%d}" if day else "")
    r = requests.get(url, headers=UA, timeout=120)
    r.raise_for_status()
    out, lvl = {}, None
    for m in _ROW.finditer(r.text):           # tableaux par pays de la page : « Level N » puis une ligne par club
        if m.group("lvl"):
            lvl = int(m.group("lvl"))
            continue
        name = html.unescape(m.group("n")).strip()
        if name and name not in out:
            out[name] = {"elo": float(m.group("e")), "country": m.group("c"), "level": lvl}
    if len(out) < 100:
        raise ValueError(f"page ClubElo illisible ({len(out)} clubs)")
    return out


def find(name: str, ratings: dict, country: str | None = None) -> str | None:
    """Nom ClubElo d'une équipe (nom des bookmakers ou de football-data)."""
    n = normalize(name)
    cands = [k for k, v in ratings.items() if not country or v["country"] == country]
    for k in cands:
        nk = normalize(k)
        if nk == n or ALIASES.get(nk) == n or (ALIASES.get(nk) and same_team(ALIASES[nk], name)):
            return k
    hits = [k for k in cands if same_team(k, name) or (ALIASES.get(normalize(k)) and same_team(ALIASES[normalize(k)], name))]
    toks = set(n.split())
    key = max(toks, key=len) if toks else ""
    if len(key) >= 5:          # ex. « ŠK Slovan Bratislava » : tout club dont le nom contient « bratislava »
        hits += [k for k in cands if key in normalize(k).split() and k not in hits]
    if not hits:
        return None
    # plusieurs candidats (« Slovan Bratislava » / « Slovan Liberec ») : le plus de mots en commun, puis le plus proche

    def score(k):
        nk = normalize(ALIASES.get(normalize(k), k))
        common = len(toks & set(nk.split()))
        return (common, SequenceMatcher(None, n, nk).ratio(), -(ratings[k].get("level") or 9))
    best = max(hits, key=score)
    # le mot le plus distinctif du nom (le plus long : « bratislava », pas « slovan ») doit se retrouver, sinon il
    # faut une forte ressemblance d'ensemble
    nb = normalize(ALIASES.get(normalize(best), best))
    if key and key not in nb.split() and SequenceMatcher(None, n, nb).ratio() < 0.75:
        return None
    return best
    return None


# ------------------------------------------------------------------ probabilités
def rates(p: dict, elo_h: float, elo_a: float) -> tuple[float, float]:
    d = (elo_h - elo_a) / 100.0
    return math.exp(p["c"] + p["h"] / 2 + p["k"] * d / 2), math.exp(p["c"] - p["h"] / 2 - p["k"] * d / 2)


def match_probs_from(p: dict, elo_h: float, elo_a: float):
    from .oddsmaker.markets import MatchProbs
    from .oddsmaker.model import half_matrix
    lam, mu = rates(p, elo_h, elo_a)
    r1, r2 = (lam * F1H, mu * F1H), (lam * (1 - F1H), mu * (1 - F1H))
    return MatchProbs(half_matrix(*r1, p["rho"]), half_matrix(*r2, p["rho"]), r1, r2)


def _res(p: dict, eh: float, ea: float) -> tuple[float, float, float]:
    mp = match_probs_from(p, eh, ea)
    return tuple(mp.prob("MATCH_RESULT", "FULL_TIME", "", o) for o in ("HOME", "DRAW", "AWAY"))


# ------------------------------------------------------------------ ajustement et contrôle
def history(frames: dict, snapshots: dict[date, dict]) -> list[tuple]:
    """Matchs passés avec la note Elo de chaque équipe à la veille : (date, elo_h, elo_a, buts h, buts a, pinnacle)."""
    days = sorted(snapshots)
    if not days:
        return []
    latest = snapshots[days[-1]]
    rows = []
    for code, df in frames.items():
        country = FD_CODES.get(code)
        df = df.dropna(subset=["home", "away", "hg", "ag"])
        names = {t: find(t, latest, country) for t in set(df["home"]) | set(df["away"])}   # une fois par équipe
        for _, r in df.iterrows():
            d = r["date"].date()
            i = np.searchsorted(np.array(days, dtype="datetime64[D]"), np.datetime64(d)) - 1
            if i < 0 or (d - days[i]).days > 20:
                continue
            snap = snapshots[days[i]]
            h, a = names.get(r["home"]), names.get(r["away"])
            if not h or not a or h not in snap or a not in snap:
                continue
            pin = None
            for cols in (("PSCH", "PSCD", "PSCA"), ("PSH", "PSD", "PSA"), ("AvgCH", "AvgCD", "AvgCA"), ("AvgH", "AvgD", "AvgA")):
                try:
                    o = [float(r[c]) for c in cols]
                    if any(math.isnan(x) or x <= 1 for x in o):
                        continue
                    s = sum(1 / x for x in o)
                    pin = tuple((1 / x) / s for x in o)
                    break
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    continue
            rows.append((d, snap[h]["elo"], snap[a]["elo"], int(r["hg"]), int(r["ag"]), pin))
    rows.sort(key=lambda x: x[0])
    return rows


def fit(rows: list[tuple]) -> dict:
    """Ajuste c, h, k (vraisemblance de Poisson des scores) puis la correction des petits scores ; contrôle à part."""
    from scipy.optimize import minimize, minimize_scalar
    if len(rows) < 1500:
        return dict(DEFAULT, n=len(rows), raison="pas assez de matchs")
    cut = int(len(rows) * 0.75)
    learn, check = rows[:cut], rows[cut:]
    d = np.array([(r[1] - r[2]) / 100 for r in learn])
    hg, ag = np.array([r[3] for r in learn]), np.array([r[4] for r in learn])

    def nll(x):
        c, h, k = x
        ll = c + h / 2 + k * d / 2
        lm = c - h / 2 - k * d / 2
        return -(hg * ll - np.exp(ll) + ag * lm - np.exp(lm)).sum()
    x = minimize(nll, np.array([0.3, 0.25, 0.3]), method="BFGS").x
    p = {"c": float(x[0]), "h": float(x[1]), "k": float(x[2]), "rho": 0.0}

    def res_ll(rho, rws):
        q = dict(p, rho=rho)
        tot = 0.0
        for _, eh, ea, g1, g2, _ in rws:
            pr = _res(q, eh, ea)[0 if g1 > g2 else 1 if g1 == g2 else 2]
            tot -= math.log(max(pr, 1e-9))
        return tot / len(rws)
    sub = learn[-3000:]
    p["rho"] = float(minimize_scalar(lambda r: res_ll(r, sub), bounds=(-0.2, 0.1), method="bounded").x)

    ll_elo = res_ll(p["rho"], check)
    pins = [r for r in check if r[5]]
    ll_pin = -sum(math.log(max(r[5][0 if r[3] > r[4] else 1 if r[3] == r[4] else 2], 1e-9)) for r in pins) / max(1, len(pins))
    ll_elo_same = res_ll(p["rho"], pins) if pins else None
    freq = np.bincount([0 if r[3] > r[4] else 1 if r[3] == r[4] else 2 for r in learn], minlength=3) / len(learn)
    ll_base = -sum(math.log(freq[0 if r[3] > r[4] else 1 if r[3] == r[4] else 2]) for r in check) / len(check)
    p.update({"n": len(rows), "n_contrôle": len(check),
              "log_loss_1n2": {"Elo": round(ll_elo, 4), "fréquences seules": round(ll_base, 4),
                               "Elo (mêmes matchs que Pinnacle)": round(ll_elo_same, 4) if ll_elo_same else None,
                               "marché (Pinnacle, sinon moyenne des bookmakers)": round(ll_pin, 4) if pins else None}})
    return p


def snapshots(start: date, end: date, step_days: int = 14) -> dict[date, dict]:
    out, d = {}, start
    while d <= end:
        try:
            out[d] = fetch(d)
        except Exception as e:
            log.warning("ClubElo %s : %s", d, e)
        d += timedelta(days=step_days)
    return out


# ------------------------------------------------------------------ service
def ensure_history(codes=None) -> int:
    """Télécharge les fichiers d'historique manquants (3 dernières saisons). Le dossier vient du cache de GitHub,
    qui n'est sauvé qu'en fin de tâche réussie : après une tâche interrompue, des fichiers peuvent manquer alors que
    l'entretien du jour est noté comme fait. Ne fait aucune requête quand tout est là."""
    from pathlib import Path
    from .config import settings
    from .sources import football_data
    seasons = settings.history_seasons[-3:]
    d = Path(settings.history_dir)
    n = 0
    for code in codes or list(FD_CODES) + ["F2"]:
        if all((d / f"{code}_{s}.csv").exists() for s in seasons):
            continue
        football_data.download(code, seasons=seasons, force_current=False)
        n += 1
    return n


def daily(con, now: datetime, weekly_fit: bool = True) -> dict:
    """Notes du jour (chaque jour) et réajustement du modèle (chaque semaine)."""
    from . import db
    from .sources import football_data
    rep = {}
    r = db.kv_get(con, "elo_ratings") or {}
    if r.get("day") != f"{now:%Y-%m-%d}":
        try:
            clubs = fetch()
            db.kv_set(con, "elo_ratings", {"day": f"{now:%Y-%m-%d}", "clubs": {k: [v["elo"], v["country"], v["level"]]
                                                                              for k, v in clubs.items()}})
            rep["notes"] = len(clubs)
        except Exception as e:
            rep["notes"] = f"erreur : {e}"
    from .config import settings
    seasons = settings.history_seasons[-3:]
    try:                    # saison en cours des 11 championnats : fiches équipes à jour et ajustement hebdomadaire
        for code in FD_CODES:
            football_data.download(code, seasons=seasons[-1:])
    except Exception as e:
        rep["historique"] = f"erreur : {e}"
    p = db.kv_get(con, "elo_params") or {}
    if weekly_fit and (not p.get("at") or datetime.fromisoformat(p["at"]) < now - timedelta(days=7)):
        try:
            frames = {}
            for code in FD_CODES:
                football_data.download(code, seasons=seasons, force_current=False)
                df = football_data.load(code)
                if len(df):
                    frames[code] = df[df["date"] >= now - timedelta(days=500)]
            snaps = snapshots((now - timedelta(days=500)).date(), (now - timedelta(days=1)).date())
            q = fit(history(frames, snaps))
            if q.get("raison"):               # données manquantes (site injoignable) : on garde l'ajustement précédent
                rep["ajustement"] = f"reporté : {q.get('n') or 0} matchs seulement"
            else:
                q["at"] = now.isoformat()
                db.kv_set(con, "elo_params", q)
                rep["ajustement"] = {k: v for k, v in q.items() if k != "at"}
        except Exception as e:
            log.exception("Elo : ajustement en échec")
            rep["ajustement"] = f"erreur : {e}"
    return rep


def ratings(con) -> dict:
    r = (db_get(con, "elo_ratings") or {}).get("clubs") or {}
    return {k: {"elo": v[0], "country": v[1], "level": v[2]} for k, v in r.items()}


def db_get(con, key):
    from . import db
    return db.kv_get(con, key)


ELO_LEAGUES = ("soccer_uefa_champs_league", "soccer_uefa_europa_league", "soccer_uefa_europa_conference_league",
               "soccer_spain_copa_del_rey", "soccer_italy_coppa_italia", "soccer_england_efl_cup", "soccer_fa_cup",
               "soccer_france_coupe_de_france", "soccer_germany_dfb_pokal")


def match_probs(con, events: dict, leagues: tuple = ELO_LEAGUES) -> dict:
    """{event: MatchProbs} des matchs de coupe d'Europe dont les deux clubs ont une note Elo."""
    p = db_get(con, "elo_params") or DEFAULT
    rt = ratings(con)
    out = {}
    if not rt:
        return out
    for eid, e in events.items():
        if e["league"] not in leagues:
            continue
        h, a = find(e["home"], rt), find(e["away"], rt)
        if h and a and h != a:
            mp = match_probs_from(p, rt[h]["elo"], rt[a]["elo"])
            mp.elo = (h, round(rt[h]["elo"]), a, round(rt[a]["elo"]))
            # le modèle n'est ajusté et contrôlé que sur les clubs des 11 championnats suivis : ailleurs (Norvège,
            # Azerbaïdjan…), la note Elo repose sur peu de matchs européens et le modèle n'est pas validé
            mp.elo_ok = {rt[h]["country"], rt[a]["country"]} <= set(FD_CODES.values())
            out[eid] = mp
    return out
