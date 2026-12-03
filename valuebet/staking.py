"""Gestion de bankroll : Kelly fractionné, mise fixe, mise proportionnelle à la confiance.

Règles de sécurité appliquées à toutes les méthodes :
- plafond par pari (MAX_STAKE_PCT de la bankroll) ;
- plafond d'exposition quotidienne : si la somme dépasse, toutes les mises sont réduites au prorata ;
- aucune martingale : la mise ne dépend jamais des pertes précédentes, seulement de la bankroll actuelle.
"""
from __future__ import annotations

import math


def value_pct(prob: float, odds: float) -> float:
    """Value = probabilité estimée × cote − 1 (0.26 = +26 %)."""
    return prob * odds - 1.0


def kelly_fraction(prob: float, odds: float) -> float:
    """Fraction de Kelly complète f* = (p·o − 1) / (o − 1). Négative => pas de pari."""
    if odds <= 1.0:
        return 0.0
    return max(0.0, (prob * odds - 1.0) / (odds - 1.0))


def log_growth(prob: float, odds: float, f: float) -> float:
    """Croissance logarithmique espérée de la bankroll pour une mise f (critère de classement)."""
    if f <= 0:
        return 0.0
    if f >= 1:
        return -math.inf
    return prob * math.log(1 + f * (odds - 1)) + (1 - prob) * math.log(1 - f)


CONF_MULT = {"élevée": 1.0, "moyenne": 0.6, "faible": 0.0}


def stake(prob: float, odds: float, bankroll: float, confidence: str, method: str = "kelly",
          kelly_mult: float = 0.25, max_pct: float = 0.02) -> float:
    cmult = CONF_MULT.get(confidence, 0.0)
    if method == "flat":
        frac = max_pct / 2 if cmult > 0 else 0.0
    elif method == "confidence":
        frac = max_pct * cmult
    else:
        frac = kelly_fraction(prob, odds) * kelly_mult * cmult
    frac = min(frac, max_pct)
    return round(bankroll * frac, 2)


def cap_exposure(stakes: list[float], bankroll: float, max_daily_pct: float) -> list[float]:
    total = sum(stakes)
    cap = bankroll * max_daily_pct
    if total <= cap or total == 0:
        return stakes
    k = cap / total
    return [round(s * k, 2) for s in stakes]
