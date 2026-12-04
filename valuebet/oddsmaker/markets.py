"""Probabilité de chaque pari à partir des deux mi-temps simulées par le modèle.

`MatchProbs.prob(market, period, line, outcome, home, away)` couvre les paris relevés chez Betclic, Winamax et
Unibet qui se déduisent du score : résultat, buts, scores exacts, handicaps (européen et asiatique), écart de
buts, mi-temps/fin de match, paris « mi-temps » et « 2e mi-temps », 1re/dernière équipe à marquer, mi-temps la
plus prolifique, gagne une/les deux mi-temps, marque dans les deux mi-temps, pair/impair, nombre de tirs.
Renvoie None quand le pari ne se calcule pas (joueurs, quarts de ligne asiatiques, libellé inconnu).
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

import numpy as np

from ..board_engine import model_prob as _base_prob
from ..teams import same_team
from .model import nb_pmf

# Paris que la grille des scores d'une période suffit à calculer (délégués au calcul existant de ValueBet)
SIMPLE = {"MATCH_RESULT", "DOUBLE_CHANCE", "DRAW_NO_BET", "BOTH_TEAMS_TO_SCORE", "OVER_UNDER", "HOME_OVER_UNDER",
          "AWAY_OVER_UNDER", "HOME_CLEAN_SHEET", "AWAY_CLEAN_SHEET", "HOME_WIN_TO_NIL", "AWAY_WIN_TO_NIL",
          "CORRECT_SCORE", "EXACT_TOTAL_GOALS", "HOME_EXACT_GOALS", "AWAY_EXACT_GOALS", "RESULT_OVER_UNDER",
          "RESULT_BOTH_TEAMS_TO_SCORE"}


def _conv(m1: np.ndarray, m2: np.ndarray) -> np.ndarray:
    """Grille du score final = somme des scores des deux mi-temps (indépendantes)."""
    n = m1.shape[0]
    out = np.zeros((2 * n - 1, 2 * n - 1))
    for i in range(n):
        for j in range(n):
            if m1[i, j] > 1e-12:
                out[i:i + n, j:j + n] += m1[i, j] * m2
    return out[:n + 2, :n + 2] / out[:n + 2, :n + 2].sum()


def _res(i, j) -> str:
    return "HOME" if i > j else "AWAY" if i < j else "DRAW"


class MatchProbs:
    def __init__(self, m1: np.ndarray, m2: np.ndarray, r1: tuple, r2: tuple, shots: dict | None = None):
        self.m1, self.m2, self.r1, self.r2 = m1, m2, r1, r2
        self.ft = _conv(m1, m2)
        self.shots = shots or {}
        self._cache: dict = {}

    # --------------------------------------------------------------- outils
    def grid(self, period: str) -> np.ndarray | None:
        return {"FULL_TIME": self.ft, "FIRST_HALF": self.m1, "SECOND_HALF": self.m2}.get(period or "FULL_TIME")

    def _margins(self, m: np.ndarray) -> dict[int, float]:
        i, j = np.indices(m.shape)
        d = (i - j).ravel()
        return {int(k): float(m.ravel()[d == k].sum()) for k in np.unique(d)}

    def _half_res(self, m: np.ndarray) -> dict[str, float]:
        i, j = np.indices(m.shape)
        return {"HOME": float(m[i > j].sum()), "DRAW": float(m[i == j].sum()), "AWAY": float(m[i < j].sum())}

    def _total(self, m: np.ndarray) -> np.ndarray:
        i, j = np.indices(m.shape)
        t = (i + j).ravel()
        return np.bincount(t, m.ravel())

    # --------------------------------------------------------------- calcul
    def prob(self, market: str, period: str, line: str, outcome: str, home: str = "", away: str = "") -> float | None:
        key = (market, period, line, outcome)
        if key not in self._cache:
            try:
                p = self._prob(market, period or "FULL_TIME", line or "", outcome or "", home, away)
            except (ValueError, IndexError, KeyError, ZeroDivisionError):
                p = None
            self._cache[key] = None if p is None or not (0 < p < 1) else float(p)
        return self._cache[key]

    def _prob(self, market, period, line, outcome, home, away):
        if market == "HALF_TIME_RESULT":
            market, period = "MATCH_RESULT", "FIRST_HALF"
        if market == "HALF_TIME_OVER_UNDER":
            market, period = "OVER_UNDER", "FIRST_HALF"
        m = self.grid(period)
        if m is None:
            return None
        if market in SIMPLE:
            return _base_prob(market, "FULL_TIME", line, outcome, m)

        if market == "ASIAN_HANDICAP":
            L = float(line)
            if abs(L * 4 - round(L * 4)) > 1e-9 or round(L * 4) % 2 == 1:
                return None                 # quart de ligne (−0,25, −0,75…) : mise partagée, non traité
            mg = self._margins(m)
            sign = 1 if outcome == "HOME" else -1 if outcome == "AWAY" else None
            if sign is None:
                return None
            win = sum(p for d, p in mg.items() if sign * d + L > 1e-9)
            lose = sum(p for d, p in mg.items() if sign * d + L < -1e-9)
            return win / (win + lose)       # remboursé si égalité : probabilité équivalente (comme « remboursé si nul »)

        if market == "EUROPEAN_HANDICAP":
            L = float(line)
            mg = self._margins(m)
            return sum(p for d, p in mg.items() if _res(d + L, 0) == outcome)

        if market == "WINNING_MARGIN":
            return self._winning_margin(m, outcome, home, away)

        if market == "HALF_TIME_FULL_TIME" and outcome.startswith("hf:"):
            ht, ft = outcome[3:].split("|")
            return self._htft().get((ht, ft))

        if market in ("HOME_WIN_BOTH_HALVES", "AWAY_WIN_BOTH_HALVES", "HOME_WIN_EITHER_HALF", "AWAY_WIN_EITHER_HALF"):
            side = "HOME" if market.startswith("HOME") else "AWAY"
            p1, p2 = self._half_res(self.m1)[side], self._half_res(self.m2)[side]
            y = p1 * p2 if "BOTH" in market else 1 - (1 - p1) * (1 - p2)
            return {"YES": y, "NO": 1 - y}.get(outcome)

        if market in ("HOME_SCORE_BOTH_HALVES", "AWAY_SCORE_BOTH_HALVES", "GOAL_IN_BOTH_HALVES"):
            if market == "GOAL_IN_BOTH_HALVES":
                y = (1 - self.m1[0, 0]) * (1 - self.m2[0, 0])
            else:
                ax = 1 if market.startswith("HOME") else 0       # somme sur l'autre équipe
                q1, q2 = self.m1.sum(axis=ax)[0], self.m2.sum(axis=ax)[0]
                y = (1 - q1) * (1 - q2)
            return {"YES": y, "NO": 1 - y}.get(outcome)

        if market == "HALF_WITH_MOST_GOALS":
            t1, t2 = self._total(self.m1), self._total(self.m2)
            c1, c2 = np.cumsum(t1), np.cumsum(t2)
            p_first = sum(t1[k] * (c2[k - 1] if k - 1 < len(c2) else 1.0) for k in range(1, len(t1)))
            p_equal = sum(t1[k] * t2[k] for k in range(min(len(t1), len(t2))))
            return {"FIRST_HALF": p_first, "EQUAL": p_equal, "SECOND_HALF": 1 - p_first - p_equal}.get(outcome)

        if market in ("FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE"):
            return self._first_last(market, period, outcome)

        if market in ("TOTAL_GOALS_ODD_EVEN", "HOME_ODD_EVEN", "AWAY_ODD_EVEN"):
            i, j = np.indices(m.shape)
            g = i + j if market == "TOTAL_GOALS_ODD_EVEN" else (i if market == "HOME_ODD_EVEN" else j)
            odd = float(m[g % 2 == 1].sum())
            return {"ODD": odd, "EVEN": 1 - odd}.get(outcome)

        if market == "CORRECT_SCORE_COMBINATIONS":
            return None                     # libellé ambigu (« combinaisons de scores ») : non traité

        if market.endswith("SHOTS_OVER_UNDER") or market.endswith("SHOTS_ON_TARGET_OVER_UNDER"):
            return self._shots(market, period, line, outcome)
        return None

    def _htft(self) -> dict:
        """Mi-temps / fin de match : seul compte l'écart de buts de chaque mi-temps (calcul en une fois)."""
        if "_htft" not in self._cache:
            d1, d2 = self._margins(self.m1), self._margins(self.m2)
            out = defaultdict(float)
            for a, pa in d1.items():
                for b, pb in d2.items():
                    out[(_res(a, 0), _res(a + b, 0))] += pa * pb
            self._cache["_htft"] = dict(out)
        return self._cache["_htft"]

    def _joint(self, cond) -> float:
        n = self.m1.shape[0]
        tot = 0.0
        for h1 in range(n):
            for a1 in range(n):
                p1 = self.m1[h1, a1]
                if p1 < 1e-10:
                    continue
                for h2 in range(n):
                    for a2 in range(n):
                        p2 = self.m2[h2, a2]
                        if p2 > 1e-10 and cond(h1, a1, h2, a2):
                            tot += p1 * p2
        return tot

    def _first_last(self, market, period, outcome) -> float | None:
        """Les buts arrivent au hasard au cours d'une mi-temps : l'équipe qui marque un but donné est le domicile
        avec la probabilité λ / (λ + μ) de cette mi-temps."""
        (l1, u1), (l2, u2) = self.r1, self.r2
        n1, n2 = self.m1[0, 0], self.m2[0, 0]          # pas de but dans la mi-temps
        s1, s2 = l1 / (l1 + u1), l2 / (l2 + u2)
        if period == "FIRST_HALF":
            ph, none = (1 - n1) * s1, n1
        elif period == "SECOND_HALF":
            ph, none = (1 - n2) * s2, n2
        elif market == "FIRST_TEAM_TO_SCORE":
            ph, none = (1 - n1) * s1 + n1 * (1 - n2) * s2, n1 * n2
        else:
            ph, none = (1 - n2) * s2 + n2 * (1 - n1) * s1, n1 * n2
        return {"HOME": ph, "AWAY": 1 - ph - none, "NEITHER": none, "NO_GOAL": none}.get(outcome)

    def _winning_margin(self, m, outcome, home, away) -> float | None:
        if not outcome.startswith("n:"):
            return None
        txt = outcome[2:].strip()
        mg = self._margins(m)
        if txt in ("nul", "match nul", "draw"):
            return mg.get(0, 0.0)
        if txt == "no goal":
            return float(m[0, 0])
        if txt.startswith("any score draw"):
            return mg.get(0, 0.0) - float(m[0, 0])
        parts = re.split(r" (?:par|by|gagne|wins?) ", " " + txt + " ", maxsplit=1)
        if len(parts) != 2:
            return None
        name, rest = parts[0].strip(), parts[1]
        k = re.search(r"\d+", rest)
        if not k or not name:
            return None
        k = int(k.group())
        is_h, is_a = bool(home and same_team(name, home)), bool(away and same_team(name, away))
        if is_h == is_a:
            return None                     # équipe introuvable ou ambiguë
        side = 1 if is_h else -1
        txt = rest
        plus = bool(re.search(r"(au moins|ou plus|or more|\bou\s*$|\+)", txt))
        return sum(p for d, p in mg.items() if (side * d >= k if plus else side * d == k))

    def _shots(self, market, period, line, outcome) -> float | None:
        if period != "FULL_TIME" or not line:
            return None
        key = "ST" if "ON_TARGET" in market else "S"
        if key not in self.shots:
            return None
        lh, la, k = self.shots[key]
        ph, pa = nb_pmf(lh, k), nb_pmf(la, k)
        dist = ph if market.startswith("HOME") else pa if market.startswith("AWAY") else np.convolve(ph, pa)
        L = float(line)
        if abs(L * 2 - round(L * 2)) > 1e-9 or round(L * 2) % 2 == 0:
            return None
        over = float(dist[int(math.floor(L)) + 1:].sum())
        return {"OVER": over, "UNDER": 1 - over}.get(outcome)
