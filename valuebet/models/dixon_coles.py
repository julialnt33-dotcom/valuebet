"""Modèle de Dixon-Coles (1997) avec pondération temporelle.

Chaque équipe a une force d'attaque et de défense ; le nombre de buts suit une loi de Poisson
  buts_dom ~ Poisson(exp(base + home + att_dom - def_ext))
  buts_ext ~ Poisson(exp(base + att_ext - def_dom))
(base = niveau moyen de buts de la compétition, non régularisé)
avec une correction rho pour les petits scores (0-0, 1-0, 0-1, 1-1), mal décrits par Poisson.
Les matchs récents pèsent davantage : poids = exp(-ln2 * âge / demi_vie).
Une légère régularisation L2 stabilise les équipes avec peu de matchs (promus).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.stats import poisson

MAX_GOALS = 10


@dataclass
class DixonColes:
    half_life_days: float = 180.0
    l2: float = 0.01
    teams: list[str] = field(default_factory=list)
    attack: dict[str, float] = field(default_factory=dict)
    defence: dict[str, float] = field(default_factory=dict)
    home_adv: float = 0.25
    base: float = 0.0
    rho: float = 0.0
    n_matches: dict[str, int] = field(default_factory=dict)
    last_match: dict[str, datetime] = field(default_factory=dict)
    fitted_at: datetime | None = None
    train_size: int = 0

    # ------------------------------------------------------------------ fit
    def fit(self, df: pd.DataFrame, ref_date: datetime | None = None,
            warm_start: "DixonColes | None" = None) -> "DixonColes":
        """df : colonnes date, home, away, hg, ag. Seuls les matchs < ref_date sont utilisés
        (aucune information future : indispensable pour le backtest)."""
        df = df.dropna(subset=["home", "away", "hg", "ag"]).copy()
        ref_date = pd.Timestamp(ref_date) if ref_date is not None else df["date"].max() + pd.Timedelta(days=1)
        df = df[df["date"] < ref_date]
        # Au-delà de 4 demi-vies, le poids devient négligeable : on coupe pour la vitesse
        df = df[df["date"] >= ref_date - pd.Timedelta(days=4 * self.half_life_days)]
        if len(df) < 30:
            raise ValueError("Pas assez de matchs pour ajuster le modèle")
        teams = sorted(set(df["home"]) | set(df["away"]))
        idx = {t: i for i, t in enumerate(teams)}
        n = len(teams)
        hi = df["home"].map(idx).to_numpy()
        ai = df["away"].map(idx).to_numpy()
        hg = df["hg"].to_numpy(dtype=int)
        ag = df["ag"].to_numpy(dtype=int)
        age = (ref_date - df["date"]).dt.total_seconds().to_numpy() / 86400.0
        w = np.exp(-math.log(2) * age / self.half_life_days)

        # Masques pour la correction des petits scores
        m00 = (hg == 0) & (ag == 0)
        m10 = (hg == 1) & (ag == 0)
        m01 = (hg == 0) & (ag == 1)
        m11 = (hg == 1) & (ag == 1)
        lgh = np.array([math.lgamma(x + 1) for x in hg])
        lga = np.array([math.lgamma(x + 1) for x in ag])

        reg = self.l2 * w.sum() / n

        def unpack(x):
            att = x[:n] - x[:n].mean()
            dfn = x[n:2 * n] - x[n:2 * n].mean()
            return att, dfn, x[2 * n], x[2 * n + 1], x[2 * n + 2]

        def nll_grad(x):
            """Log-vraisemblance négative pondérée et son gradient analytique."""
            att, dfn, home, rho, base = unpack(x)
            lam = np.exp(base + home + att[hi] - dfn[ai])
            mu = np.exp(base + att[ai] - dfn[hi])
            tau = np.ones_like(lam)
            tau[m00] = 1 - lam[m00] * mu[m00] * rho
            tau[m10] = 1 + mu[m10] * rho
            tau[m01] = 1 + lam[m01] * rho
            tau[m11] = 1 - rho
            tau = np.clip(tau, 1e-10, None)
            ll = hg * np.log(lam) - lam - lgh + ag * np.log(mu) - mu - lga + np.log(tau)
            value = -(w * ll).sum() + reg * (np.sum(att ** 2) + np.sum(dfn ** 2))

            # dérivées de log(tau) par rapport à log(lam), log(mu) et rho
            dl = np.zeros_like(lam); dm = np.zeros_like(lam); dr = np.zeros_like(lam)
            dl[m00] = -lam[m00] * mu[m00] * rho / tau[m00]
            dm[m00] = dl[m00]
            dr[m00] = -lam[m00] * mu[m00] / tau[m00]
            dm[m10] = mu[m10] * rho / tau[m10]; dr[m10] = mu[m10] / tau[m10]
            dl[m01] = lam[m01] * rho / tau[m01]; dr[m01] = lam[m01] / tau[m01]
            dr[m11] = -1 / tau[m11]
            gl = w * (hg - lam + dl)  # dLL / dlog(lam)
            gm = w * (ag - mu + dm)   # dLL / dlog(mu)
            g_att = np.bincount(hi, gl, n) + np.bincount(ai, gm, n)
            g_def = -np.bincount(ai, gl, n) - np.bincount(hi, gm, n)
            g_att = -g_att + 2 * reg * att
            g_att = g_att - g_att.mean()  # projection due au centrage des attaques
            g_def = -g_def + 2 * reg * dfn
            g_def = g_def - g_def.mean()
            grad = np.concatenate([g_att, g_def, [-gl.sum(), -(w * dr).sum(), -(gl.sum() + gm.sum())]])
            return value, grad

        x0 = np.concatenate([np.zeros(n), np.zeros(n), [0.25, -0.05, 0.3]])
        if warm_start is not None and warm_start.attack:
            x0[:n] = [warm_start.attack.get(t, 0.0) for t in teams]
            x0[n:2 * n] = [warm_start.defence.get(t, 0.0) for t in teams]
            x0[2 * n:] = [warm_start.home_adv, warm_start.rho, warm_start.base]
        bounds = [(-3, 3)] * (2 * n) + [(-1, 1), (-0.25, 0.25), (-2, 2)]
        res = minimize(nll_grad, x0, jac=True, method="L-BFGS-B", bounds=bounds, options={"maxiter": 500})
        att, dfn, home, rho, base = unpack(res.x)

        self.teams = teams
        self.attack = {t: float(att[i]) for t, i in idx.items()}
        self.defence = {t: float(dfn[i]) for t, i in idx.items()}
        self.home_adv, self.rho, self.base = float(home), float(rho), float(base)
        counts = pd.concat([df["home"], df["away"]]).value_counts()
        self.n_matches = {t: int(counts.get(t, 0)) for t in teams}
        last = pd.concat([df[["date", "home"]].rename(columns={"home": "t"}),
                          df[["date", "away"]].rename(columns={"away": "t"})]).groupby("t")["date"].max()
        self.last_match = {t: last[t].to_pydatetime() for t in last.index}
        self.fitted_at = ref_date
        self.train_size = len(df)
        return self

    # ---------------------------------------------------------- persistence
    def to_dict(self) -> dict:
        return {"half_life_days": self.half_life_days, "l2": self.l2, "attack": self.attack,
                "defence": self.defence, "home_adv": self.home_adv, "rho": self.rho, "base": self.base,
                "n_matches": self.n_matches, "train_size": self.train_size,
                "fitted_at": str(self.fitted_at) if self.fitted_at is not None else None,
                "last_match": {t: str(d) for t, d in self.last_match.items()}}

    @classmethod
    def from_dict(cls, d: dict) -> "DixonColes":
        m = cls(half_life_days=d["half_life_days"], l2=d["l2"])
        m.attack, m.defence = d["attack"], d["defence"]
        m.home_adv, m.rho, m.base = d["home_adv"], d["rho"], d.get("base", 0.0)
        m.n_matches, m.train_size = d["n_matches"], d["train_size"]
        m.teams = sorted(m.attack)
        m.fitted_at = pd.Timestamp(d["fitted_at"]) if d.get("fitted_at") else None
        m.last_match = {t: pd.Timestamp(v) for t, v in d.get("last_match", {}).items()}
        return m

    def ratings(self) -> list[dict]:
        """Classement des équipes par force nette (attaque + défense)."""
        rows = [{"team": t, "attack": round(self.attack[t], 3), "defence": round(self.defence[t], 3),
                 "strength": round(self.attack[t] + self.defence[t], 3), "matches": self.n_matches.get(t, 0)}
                for t in self.teams]
        return sorted(rows, key=lambda r: -r["strength"])

    # -------------------------------------------------------------- predict
    def knows(self, team: str) -> bool:
        return team in self.attack

    def rates(self, home: str, away: str) -> tuple[float, float]:
        lam = math.exp(self.base + self.home_adv + self.attack[home] - self.defence[away])
        mu = math.exp(self.base + self.attack[away] - self.defence[home])
        return lam, mu

    def score_matrix(self, home: str, away: str) -> np.ndarray:
        """Matrice P[buts_dom, buts_ext] de taille (MAX_GOALS+1)²."""
        lam, mu = self.rates(home, away)
        g = np.arange(MAX_GOALS + 1)
        m = np.outer(poisson.pmf(g, lam), poisson.pmf(g, mu))
        r = self.rho
        m[0, 0] *= 1 - lam * mu * r
        m[1, 0] *= 1 + mu * r
        m[0, 1] *= 1 + lam * r
        m[1, 1] *= 1 - r
        return m / m.sum()
