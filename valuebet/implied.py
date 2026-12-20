"""Distribution des scores implicite à Pinnacle, pour donner un prix « juste » à TOUS les types de paris.

Pinnacle ne propose pas la double chance, le score exact de chaque match, « gagne sans encaisser », « marque
dans les deux mi-temps », mi-temps/fin de match… Mais ses prix sur le 1N2, toutes les lignes de plus/moins,
les handicaps asiatiques et les totaux par équipe — temps plein ET 1re mi-temps — contiennent l'information.

Pour chaque match, on cherche les intensités de buts par mi-temps (domicile, extérieur) et une correction des
petits scores (Dixon-Coles) qui reproduisent au mieux ces prix sans marge. On en déduit la matrice des scores de
chaque mi-temps et du match, puis la probabilité de n'importe quel pari qui se déduit du score.

Hypothèses : buts de Poisson, mi-temps indépendantes, 2e mi-temps = match − 1re mi-temps. Les écarts de
reproduction sont mesurés (`fit_error`) et un ajustement médiocre est rejeté.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize
from scipy.stats import poisson

N = 11                       # scores de 0 à 10
FH_SHARE = 0.45              # part des buts en 1re mi-temps, si Pinnacle ne cote pas la 1re mi-temps
MAX_FIT_ERROR = 0.025        # écart quadratique moyen toléré entre prix Pinnacle et prix reconstruits
_G = np.arange(N)
_I, _J = np.indices((N, N))


def _pois(lam: float) -> np.ndarray:
    p = poisson.pmf(_G, max(lam, 1e-4))
    p[-1] += max(0.0, 1 - p.sum())
    return p


def _matrix(lh: float, la: float, rho: float = 0.0) -> np.ndarray:
    m = np.outer(_pois(lh), _pois(la))
    if rho:
        m[0, 0] *= max(0.0, 1 - lh * la * rho)
        m[0, 1] *= max(0.0, 1 + lh * rho)
        m[1, 0] *= max(0.0, 1 + la * rho)
        m[1, 1] *= max(0.0, 1 - rho)
        m /= m.sum()
    return m


def _convolve(m1: np.ndarray, m2: np.ndarray) -> np.ndarray:
    """Matrice du match à partir de celles des deux mi-temps (indépendantes)."""
    out = np.zeros((N, N))
    for a in range(N):
        for b in range(N):
            if m1[a, b] < 1e-9:
                continue
            out[a:, b:] += m1[a, b] * m2[: N - a, : N - b]
    s = out.sum()
    return out / s if s else out


def _asian(win: float, lose: float) -> float:
    """Probabilité « équivalente » d'un pari asiatique (remboursement possible) : 1 / cote juste."""
    return win / (win + lose) if win + lose > 1e-9 else 0.5


def _line_prob(diff: np.ndarray, m: np.ndarray, line: float) -> float | None:
    """P(gagner) d'un pari « diff + line > 0 » avec règles asiatiques (lignes entières, demies et quarts)."""
    frac = round((line * 4) % 4)
    subs = [line] if frac in (0, 2) else [line - 0.25, line + 0.25]
    w = l = 0.0
    for s in subs:
        x = diff + s
        w += m[x > 1e-9].sum() / len(subs)
        l += m[x < -1e-9].sum() / len(subs)
    return _asian(w, l)


@dataclass
class Implied:
    fh: np.ndarray           # matrice 1re mi-temps
    sh: np.ndarray           # matrice 2e mi-temps
    ft: np.ndarray           # matrice du match (avec correction des petits scores)
    lam: tuple               # (dom 1re, ext 1re, dom 2e, ext 2e)
    fit_error: float
    n_targets: int
    params: tuple = ()
    live: bool = False       # tirée du prix de la bourse en temps réel (`bourse`)

    def matrix(self, period: str) -> np.ndarray | None:
        return {"FULL_TIME": self.ft, "FIRST_HALF": self.fh, "SECOND_HALF": self.sh}.get(period)

    @property
    def total(self) -> float:
        return sum(self.lam)


# ------------------------------------------------------------------ probabilité d'un pari
def prob(imp: Implied, market: str, period: str, line: str, outcome: str) -> float | None:
    from .board_engine import model_prob
    if market in ("HALF_TIME_RESULT", "HALF_TIME_OVER_UNDER"):
        market, period = {"HALF_TIME_RESULT": "MATCH_RESULT", "HALF_TIME_OVER_UNDER": "OVER_UNDER"}[market], "FIRST_HALF"
    m = imp.matrix(period or "FULL_TIME")
    if m is None:
        return None
    lh1, la1, lh2, la2 = imp.lam
    lam_h, lam_a = {"FULL_TIME": (lh1 + lh2, la1 + la2), "FIRST_HALF": (lh1, la1), "SECOND_HALF": (lh2, la2)}[period or "FULL_TIME"]
    yes = lambda p: {"YES": p, "NO": 1 - p}.get(outcome)
    L = None
    try:
        L = float(line) if line not in ("", None) else None
    except ValueError:
        pass

    # lignes asiatiques (entières, quarts) : totaux, totaux par équipe, handicaps
    if market in ("OVER_UNDER", "HOME_OVER_UNDER", "AWAY_OVER_UNDER") and L is not None:
        g = (_I + _J) if market == "OVER_UNDER" else (_I if market == "HOME_OVER_UNDER" else _J)
        if outcome == "OVER":
            return _line_prob(g.astype(float), m, -L)
        if outcome == "UNDER":
            return _line_prob(-g.astype(float), m, L)
    if market == "ASIAN_HANDICAP" and L is not None:
        if outcome == "HOME":
            return _line_prob((_I - _J).astype(float), m, L)
        if outcome == "AWAY":
            return _line_prob((_J - _I).astype(float), m, L)
    if market == "EUROPEAN_HANDICAP" and L is not None:
        d = _I - _J + L                              # handicap appliqué à l'équipe à domicile
        return {"HOME": m[d > 0].sum(), "DRAW": m[d == 0].sum(), "AWAY": m[d < 0].sum()}.get(outcome)
    if market == "EXACT_TOTAL_GOALS" and outcome.startswith("r:"):
        k = int(outcome[2:].split("|")[0] or 0)
        return float(m[(_I + _J) >= k].sum())
    if market in ("TOTAL_GOALS_ODD_EVEN", "HOME_ODD_EVEN", "AWAY_ODD_EVEN"):
        g = (_I + _J) if market == "TOTAL_GOALS_ODD_EVEN" else (_I if market == "HOME_ODD_EVEN" else _J)
        odd = m[g % 2 == 1].sum()
        return {"ODD": odd, "EVEN": 1 - odd}.get(outcome)
    if market in ("FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE"):
        t = lam_h + lam_a
        none = math.exp(-t)
        return {"HOME": (1 - none) * lam_h / t, "AWAY": (1 - none) * lam_a / t, "NEITHER": none}.get(outcome) if t > 0 else None

    # paris qui combinent les deux mi-temps
    if period in ("FULL_TIME", "", None):
        r1 = (imp.fh[_I > _J].sum(), imp.fh[_I == _J].sum(), imp.fh[_I < _J].sum())
        r2 = (imp.sh[_I > _J].sum(), imp.sh[_I == _J].sum(), imp.sh[_I < _J].sum())
        if market == "HOME_SCORE_BOTH_HALVES":
            return yes((1 - math.exp(-lh1)) * (1 - math.exp(-lh2)))
        if market == "AWAY_SCORE_BOTH_HALVES":
            return yes((1 - math.exp(-la1)) * (1 - math.exp(-la2)))
        if market == "GOAL_IN_BOTH_HALVES":
            return yes((1 - math.exp(-lh1 - la1)) * (1 - math.exp(-lh2 - la2)))
        if market == "HOME_WIN_EITHER_HALF":
            return yes(1 - (1 - r1[0]) * (1 - r2[0]))
        if market == "AWAY_WIN_EITHER_HALF":
            return yes(1 - (1 - r1[2]) * (1 - r2[2]))
        if market == "HOME_WIN_BOTH_HALVES":
            return yes(r1[0] * r2[0])
        if market == "AWAY_WIN_BOTH_HALVES":
            return yes(r1[2] * r2[2])
        if market == "HALF_WITH_MOST_GOALS":
            t1, t2 = _pois(lh1 + la1), _pois(lh2 + la2)
            j = np.outer(t1, t2)
            return {"FIRST_HALF": j[_I > _J].sum(), "SECOND_HALF": j[_I < _J].sum(), "EQUAL": j[_I == _J].sum()}.get(outcome)
        if market == "HALF_TIME_FULL_TIME" and outcome.startswith("hf:"):
            ht, ftr = outcome[3:].split("|")
            hmask = {"HOME": _I > _J, "DRAW": _I == _J, "AWAY": _I < _J}.get(ht)
            if hmask is None or ftr not in ("HOME", "DRAW", "AWAY"):
                return None
            tot = 0.0
            for a, b in zip(*np.nonzero(hmask & (imp.fh > 1e-9))):
                d0 = a - b
                dsh = (_I - _J) + d0
                fm = {"HOME": dsh > 0, "DRAW": dsh == 0, "AWAY": dsh < 0}[ftr]
                tot += imp.fh[a, b] * imp.sh[fm].sum()
            return tot
    return model_prob(market, "FULL_TIME", line or "", outcome or "", m)


# ------------------------------------------------------------------ ajustement sur les prix Pinnacle
def _targets(sharp: dict) -> list:
    """sharp : {(marché, période, ligne, issue): proba sans marge}. Renvoie [(période, fonction, cible, poids)]."""
    out = []
    for (market, period, line, outcome), p in sharp.items():
        if period not in ("FULL_TIME", "FIRST_HALF") or p is None or not 0.005 < p < 0.995:
            continue
        w = 5.0 if market == "MATCH_RESULT" else 2.0 if market in ("OVER_UNDER", "ASIAN_HANDICAP") else 1.0
        if market in ("MATCH_RESULT", "OVER_UNDER", "ASIAN_HANDICAP", "HOME_OVER_UNDER", "AWAY_OVER_UNDER",
                      "BOTH_TEAMS_TO_SCORE", "DRAW_NO_BET"):
            out.append((period, (market, period, line, outcome), p, w))
    return out


def build(params) -> Implied:
    """Reconstruit la distribution à partir des paramètres mis en cache."""
    x = list(params)
    lh, la, rho = math.exp(x[0]), math.exp(x[1]), math.tanh(x[2]) * 0.25
    s1h, s1a = 1 / (1 + math.exp(-x[3])), 1 / (1 + math.exp(-x[4]))
    lh1, la1 = lh * s1h, la * s1a
    fh, sh = _matrix(lh1, la1), _matrix(lh - lh1, la - la1)
    ft = _convolve(fh, sh)
    if rho:
        ft = ft * (_matrix(lh, la, rho) / np.maximum(_matrix(lh, la), 1e-15))
        ft /= ft.sum()
    return Implied(fh=fh, sh=sh, ft=ft, lam=(lh1, la1, lh - lh1, la - la1), fit_error=0.0, n_targets=0, params=tuple(x))


def _functional(key: tuple) -> tuple | None:
    """Un pari comme somme de cases de la grille des scores : (période, cases gagnantes, cases perdantes ou None). La chance vaut
    gagnant, ou gagnant / (gagnant + perdant) pour un pari remboursable. Même règlement que `prob`, calculé une fois par pari."""
    market, period, line, outcome = key
    d, g = _I - _J, _I + _J
    L = float(line) if line not in ("", None) else None
    one = lambda mask: (period, mask.astype(float).ravel(), None)
    if market == "MATCH_RESULT":
        m = {"HOME": d > 0, "DRAW": d == 0, "AWAY": d < 0}.get(outcome)
        return one(m) if m is not None else None
    if market == "BOTH_TEAMS_TO_SCORE":
        m = {"YES": (_I > 0) & (_J > 0), "NO": (_I == 0) | (_J == 0)}.get(outcome)
        return one(m) if m is not None else None
    if market == "DRAW_NO_BET":
        x, L = {"HOME": d, "AWAY": -d}.get(outcome), 0.0
    elif market == "ASIAN_HANDICAP" and L is not None:
        x = {"HOME": d, "AWAY": -d}.get(outcome)
    elif market in ("OVER_UNDER", "HOME_OVER_UNDER", "AWAY_OVER_UNDER") and L is not None:
        x = {"OVER_UNDER": g, "HOME_OVER_UNDER": _I, "AWAY_OVER_UNDER": _J}[market]
        x, L = (x, -L) if outcome == "OVER" else (-x, L) if outcome == "UNDER" else (None, L)
    else:
        return None
    if x is None:
        return None
    subs = [L] if round((L * 4) % 4) in (0, 2) else [L - 0.25, L + 0.25]
    win, lose = np.zeros((N, N)), np.zeros((N, N))
    for s in subs:
        win += (x + s > 1e-9) / len(subs)
        lose += (x + s < -1e-9) / len(subs)
    return period, win.ravel(), lose.ravel()


_FACT = np.array([math.factorial(k) for k in range(N)], float)


def _pois_fast(lam: float) -> np.ndarray:
    lam = max(lam, 1e-4)
    p = math.exp(-lam) * lam ** _G / _FACT
    p[-1] += max(0.0, 1 - p.sum())
    return p


def fit(sharp: dict, start: tuple | None = None) -> Implied | None:
    """Ajuste les intensités par mi-temps sur les prix sans marge d'un match (`start` : paramètres d'un ajustement précédent).

    Deux lois de Poisson indépendantes s'additionnent en une loi de Poisson : la grille du match se calcule directement, et chaque
    pari est une somme de cases préparée d'avance. Environ 20 fois plus rapide qu'en recomposant les deux mi-temps à chaque essai."""
    tg = [(t, f) for t in _targets(sharp) if (f := _functional(t[1])) is not None]
    full = [t for t, _ in tg if t[0] == "FULL_TIME"]
    half = any(t[0] == "FIRST_HALF" for t, _ in tg)
    if not any(t[1][0] == "MATCH_RESULT" for t in full) or len(full) < 4:
        return None
    # cases gagnantes et perdantes de tous les paris, empilées : mi-temps dans la première moitié du vecteur, match dans la seconde
    cells, k = N * N, len(tg)
    win, lose, push = np.zeros((k, 2 * cells)), np.zeros((k, 2 * cells)), np.zeros(k, bool)
    for i, (_, (period, w, l)) in enumerate(tg):
        a = cells if period == "FULL_TIME" else 0
        win[i, a:a + cells] = w
        if l is not None:
            lose[i, a:a + cells], push[i] = l, True
    goal, weight = np.array([t[2] for t, _ in tg]), np.array([t[3] for t, _ in tg])

    def probs(x):
        lh, la, rho = math.exp(min(x[0], 2.5)), math.exp(min(x[1], 2.5)), math.tanh(x[2]) * 0.25
        s1h, s1a = 1 / (1 + math.exp(-x[3])), 1 / (1 + math.exp(-x[4]))
        ft = np.outer(_pois_fast(lh), _pois_fast(la))
        if rho:                                       # correction des petits scores sur le match entier (Dixon-Coles)
            ft[0, 0] *= max(0.0, 1 - lh * la * rho)
            ft[0, 1] *= max(0.0, 1 + lh * rho)
            ft[1, 0] *= max(0.0, 1 + la * rho)
            ft[1, 1] *= max(0.0, 1 - rho)
            ft /= ft.sum()
        v = np.concatenate([np.outer(_pois_fast(lh * s1h), _pois_fast(la * s1a)).ravel(), ft.ravel()])
        w = win @ v
        return np.where(push, w / np.maximum(w + lose @ v, 1e-9), w)

    def loss(x):
        # a priori faible : part de 1re mi-temps proche de 45 % si la 1re mi-temps n'est pas cotée
        prior = 0.0 if half else 0.5 * ((x[3] - _logit(FH_SHARE)) ** 2 + (x[4] - _logit(FH_SHARE)) ** 2)
        return float((weight * (probs(x) - goal) ** 2).sum()) + 1e-3 * prior + 1e-3 * x[2] ** 2

    x0 = np.array(start if start else [math.log(1.45), math.log(1.15), -0.2, _logit(FH_SHARE), _logit(FH_SHARE)], float)
    r = minimize(loss, x0, method="Nelder-Mead", options={"maxiter": 1200, "xatol": 1e-4, "fatol": 1e-9})
    imp = build(tuple(float(v) for v in r.x))
    imp.n_targets = k
    imp.fit_error = float(np.sqrt(np.mean((probs(r.x) - goal) ** 2)))
    return imp if imp.fit_error <= MAX_FIT_ERROR else None


def _logit(p: float) -> float:
    return math.log(p / (1 - p))


def derived(imp: Implied | None, sharp: dict, market: str, period: str, line: str, outcome: str) -> float | None:
    """Probabilité « Pinnacle dérivée » d'un pari que Pinnacle ne cote pas directement.

    Les paris qui sont une simple combinaison du 1N2 (double chance, remboursé si nul) sont calculés exactement
    à partir du 1N2 sans marge ; les autres viennent de la distribution des scores reconstruite."""
    r = {o: sharp.get(("MATCH_RESULT", period, "", o)) for o in ("HOME", "DRAW", "AWAY")}
    if all(v is not None for v in r.values()):
        h, d, a = r["HOME"], r["DRAW"], r["AWAY"]
        if market == "DOUBLE_CHANCE":
            return {"HOME_DRAW": h + d, "DRAW_AWAY": d + a, "HOME_AWAY": h + a}.get(outcome)
        if market == "DRAW_NO_BET" and h + a > 0:
            return {"HOME": h / (h + a), "AWAY": a / (h + a)}.get(outcome)
    if imp is None:
        return None
    p = prob(imp, market, period, line, outcome)
    return p if p is not None and 0.0005 < p < 0.9995 else None
