"""Marchés de paris : règlement d'une sélection à partir d'une matrice de scores.

Une sélection est identifiée par (market, selection, line) :
  h2h    : home | draw | away
  dc     : 1X | X2 | 12              (double chance)
  dnb    : home | away               (Draw No Bet, remboursé si nul)
  totals : over | under, line = 2.5  (lignes entières et asiatiques gérées : remboursement / demi-mise)
  spreads: home | away, line = handicap appliqué à l'équipe choisie (handicap asiatique)
  btts   : yes | no                  (les deux équipes marquent)
  team_totals : home_over | home_under | away_over | away_under, line

Pour les lignes avec remboursement possible, la « probabilité effective » vaut 1 / cote juste,
où la cote juste annule l'espérance de gain.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

LABELS = {
    "h2h": "Résultat 1N2", "dc": "Double chance", "dnb": "Draw No Bet", "totals": "Plus/Moins buts",
    "spreads": "Handicap asiatique", "btts": "Les deux équipes marquent", "team_totals": "Total de buts équipe",
}
SEL_LABELS = {"home": "Domicile", "away": "Extérieur", "draw": "Nul", "over": "Plus de", "under": "Moins de",
              "yes": "Oui", "no": "Non", "1X": "1X", "X2": "X2", "12": "12"}


@dataclass(frozen=True)
class SelKey:
    market: str
    selection: str
    line: float | None = None

    def label(self, home: str = "Domicile", away: str = "Extérieur") -> str:
        s = self.selection
        ln = lambda x, sign=False: (f"{x:+g}" if sign else f"{x:g}").replace(".", ",")
        if self.market in ("h2h", "dnb", "spreads"):
            name = {"home": home, "away": away, "draw": "Nul"}[s]
            if self.market == "spreads":
                return f"{name} {ln(self.line, True)}"
            return name + (" (remboursé si nul)" if self.market == "dnb" else "")
        if self.market == "totals":
            return f"{SEL_LABELS[s]} {ln(self.line)} buts"
        if self.market == "team_totals":
            team, side = s.split("_")
            return f"{home if team == 'home' else away} : {SEL_LABELS[side]} {ln(self.line)}"
        if self.market == "btts":
            return f"Les deux marquent : {SEL_LABELS[s]}"
        return SEL_LABELS.get(s, s)


def _split_line(line: float) -> list[float]:
    """Ligne asiatique en quart (ex. 2.25) -> deux demi-mises (2.0 et 2.5)."""
    if abs((line * 4) % 2) == 1:  # quart de ligne
        return [line - 0.25, line + 0.25]
    return [line]


def _settle_margin(diff: np.ndarray, line: float) -> np.ndarray:
    """Résultat par score pour un pari « diff + line > 0 » : 1 gagné, 0 remboursé, -1 perdu."""
    parts = _split_line(line)
    out = np.zeros_like(diff, dtype=float)
    for p in parts:
        v = diff + p
        out += np.where(v > 1e-9, 1.0, np.where(v < -1e-9, -1.0, 0.0))
    return out / len(parts)


def settlement_grid(key: SelKey, size: int) -> np.ndarray:
    """Grille (size x size) du résultat du pari pour chaque score : valeur dans [-1, 1]."""
    h, a = np.meshgrid(np.arange(size), np.arange(size), indexing="ij")
    tot = h + a
    m, s, line = key.market, key.selection, key.line
    win = lambda cond: np.where(cond, 1.0, -1.0)
    if m == "h2h":
        return win({"home": h > a, "draw": h == a, "away": h < a}[s])
    if m == "dc":
        return win({"1X": h >= a, "X2": h <= a, "12": h != a}[s])
    if m == "dnb":
        return _settle_margin(h - a if s == "home" else a - h, 0.0)
    if m == "totals":
        return _settle_margin(tot if s == "over" else -tot, -line if s == "over" else line)
    if m == "team_totals":
        team, side = s.split("_")
        g = h if team == "home" else a
        return _settle_margin(g if side == "over" else -g, -line if side == "over" else line)
    if m == "spreads":
        return _settle_margin(h - a if s == "home" else a - h, line)
    if m == "btts":
        both = (h > 0) & (a > 0)
        return win(both if s == "yes" else ~both)
    raise ValueError(f"Marché inconnu : {key}")


def outcome_probs(key: SelKey, matrix: np.ndarray) -> dict[str, float]:
    """Probabilités de gain total, demi-gain, remboursement, demi-perte, perte."""
    g = settlement_grid(key, matrix.shape[0])
    return {
        "win": float(matrix[g > 0.75].sum()), "half_win": float(matrix[(g > 0.25) & (g <= 0.75)].sum()),
        "push": float(matrix[np.abs(g) <= 0.25].sum()),
        "half_loss": float(matrix[(g < -0.25) & (g >= -0.75)].sum()), "loss": float(matrix[g < -0.75].sum()),
    }


def fair_odds_from_matrix(key: SelKey, matrix: np.ndarray) -> float:
    """Cote qui annule l'espérance : o - 1 = (demi_perte/2 + perte) / (gain + demi_gain/2)."""
    p = outcome_probs(key, matrix)
    up = p["win"] + p["half_win"] / 2
    down = p["half_loss"] / 2 + p["loss"]
    if up <= 1e-9:
        return float("inf")
    return 1.0 + down / up


def expected_value(key: SelKey, matrix: np.ndarray, odds: float) -> float:
    p = outcome_probs(key, matrix)
    return p["win"] * (odds - 1) + p["half_win"] * (odds - 1) / 2 - p["half_loss"] / 2 - p["loss"]


def model_selections(lines_totals=(0.5, 1.5, 2.5, 3.5, 4.5)) -> list[SelKey]:
    """Sélections que le modèle sait évaluer sans cote (pour la page match)."""
    keys = [SelKey("h2h", s) for s in ("home", "draw", "away")]
    keys += [SelKey("dc", s) for s in ("1X", "X2", "12")]
    keys += [SelKey("dnb", s) for s in ("home", "away")]
    keys += [SelKey("btts", s) for s in ("yes", "no")]
    for l in lines_totals:
        keys += [SelKey("totals", "over", l), SelKey("totals", "under", l)]
    for l in (0.5, 1.5, 2.5):
        keys += [SelKey("team_totals", f"{t}_{s}", l) for t in ("home", "away") for s in ("over", "under")]
    return keys


# Groupes d'issues complémentaires (pour retirer la marge d'un marché)
def complement_group(key: SelKey) -> list[SelKey]:
    m, s, l = key.market, key.selection, key.line
    if m == "h2h":
        return [SelKey("h2h", x) for x in ("home", "draw", "away")]
    if m in ("dnb", "spreads"):
        other = {"home": "away", "away": "home"}[s]
        ol = -l if (m == "spreads" and l is not None) else l
        pair = {s: key, other: SelKey(m, other, ol)}
        return [pair["home"], pair["away"]]
    if m == "totals":
        return [SelKey(m, "over", l), SelKey(m, "under", l)]
    if m == "team_totals":
        team = s.split("_")[0]
        return [SelKey(m, f"{team}_over", l), SelKey(m, f"{team}_under", l)]
    if m == "btts":
        return [SelKey(m, "yes"), SelKey(m, "no")]
    return [key]
