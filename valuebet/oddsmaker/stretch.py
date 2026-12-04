"""Correction du biais « outsider » d'OddsMaker, apprise sur les seuls résultats réels.

Un modèle de forces d'équipes régularisé (ce qui est nécessaire pour ne pas surréagir au bruit) rapproche les
équipes de la moyenne : il sous-estime l'écart de niveau entre un favori et un outsider. Les outsiders (et les
handicaps en leur faveur) paraissent alors trop souvent « intéressants ».

Correction : on étire l'écart de buts attendus entre les deux équipes d'un facteur (1 + s), sans changer le
nombre total de buts attendus :  log(λ/μ) → (1 + s)·log(λ/μ),  λ·μ inchangé.
Toutes les probabilités du match (résultat, handicaps, mi-temps, scores…) sont recalculées ensuite.

Apprentissage, sans aucune cote de bookmaker : chaque mois de la période d'apprentissage, le modèle est entraîné
avec le seul passé, puis on note ses buts attendus pour les matchs du mois et le score réel. On choisit le s qui
minimise la log loss du résultat (1N2) sur la première partie, et on ne le garde que s'il améliore aussi la
seconde partie, jamais vue pendant le choix.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from ..teams import match_team
from .model import Config, MatchModel, half_matrix

GRID = [round(x, 2) for x in np.arange(-0.10, 0.61, 0.05)]
MIN_GAIN = 0.001            # amélioration minimale de log loss sur la partie de contrôle
REFIT_DAYS = 7


def stretched(model: MatchModel, h: str, a: str, s: float):
    """MatchProbs avec l'écart entre les équipes étiré de (1 + s)."""
    from .markets import MatchProbs
    lam, mu = model.rates(h, a)
    if abs(s) > 1e-6:
        c, d = 0.5 * math.log(lam * mu), math.log(lam / mu) * (1 + s)
        lam, mu = math.exp(c + d / 2), math.exp(c - d / 2)
    m1 = half_matrix(lam * model.f1h, mu * model.f1a, model.rho1)
    m2 = half_matrix(lam * (1 - model.f1h), mu * (1 - model.f1a), model.rho2)
    base = model.match(h, a)          # tirs inchangés
    return MatchProbs(m1, m2, (lam * model.f1h, mu * model.f1a), (lam * (1 - model.f1h), mu * (1 - model.f1a)),
                      base.shots)


def _res_probs(lam, mu, f1h, f1a, rho1, rho2, s):
    if abs(s) > 1e-6:
        c, d = 0.5 * math.log(lam * mu), math.log(lam / mu) * (1 + s)
        lam, mu = math.exp(c + d / 2), math.exp(c - d / 2)
    m1 = half_matrix(lam * f1h, mu * f1a, rho1)
    m2 = half_matrix(lam * (1 - f1h), mu * (1 - f1a), rho2)
    n = m1.shape[0]
    d1 = np.subtract.outer(np.arange(n), np.arange(n))
    # loi de l'écart de buts de chaque mi-temps, puis somme des deux
    def margin(m):
        out = np.zeros(2 * n - 1)
        np.add.at(out, (d1 + n - 1).ravel(), m.ravel())
        return out
    tot = np.convolve(margin(m1), margin(m2))
    mid = 2 * (n - 1)
    return tot[mid + 1:].sum(), tot[mid], tot[:mid].sum()


def collect(frames: dict, cfg: Config, now: datetime, days: int = 420, step: int = 28) -> list:
    """(buts attendus, paramètres, résultat) de chaque match de la période, modèle entraîné sur le passé seul."""
    rows = []
    start = pd.Timestamp(now - timedelta(days=days))
    for df in frames.values():
        df = df.dropna(subset=["home", "away", "hg", "ag"]).sort_values("date")
        t = start
        while t < pd.Timestamp(now):
            nxt = t + pd.Timedelta(days=step)
            month = df[(df["date"] >= t) & (df["date"] < nxt)]
            if len(month):
                try:
                    m = MatchModel(cfg).fit(df, ref_date=t)
                except ValueError:
                    m = None
                if m is not None:
                    for _, r in month.iterrows():
                        if m.knows(r["home"]) and m.knows(r["away"]):
                            lam, mu = m.rates(r["home"], r["away"])
                            y = 0 if r["hg"] > r["ag"] else 1 if r["hg"] == r["ag"] else 2
                            rows.append((r["date"], lam, mu, m.f1h, m.f1a, m.rho1, m.rho2, y))
            t = nxt
    rows.sort(key=lambda x: x[0])
    return rows


def _ll(rows, s) -> float:
    tot = 0.0
    for _, lam, mu, f1h, f1a, r1, r2, y in rows:
        p = _res_probs(lam, mu, f1h, f1a, r1, r2, s)[y]
        tot -= math.log(max(p, 1e-9))
    return tot / max(1, len(rows))


def fit(frames: dict, cfg: Config, now: datetime) -> dict:
    rows = collect(frames, cfg, now)
    if len(rows) < 400:
        return {"s": 0.0, "n": len(rows), "raison": "pas assez de matchs"}
    cut = int(len(rows) * 0.65)
    learn, check = rows[:cut], rows[cut:]
    scores = {s: _ll(learn, s) for s in GRID}
    best = min(scores, key=scores.get)
    base_c, best_c = _ll(check, 0.0), _ll(check, best)
    keep = best != 0.0 and base_c - best_c >= MIN_GAIN
    return {"s": best if keep else 0.0, "s_testé": best, "n": len(rows), "n_contrôle": len(check),
            "log_loss_contrôle": {"sans correction": round(base_c, 4), "avec correction": round(best_c, 4)},
            "retenue": keep, "at": now.isoformat()}


def apply(con, events: dict, s: float, base: dict) -> dict:
    """Recalcule les MatchProbs des matchs avec la correction s (sinon renvoie `base` tel quel)."""
    if abs(s) < 1e-6:
        return base
    from . import service
    out = {}
    for eid, mp in base.items():
        e = events.get(eid)
        m = service.get(con, e["league"]) if e else None
        if m is None:
            out[eid] = mp
            continue
        h, a = match_team(e["home"], m.teams), match_team(e["away"], m.teams)
        try:
            out[eid] = stretched(m, h, a, s) if h and a and h != a else mp
        except Exception:
            out[eid] = mp
    return out
