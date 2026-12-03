"""Backtest « walk-forward » sur l'historique football-data.co.uk, sans fuite d'information future.

Pour chaque semaine : le modèle est réajusté uniquement sur les matchs déjà joués avant le lundi,
les probabilités sont calculées avec les cotes Pinnacle d'avant-match (pas celles de clôture),
puis les paris sont réglés et la CLV mesurée contre la clôture Pinnacle.

Limite assumée : Betclic n'existe pas dans cet historique. Le bookmaker « cible » est simulé par
Bet365 (colonnes B365*), un bookmaker grand public à marge comparable. Les résultats donnent un
ordre de grandeur, pas une promesse de gains chez Betclic.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

from .metrics import betting_summary, brier, calibration, log_loss
from .models.dixon_coles import DixonColes
from .models.margin import fair_probs
from .markets import SelKey, fair_odds_from_matrix, settlement_grid
from .staking import kelly_fraction, stake as stake_fn

MARKETS = {
    "h2h": [(SelKey("h2h", "home"), "H"), (SelKey("h2h", "draw"), "D"), (SelKey("h2h", "away"), "A")],
    "totals": [(SelKey("totals", "over", 2.5), ">2.5"), (SelKey("totals", "under", 2.5), "<2.5")],
}
PREFIX = {"h2h": {"sharp": "PS", "close": "PSC", "book": "B365"},
          "totals": {"sharp": "P", "close": "PC", "book": "B365"}}


@dataclass
class BTParams:
    league_codes: list[str]
    start: str | None = None
    end: str | None = None
    markets: list[str] = None
    min_odds: float = 1.3
    max_odds: float = 6.0
    min_value: float = 0.03
    min_prob: float = 0.2
    min_confidence: str = "moyenne"
    staking: str = "kelly"
    bankroll: float = 1000.0
    kelly_fraction: float = 0.25
    max_stake_pct: float = 0.02
    weight_sharp: float = 0.75
    half_life_days: float = 180.0
    book_prefix: str = "B365"
    model_only: bool = False   # True : ignore Pinnacle (teste le modèle seul)
    one_bet_per_match: bool = True


def _col(market: str, kind: str, suffix: str, book_prefix: str) -> str:
    p = PREFIX[market][kind] if kind != "book" else book_prefix
    return f"{p}{suffix}"


def run(df: pd.DataFrame, p: BTParams) -> dict:
    markets = p.markets or ["h2h", "totals"]
    df = df.dropna(subset=["hg", "ag"]).sort_values("date").reset_index(drop=True)
    start = pd.Timestamp(p.start) if p.start else df["date"].min() + pd.Timedelta(days=300)
    end = pd.Timestamp(p.end) if p.end else df["date"].max() + pd.Timedelta(days=1)
    test = df[(df["date"] >= start) & (df["date"] < end)]
    if test.empty:
        return {"error": "Aucun match dans la période choisie"}

    conf_rank = {"faible": 0, "moyenne": 1, "élevée": 2}
    bets, evals = [], {"model": [], "sharp": [], "blend": [], "y": []}
    model, bankroll = None, p.bankroll
    for week, games in test.groupby(test["date"].dt.to_period("W")):
        cutoff = week.start_time
        try:
            model = DixonColes(half_life_days=p.half_life_days).fit(df, ref_date=cutoff, warm_start=model)
        except ValueError:
            continue
        candidates = []
        for _, g in games.iterrows():
            if not (model.knows(g["home"]) and model.knows(g["away"])):
                continue
            nmin = min(model.n_matches.get(g["home"], 0), model.n_matches.get(g["away"], 0))
            if nmin < 8:
                continue
            mat = model.score_matrix(g["home"], g["away"])
            for mk in markets:
                sels = MARKETS[mk]
                try:
                    sharp = [float(g[_col(mk, "sharp", s, p.book_prefix)]) for _, s in sels]
                    close = [float(g[_col(mk, "close", s, p.book_prefix)]) for _, s in sels]
                    book = [float(g[_col(mk, "book", s, p.book_prefix)]) for _, s in sels]
                except (KeyError, ValueError):
                    continue
                if any(np.isnan(x) or x <= 1 for x in sharp + book):
                    continue
                ps = fair_probs(sharp, "power")
                pc = fair_probs(close, "power") if not any(np.isnan(x) or x <= 1 for x in close) else [None] * len(sels)
                for i, (key, _) in enumerate(sels):
                    pm = 1 / fair_odds_from_matrix(key, mat)
                    prob = pm if p.model_only else p.weight_sharp * ps[i] + (1 - p.weight_sharp) * pm
                    result = settlement_grid(key, 11)[min(int(g["hg"]), 10), min(int(g["ag"]), 10)]
                    y = 1 if result > 0 else 0
                    evals["model"].append(pm); evals["sharp"].append(ps[i])
                    evals["blend"].append(prob); evals["y"].append(y)
                    gap = abs(ps[i] - pm)
                    pts = (0 if p.model_only else 40) + 15 + ((20 if gap < .03 else 10 if gap < .06 else -15)
                                                              if not p.model_only else 0) \
                        + (10 if nmin >= 30 else 5) + 10 - (10 if book[i] > 6 else 0)
                    conf = "élevée" if pts >= 75 else "moyenne" if pts >= 50 else "faible"
                    if p.model_only:  # mode test du modèle seul : pas de filtre de confiance
                        conf = "moyenne"
                    value = prob * book[i] - 1
                    sigma = ((0.045 if p.model_only else 0.015) + (0 if p.model_only else gap / 2)) \
                        * np.sqrt(max(prob * (1 - prob), .05) / .25)
                    if (value < p.min_value or (prob - sigma) * book[i] <= 1 or prob < p.min_prob
                            or not (p.min_odds <= book[i] <= p.max_odds)
                            or conf_rank[conf] < conf_rank[p.min_confidence]):
                        continue
                    candidates.append({"date": g["date"], "match": f"{g['home']} - {g['away']}",
                                       "league": g.get("league_code"), "market": mk, "selection": key.selection,
                                       "odds": book[i], "prob": prob, "value": value, "conf": conf,
                                       "result": float(result), "clv": (book[i] * pc[i] - 1) if pc[i] else None,
                                       "kelly": kelly_fraction(prob, book[i])})
        if p.one_bet_per_match:
            best = {}
            for c in candidates:
                if c["match"] not in best or c["value"] > best[c["match"]]["value"]:
                    best[c["match"]] = c
            candidates = list(best.values())
        for c in sorted(candidates, key=lambda c: c["date"]):
            s = stake_fn(c["prob"], c["odds"], bankroll, c["conf"], p.staking, p.kelly_fraction, p.max_stake_pct)
            if s <= 0:
                continue
            pnl = s * ((c["odds"] - 1) * c["result"] if c["result"] > 0 else c["result"])
            bankroll += pnl
            bets.append({**c, "stake": s, "pnl": pnl, "bankroll": bankroll})

    summary = betting_summary(bets, p.bankroll)
    y = evals["y"]
    quality = {k: {"brier": brier(evals[k], y), "log_loss": log_loss(evals[k], y)} for k in ("model", "sharp", "blend")}
    by = lambda field: _group(bets, field)
    bands = [(1, 1.5), (1.5, 2), (2, 3), (3, 5), (5, 100)]
    for b in bets:
        b["band"] = next(f"{lo}-{hi if hi < 100 else '+'}" for lo, hi in bands if lo <= b["odds"] < hi)
    return {"params": asdict(p), "summary": summary, "quality": quality,
            "calibration": calibration(evals["blend"], y), "by_market": by("market"), "by_league": by("league"),
            "by_odds_band": by("band"), "n_evaluated": len(y),
            "bets": [{**b, "date": str(b["date"].date())} for b in bets[-500:]],
            "warning": "Bookmaker cible simulé par Bet365 : Betclic n'est pas présent dans l'historique gratuit."}


def _group(bets: list[dict], field: str) -> list[dict]:
    out = {}
    for b in bets:
        g = out.setdefault(str(b.get(field)), {"key": str(b.get(field)), "n": 0, "staked": 0.0, "profit": 0.0})
        g["n"] += 1; g["staked"] += b["stake"]; g["profit"] += b["pnl"]
    for g in out.values():
        g["yield"] = g["profit"] / g["staked"] if g["staked"] else 0
        g["staked"], g["profit"] = round(g["staked"], 2), round(g["profit"], 2)
    return sorted(out.values(), key=lambda g: -g["n"])
