"""Mesures de performance : qualité probabiliste (Brier, log loss, calibration) et rentabilité."""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np


def brier(probs: Sequence[float], outcomes: Sequence[int]) -> float | None:
    if not probs:
        return None
    p, y = np.asarray(probs, float), np.asarray(outcomes, float)
    return float(np.mean((p - y) ** 2))


def log_loss(probs: Sequence[float], outcomes: Sequence[int]) -> float | None:
    if not probs:
        return None
    p = np.clip(np.asarray(probs, float), 1e-6, 1 - 1e-6)
    y = np.asarray(outcomes, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def calibration(probs: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> list[dict]:
    """Par tranche de probabilité prédite : moyenne prédite vs fréquence observée."""
    out = []
    p, y = np.asarray(probs, float), np.asarray(outcomes, float)
    edges = np.linspace(0, 1, bins + 1)
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if m.sum() == 0:
            continue
        out.append({"bin": f"{lo:.0%}-{hi:.0%}", "predicted": float(p[m].mean()),
                    "observed": float(y[m].mean()), "n": int(m.sum())})
    return out


def max_drawdown(bankroll_curve: Sequence[float]) -> float:
    """Plus forte baisse relative depuis un sommet (0.15 = −15 %)."""
    peak, mdd = -math.inf, 0.0
    for v in bankroll_curve:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    return mdd


def betting_summary(bets: Iterable[dict], initial_bankroll: float) -> dict:
    """bets : dicts avec stake, odds, pnl, won (bool|None si remboursé), clv (optionnel)."""
    bets = list(bets)
    staked = sum(b["stake"] for b in bets)
    pnl = sum(b["pnl"] for b in bets)
    wins = sum(1 for b in bets if b["pnl"] > 0)
    losses = sum(1 for b in bets if b["pnl"] < 0)
    curve, bk = [initial_bankroll], initial_bankroll
    for b in bets:
        bk += b["pnl"]
        curve.append(bk)
    clvs = [b["clv"] for b in bets if b.get("clv") is not None]
    return {
        "n_bets": len(bets), "wins": wins, "losses": losses,
        "hit_rate": wins / max(1, wins + losses), "staked": round(staked, 2), "profit": round(pnl, 2),
        "yield": pnl / staked if staked else 0.0, "roi": pnl / initial_bankroll if initial_bankroll else 0.0,
        "max_drawdown": max_drawdown(curve), "avg_clv": float(np.mean(clvs)) if clvs else None,
        "avg_odds": float(np.mean([b["odds"] for b in bets])) if bets else None,
        "curve": [round(c, 2) for c in curve],
    }


def clv(taken_odds: float, closing_fair_prob: float | None) -> float | None:
    """Closing Line Value : cote prise × probabilité juste à la clôture − 1.
    Positive en moyenne => le système bat le marché, indépendamment de la chance."""
    if closing_fair_prob is None:
        return None
    return taken_odds * closing_fair_prob - 1.0
