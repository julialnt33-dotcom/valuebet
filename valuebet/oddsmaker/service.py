"""OddsMaker dans ValueBet : entraînement quotidien, réglage hebdomadaire, cotes des matchs à venir.

Appelé par cloud.py :
  - `daily(con)` une fois par jour (après le téléchargement de l'historique) : réentraîne un modèle par compétition
    avec le réglage en vigueur ; une fois par semaine, cherche un meilleur réglage sur les matchs récents
    (champion / challenger) et revient au réglage précédent si les cotes figées en conditions réelles se sont
    dégradées depuis le changement ;
  - `match_probs(con, events)` à chaque passage : les probabilités de tous les paris des matchs à venir ;
  - `cotes_publiees(...)` : les cotes justes d'OddsMaker, publiées sur le site.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta

import pandas as pd

from .. import db
from ..config import LEAGUES
from ..teams import match_team
from . import tracker
from .model import Config, MatchModel

log = logging.getLogger("valuebet.oddsmaker")

# Réglage choisi par le test sur le passé (réglé sur 2016-2018, 7 championnats) ; il évolue ensuite seul chaque semaine.
DEFAULT_CFG = {"half_life": 240.0, "alpha": 0.5, "l2": 0.06, "promo": -0.15, "window_days": 900.0}
# Poids a priori du modèle face au marché, par type de pari. Test du 20 décembre 2026 sur 12 442 matchs (août 2024 à décembre
# 2026, modèle entraîné sur le seul passé) : ajouté au marché, le modèle n'améliore ni le résultat (log loss 0,5808 sans lui,
# 0,5817 avec 20 %) ni le plus/moins 2,5 (0,6748 contre 0,6752), ni les handicaps. Poids minimes. Le premier test, sur la seule
# saison 2018-2019, donnait 20 % sur les buts. Mi-temps, scores et déroulé viennent du même modèle de buts et n'ont pas de cotes
# historiques pour le mesurer : même prudence. L'auto-contrôle les ajuste en conditions réelles, au rythme des matchs.
PRIOR_WEIGHTS: dict[str, float] = {
    "résultat · match": 0.02, "handicaps et écarts · match": 0.02, "buts · match": 0.05,
    "résultat · 1re mi-temps": 0.05, "buts · 1re mi-temps": 0.05, "scores et combinés · match": 0.05,
    "déroulé du match · match": 0.05, "tirs · match": 0.25,
}
BACKTEST = {
    "saison": "2018-2019", "championnats": ["Ligue 1", "Ligue 2", "Premier League", "Championship", "Liga",
                                            "Serie A", "Bundesliga"], "matchs": 2735,
    "log_loss_1n2": {"OddsMaker": 1.0003, "ancien modèle": 1.0079, "Pinnacle ouverture": 0.9867,
                     "Pinnacle clôture": 0.9854, "bookmakers grand public": 0.9867, "fréquences seules": 1.0736},
    "log_loss_plus_moins_2_5": {"OddsMaker": 0.6827, "ancien modèle": 0.6983, "marché moyen": 0.6775,
                                "marché + 20 % OddsMaker": 0.6770},
    "log_loss_mi_temps": {"OddsMaker": 1.0453, "fréquences seules": 1.0750},
    "apport_des_tirs": {"1N2 sans les tirs": 1.0023, "plus/moins 2,5 sans les tirs": 0.6924},
    "phrase": ("Saison 2018-2019, 2 735 matchs jamais vus pendant le réglage : OddsMaker fait mieux que l'ancien modèle de buts "
               "(résultat 1,000 contre 1,008 ; plus/moins 2,5 buts 0,683 contre 0,698), mais moins bien que le marché (0,987 et "
               "0,678). Test refait en décembre 2026 sur 12 442 matchs, d'août 2024 à décembre 2026 : ajouté au marché, il "
               "n'améliore ni le résultat ni le nombre de buts. Son poids face à Pinnacle est donc de 2 à 5 %, et ne montera "
               "que si ses résultats réels le justifient sur beaucoup de matchs."),
}
TUNE_EVERY_DAYS = 7
TUNE_BUDGET_S = 240     # le réglage hebdomadaire ne doit pas retarder les relevés de cotes de plus de 4 min

_MODELS: dict[str, MatchModel] = {}


def config(con) -> Config:
    return Config.from_dict(db.kv_get(con, "om_cfg") or DEFAULT_CFG)


def version(cfg: Config) -> str:
    return "om-" + hashlib.sha1(json.dumps(cfg.to_dict(), sort_keys=True).encode()).hexdigest()[:8]


def get(con, league: str) -> MatchModel | None:
    if league not in _MODELS:
        d = db.kv_get(con, f"om_model:{league}")
        if not d:
            return None
        _MODELS[league] = MatchModel.from_dict(d)
    return _MODELS[league]


def _frames(leagues: list[str]) -> dict[str, pd.DataFrame]:
    from ..sources import football_data
    out = {}
    for lg in leagues:
        code = LEAGUES.get(lg, {}).get("fd")
        if code and code != "DEMO":
            df = football_data.load(code)
            if len(df) >= 150:
                out[lg] = df
    return out


def daily(con, leagues: list[str], now: datetime) -> dict:
    report = {}
    frames = _frames(leagues)
    rep_tune = weekly_tune(con, frames, now)
    if rep_tune:
        report["réglage"] = rep_tune
    cfg = config(con)
    for lg, df in frames.items():
        try:
            m = MatchModel(cfg).fit(df, ref_date=now)
        except Exception as e:
            report[lg] = f"erreur : {e}"
            continue
        _MODELS[lg] = m
        db.kv_set(con, f"om_model:{lg}", m.to_dict())
        report[lg] = f"{m.n_train} matchs"
    db.kv_set(con, "om_version", version(cfg))
    db.kv_set(con, "om_backtest", BACKTEST)
    return report


def weekly_tune(con, frames: dict, now: datetime) -> str | None:
    """Champion / challenger, une fois par semaine, sur les matchs de l'année écoulée."""
    from dataclasses import replace
    from .tune import GRID, MIN_GAIN, objective, walk_forward
    last = db.kv_get(con, "om_tuned_at")
    if last and datetime.fromisoformat(last) > now - timedelta(days=TUNE_EVERY_DAYS):
        return None
    db.kv_set(con, "om_tuned_at", now.isoformat())
    if not frames:
        return None
    rollback = _live_rollback(con)
    if rollback:
        return rollback
    cur = config(con)
    start, end = now - timedelta(days=330), now
    t0 = time.time()

    def ev(c):
        return objective([walk_forward(df, c, start, end, step_days=21) for df in frames.values()])
    base = ev(cur)
    # un seul réglage étudié par semaine (à tour de rôle), deux valeurs voisines : le calcul reste court
    keys = list(GRID)
    k = keys[int(db.kv_get(con, "om_tune_turn", 0)) % len(keys)]
    db.kv_set(con, "om_tune_turn", int(db.kv_get(con, "om_tune_turn", 0)) + 1)
    vals = sorted(GRID[k], key=lambda v: abs(v - getattr(cur, k)))
    best, best_s = cur, base
    for v in vals[1:3]:
        if time.time() - t0 > TUNE_BUDGET_S:
            break
        c = replace(cur, **{k: float(v)})
        s = ev(c)
        if s < best_s - MIN_GAIN:
            best, best_s = c, s
    if best is cur:
        return f"réglage conservé ({k} testé, {base:.4f})"
    hist = db.kv_get(con, "om_cfg_hist") or []
    hist.append({"at": now.isoformat(), "from": cur.to_dict(), "to": best.to_dict(), "gain": round(base - best_s, 4)})
    db.kv_set(con, "om_cfg_hist", hist[-20:])
    db.kv_set(con, "om_cfg", best.to_dict())
    return f"nouveau réglage : {k} = {getattr(best, k)} (critère {base:.4f} → {best_s:.4f})"


def _live_rollback(con) -> str | None:
    """Si les cotes figées de la version en vigueur font nettement moins bien que celles de la version d'avant
    (mêmes types de paris, au moins 400 paris vérifiés chacune), on revient au réglage précédent."""
    hist = db.kv_get(con, "om_cfg_hist") or []
    if not hist:
        return None
    cur_v, prev_v = version(config(con)), version(Config.from_dict(hist[-1]["from"]))
    rows = db.rows(con, "SELECT version, market, p_model, won FROM om_pred WHERE won IS NOT NULL AND version IN (?,?)",
                   (cur_v, prev_v))
    a = [(r["p_model"], r["won"]) for r in rows if r["version"] == cur_v]
    b = [(r["p_model"], r["won"]) for r in rows if r["version"] == prev_v]
    if len(a) < 400 or len(b) < 400:
        return None
    la, lb = tracker._ll(*zip(*a)), tracker._ll(*zip(*b))
    if la > lb + 0.01:
        db.kv_set(con, "om_cfg", hist[-1]["from"])
        hist.append({"at": datetime.utcnow().isoformat(), "from": hist[-1]["to"], "to": hist[-1]["from"], "retour": True})
        db.kv_set(con, "om_cfg_hist", hist[-20:])
        return f"retour au réglage précédent (log loss réelle {la:.4f} contre {lb:.4f})"
    return None


def match_probs(con, events: dict) -> dict:
    """{event: MatchProbs} pour les matchs dont les deux équipes sont connues du modèle de leur compétition."""
    out = {}
    for eid, e in events.items():
        m = get(con, e["league"])
        if m is None:
            continue
        h, a = match_team(e["home"], m.teams), match_team(e["away"], m.teams)
        if h and a and h != a:
            try:
                out[eid] = m.match(h, a)
            except Exception:
                continue
    return out


MAIN = [("MATCH_RESULT", "FULL_TIME", "", "HOME", "1"), ("MATCH_RESULT", "FULL_TIME", "", "DRAW", "N"),
        ("MATCH_RESULT", "FULL_TIME", "", "AWAY", "2"), ("OVER_UNDER", "FULL_TIME", "2.5", "OVER", "+2,5"),
        ("OVER_UNDER", "FULL_TIME", "2.5", "UNDER", "−2,5"), ("BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "YES", "2 marquent"),
        ("HALF_TIME_RESULT", "FIRST_HALF", "", "HOME", "MT 1"), ("HALF_TIME_RESULT", "FIRST_HALF", "", "DRAW", "MT N"),
        ("HALF_TIME_RESULT", "FIRST_HALF", "", "AWAY", "MT 2")]


def published(con, events: dict, mps: dict, nv_ref: dict | None = None, limit: int = 60) -> list[dict]:
    """Cotes justes d'OddsMaker des prochains matchs (affichées sur le site), avec Pinnacle à côté quand il existe."""
    rows = []
    for eid, mp in sorted(mps.items(), key=lambda kv: events[kv[0]]["start"])[:limit]:
        e = events[eid]
        lam = mp.r1[0] + mp.r2[0]
        mu = mp.r1[1] + mp.r2[1]
        cotes = {}
        for market, period, line, outcome, short in MAIN:
            p = mp.prob(market, period, line, outcome, e["home"], e["away"])
            ref = (nv_ref or {}).get((eid, "MATCH_RESULT" if market == "HALF_TIME_RESULT" else market, period, line, outcome))
            cotes[short] = {"cote": round(1 / p, 2) if p else None, "pinnacle": round(1 / ref, 2) if ref else None}
        rows.append({"event": eid, "match": f"{e['home']} – {e['away']}", "league": e["league"],
                     "start": e["start"].isoformat(), "buts_attendus": [round(lam, 2), round(mu, 2)], "cotes": cotes})
    return rows
