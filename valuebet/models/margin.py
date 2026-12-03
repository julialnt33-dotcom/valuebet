"""Retrait de la marge du bookmaker : passer des cotes aux probabilités « justes ».

Probabilité implicite brute = 1 / cote. Leur somme dépasse 1 : l'excédent est la marge.
Trois méthodes de normalisation sont proposées :
- multiplicative : divise chaque probabilité brute par leur somme (simple, biaisée sur les outsiders) ;
- power : cherche k tel que somme(p_brute ** k) = 1 (corrige le biais favori/outsider) ;
- shin : modèle de Shin (1993), référence académique pour les marchés 1N2.
"""
from __future__ import annotations

import math
from typing import Sequence

from scipy.optimize import brentq


def implied_raw(odds: Sequence[float]) -> list[float]:
    return [1.0 / o for o in odds]


def overround(odds: Sequence[float]) -> float:
    """Marge totale du marché (0.06 = 6 %)."""
    return sum(implied_raw(odds)) - 1.0


def multiplicative(odds: Sequence[float]) -> list[float]:
    raw = implied_raw(odds)
    s = sum(raw)
    return [p / s for p in raw]


def power(odds: Sequence[float]) -> list[float]:
    raw = implied_raw(odds)
    if abs(sum(raw) - 1.0) < 1e-9:
        return raw
    f = lambda k: sum(p ** k for p in raw) - 1.0
    k = brentq(f, 0.5, 5.0)
    return [p ** k for p in raw]


def shin(odds: Sequence[float]) -> list[float]:
    raw = implied_raw(odds)
    s = sum(raw)
    if s <= 1.0:
        return [p / s for p in raw]

    def probs(z: float) -> list[float]:
        return [(math.sqrt(z * z + 4 * (1 - z) * p * p / s) - z) / (2 * (1 - z)) for p in raw]

    z = brentq(lambda z: sum(probs(z)) - 1.0, 0.0, 0.4)
    return probs(z)


METHODS = {"multiplicative": multiplicative, "power": power, "shin": shin}


def fair_probs(odds: Sequence[float], method: str = "power") -> list[float]:
    """Probabilités corrigées de la marge. Pour 2 issues, power et shin sont proches."""
    if len(odds) < 2 or any(o <= 1.0 for o in odds):
        raise ValueError(f"Cotes invalides : {odds}")
    try:
        return METHODS[method](odds)
    except (ValueError, RuntimeError):
        return multiplicative(odds)
