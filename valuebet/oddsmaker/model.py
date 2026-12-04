"""Modèle de match d'OddsMaker : forces des équipes, deux mi-temps, tirs.

Différences avec le Dixon-Coles d'origine (models/dixon_coles.py) :
  1. Cible « buts + occasions » : chaque match compte pour `alpha` × buts réels + (1 − alpha) × buts attendus
     d'après les tirs (tirs cadrés et non cadrés, coefficients réestimés sur la fenêtre d'entraînement). Les tirs
     sont bien moins soumis à la chance que les buts : la force d'une équipe se stabilise plus vite.
  2. Deux mi-temps : le score de chaque mi-temps suit sa propre loi (part des buts en 1re mi-temps et correction
     des petits scores mesurées par compétition). Le score final est la somme des deux. Cela donne directement
     tous les paris de mi-temps, mi-temps/fin de match, « gagne une mi-temps », 1re/dernière équipe à marquer…
  3. Équipes promues : une équipe absente de la compétition l'an passé part d'un niveau de promu (réglable)
     au lieu du niveau moyen.
  4. Tirs et tirs cadrés : modèle séparé (loi binomiale négative), pour les paris sur le nombre de tirs.
Aucune information postérieure à `ref_date` n'est utilisée (indispensable pour le test sur le passé).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize, minimize_scalar
from scipy.stats import nbinom, poisson

MAXG = 10           # buts par équipe et par mi-temps au plus (au-delà : probabilité négligeable)
MAXS = 60           # tirs par équipe


@dataclass
class Config:
    """Réglages du modèle. Ils sont choisis automatiquement (tune.py) puis réévalués chaque semaine."""
    half_life: float = 240.0        # jours : poids d'un match = 2^(−âge / demi-vie)
    alpha: float = 0.5              # part des buts réels dans la cible (le reste : buts attendus d'après les tirs)
    l2: float = 0.02                # régularisation des forces d'équipe
    promo: float = -0.15            # niveau de départ (attaque et défense) d'une équipe promue
    window_days: float = 900.0      # matchs plus anciens ignorés

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Config":
        c = cls()
        for k, v in (d or {}).items():
            if hasattr(c, k):
                setattr(c, k, float(v))
        return c


def _poisson_teams(hi, ai, yh, ya, w, n, l2, prior_att, prior_def, x0=None):
    """Ajuste attaque/défense/avantage du terrain/niveau de base par quasi-vraisemblance de Poisson pondérée."""
    reg = l2 * w.sum() / n

    def f(x):
        att, dfn, home, base = x[:n], x[n:2 * n], x[2 * n], x[2 * n + 1]
        lh = base + home + att[hi] - dfn[ai]
        la = base + att[ai] - dfn[hi]
        lam, mu = np.exp(lh), np.exp(la)
        val = -(w * (yh * lh - lam + ya * la - mu)).sum() \
            + reg * (np.sum((att - prior_att) ** 2) + np.sum((dfn - prior_def) ** 2)) + 1e3 * att.mean() ** 2
        gl, gm = w * (yh - lam), w * (ya - mu)
        g_att = -(np.bincount(hi, gl, n) + np.bincount(ai, gm, n)) + 2 * reg * (att - prior_att) + 2e3 * att.mean() / n
        g_def = (np.bincount(ai, gl, n) + np.bincount(hi, gm, n)) + 2 * reg * (dfn - prior_def)
        return val, np.concatenate([g_att, g_def, [-gl.sum(), -(gl.sum() + gm.sum())]])

    if x0 is None:
        x0 = np.concatenate([prior_att, prior_def, [0.2, 0.25]])
    res = minimize(f, x0, jac=True, method="L-BFGS-B", bounds=[(-3, 3)] * (2 * n) + [(-1, 1), (-3, 3)],
                   options={"maxiter": 400})
    return res.x


def _tau(m: np.ndarray, lam: float, mu: float, rho: float) -> np.ndarray:
    m = m.copy()
    m[0, 0] *= max(1e-9, 1 - lam * mu * rho)
    m[1, 0] *= max(1e-9, 1 + mu * rho)
    m[0, 1] *= max(1e-9, 1 + lam * rho)
    m[1, 1] *= max(1e-9, 1 - rho)
    return m / m.sum()


def half_matrix(lam: float, mu: float, rho: float) -> np.ndarray:
    g = np.arange(MAXG + 1)
    return _tau(np.outer(poisson.pmf(g, lam), poisson.pmf(g, mu)), lam, mu, rho)


def _fit_rho(lams, mus, h, a, w) -> float:
    m00, m10, m01, m11 = (h == 0) & (a == 0), (h == 1) & (a == 0), (h == 0) & (a == 1), (h == 1) & (a == 1)

    def nll(r):
        t = np.ones_like(lams)
        t[m00] = 1 - lams[m00] * mus[m00] * r
        t[m10] = 1 + mus[m10] * r
        t[m01] = 1 + lams[m01] * r
        t[m11] = 1 - r
        if (t <= 0).any():
            return 1e12
        # normalisation : Σ tau·p sur les 4 scores corrigés (= 1 exactement pour Dixon-Coles), gardée pour la sûreté
        return -(w * np.log(t)).sum()
    return float(minimize_scalar(nll, bounds=(-0.3, 0.3), method="bounded").x)


@dataclass
class MatchModel:
    cfg: Config = field(default_factory=Config)
    teams: list = field(default_factory=list)
    att: dict = field(default_factory=dict)
    dfn: dict = field(default_factory=dict)
    home: float = 0.25
    base: float = 0.25
    f1h: float = 0.44           # part des buts du domicile marqués en 1re mi-temps
    f1a: float = 0.44
    rho1: float = 0.0
    rho2: float = 0.0
    xg_coef: tuple = (0.3, 0.03)    # buts attendus = a × tirs cadrés + b × tirs non cadrés
    shots: dict = field(default_factory=dict)   # {"HS": {att, dfn, home, base, k}, "HST": {...}}
    n_train: int = 0
    fitted_at: str = ""

    # ------------------------------------------------------------------ ajustement
    def fit(self, df: pd.DataFrame, ref_date=None) -> "MatchModel":
        c = self.cfg
        df = df.dropna(subset=["home", "away", "hg", "ag"]).copy()
        ref = pd.Timestamp(ref_date) if ref_date is not None else df["date"].max() + pd.Timedelta(days=1)
        hist = df[df["date"] < ref]
        df = hist[hist["date"] >= ref - pd.Timedelta(days=c.window_days)]
        if len(df) < 60:
            raise ValueError("historique insuffisant")
        teams = sorted(set(df["home"]) | set(df["away"]))
        idx = {t: i for i, t in enumerate(teams)}
        n = len(teams)
        hi, ai = df["home"].map(idx).to_numpy(), df["away"].map(idx).to_numpy()
        hg, ag = df["hg"].to_numpy(float), df["ag"].to_numpy(float)
        age = (ref - df["date"]).dt.total_seconds().to_numpy() / 86400
        w = np.power(0.5, age / c.half_life)

        # buts attendus d'après les tirs (coefficients réestimés à chaque fois)
        yh, ya = hg, ag
        if {"HS", "AS", "HST", "AST"} <= set(df.columns) and df["HST"].notna().mean() > 0.9 and c.alpha < 1:
            s = df[["HS", "AS", "HST", "AST"]].fillna(df[["HS", "AS", "HST", "AST"]].median()).to_numpy(float)
            X = np.concatenate([np.c_[s[:, 2], np.clip(s[:, 0] - s[:, 2], 0, None)],
                                np.c_[s[:, 3], np.clip(s[:, 1] - s[:, 3], 0, None)]])
            y = np.concatenate([hg, ag])
            ww = np.concatenate([w, w])
            coef, *_ = np.linalg.lstsq(X * np.sqrt(ww)[:, None], y * np.sqrt(ww), rcond=None)
            coef = np.clip(coef, 0, None)
            self.xg_coef = (float(coef[0]), float(coef[1]))
            xh, xa = X[:len(df)] @ coef, X[len(df):] @ coef
            yh, ya = c.alpha * hg + (1 - c.alpha) * xh, c.alpha * ag + (1 - c.alpha) * xa

        # niveau de départ : promu si l'équipe n'a joué aucun match de la compétition dans l'année précédant
        # sa première apparition dans la fenêtre
        first = pd.concat([df[["date", "home"]].rename(columns={"home": "t"}),
                           df[["date", "away"]].rename(columns={"away": "t"})]).groupby("t")["date"].min()
        start = df["date"].min()
        prior = np.array([c.promo if first[t] > start + pd.Timedelta(days=120) else 0.0 for t in teams])
        x = _poisson_teams(hi, ai, yh, ya, w, n, c.l2, prior, prior)
        att, dfn = x[:n], x[n:2 * n]
        self.teams = teams
        self.att = {t: float(att[i]) for t, i in idx.items()}
        self.dfn = {t: float(dfn[i]) for t, i in idx.items()}
        self.home, self.base = float(x[2 * n]), float(x[2 * n + 1])

        # mi-temps : part des buts avant la pause et correction des petits scores pour chaque mi-temps
        lam = np.exp(self.base + self.home + att[hi] - dfn[ai])
        mu = np.exp(self.base + att[ai] - dfn[hi])
        if {"HTHG", "HTAG"} <= set(df.columns) and df["HTHG"].notna().mean() > 0.9:
            ok = df["HTHG"].notna().to_numpy()
            h1, a1 = df["HTHG"].to_numpy(float), df["HTAG"].to_numpy(float)
            self.f1h = float(np.clip((w[ok] * h1[ok]).sum() / max(1e-9, (w[ok] * hg[ok]).sum()), 0.3, 0.6))
            self.f1a = float(np.clip((w[ok] * a1[ok]).sum() / max(1e-9, (w[ok] * ag[ok]).sum()), 0.3, 0.6))
            self.rho1 = _fit_rho(lam[ok] * self.f1h, mu[ok] * self.f1a, h1[ok].astype(int), a1[ok].astype(int), w[ok])
            self.rho2 = _fit_rho(lam[ok] * (1 - self.f1h), mu[ok] * (1 - self.f1a), (hg - h1)[ok].astype(int),
                                 (ag - a1)[ok].astype(int), w[ok])

        # tirs et tirs cadrés (binomiale négative : la dispersion est forte)
        self.shots = {}
        for col_h, col_a, key in (("HS", "AS", "S"), ("HST", "AST", "ST")):
            if col_h in df and df[col_h].notna().mean() > 0.9:
                ok = df[col_h].notna().to_numpy() & df[col_a].notna().to_numpy()
                sh, sa = df[col_h].to_numpy(float)[ok], df[col_a].to_numpy(float)[ok]
                xs = _poisson_teams(hi[ok], ai[ok], sh, sa, w[ok], n, c.l2 * 4, np.zeros(n), np.zeros(n))
                ls = np.exp(xs[2 * n + 1] + xs[2 * n] + xs[:n][hi[ok]] - xs[n:2 * n][ai[ok]])
                ms = np.exp(xs[2 * n + 1] + xs[:n][ai[ok]] - xs[n:2 * n][hi[ok]])
                resid = np.concatenate([(sh - ls) ** 2 - ls, (sa - ms) ** 2 - ms])
                mm = np.concatenate([ls ** 2, ms ** 2])
                k = float(np.clip(mm.sum() / max(1e-6, resid.sum()), 3, 500)) if resid.sum() > 0 else 500.0
                self.shots[key] = {"att": {t: float(xs[i]) for t, i in idx.items()},
                                   "dfn": {t: float(xs[n + i]) for t, i in idx.items()},
                                   "home": float(xs[2 * n]), "base": float(xs[2 * n + 1]), "k": k}
        self.n_train = len(df)
        self.fitted_at = str(ref)
        return self

    # ------------------------------------------------------------------ prédiction
    def knows(self, team: str) -> bool:
        return team in self.att

    def rates(self, h: str, a: str) -> tuple[float, float]:
        lam = math.exp(self.base + self.home + self.att[h] - self.dfn[a])
        mu = math.exp(self.base + self.att[a] - self.dfn[h])
        return lam, mu

    def match(self, h: str, a: str) -> "MatchProbs":
        lam, mu = self.rates(h, a)
        m1 = half_matrix(lam * self.f1h, mu * self.f1a, self.rho1)
        m2 = half_matrix(lam * (1 - self.f1h), mu * (1 - self.f1a), self.rho2)
        shots = {}
        for key, s in self.shots.items():
            if h in s["att"] and a in s["att"]:
                shots[key] = (math.exp(s["base"] + s["home"] + s["att"][h] - s["dfn"][a]),
                              math.exp(s["base"] + s["att"][a] - s["dfn"][h]), s["k"])
        from .markets import MatchProbs
        return MatchProbs(m1, m2, (lam * self.f1h, mu * self.f1a), (lam * (1 - self.f1h), mu * (1 - self.f1a)), shots)

    # ------------------------------------------------------------------ sauvegarde
    def to_dict(self) -> dict:
        return {"cfg": self.cfg.to_dict(), "att": self.att, "dfn": self.dfn, "home": self.home, "base": self.base,
                "f1h": self.f1h, "f1a": self.f1a, "rho1": self.rho1, "rho2": self.rho2,
                "xg_coef": list(self.xg_coef), "shots": self.shots, "n_train": self.n_train, "fitted_at": self.fitted_at}

    @classmethod
    def from_dict(cls, d: dict) -> "MatchModel":
        m = cls(cfg=Config.from_dict(d.get("cfg")))
        for k in ("att", "dfn", "home", "base", "f1h", "f1a", "rho1", "rho2", "shots", "n_train", "fitted_at"):
            if k in d:
                setattr(m, k, d[k])
        m.xg_coef = tuple(d.get("xg_coef", m.xg_coef))
        m.teams = sorted(m.att)
        return m


def nb_pmf(mean: float, k: float, n: int = MAXS) -> np.ndarray:
    """Loi binomiale négative de moyenne `mean` et de dispersion `k` (variance = mean + mean²/k)."""
    g = np.arange(n + 1)
    p = nbinom.pmf(g, k, k / (k + mean))
    return p / p.sum()
