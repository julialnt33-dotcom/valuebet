"""Statistiques d'équipe réelles tirées de football-data.co.uk (aucune valeur inventée).

Colonnes utilisées quand elles existent : FTHG/FTAG (buts), HTHG/HTAG (mi-temps), HS/AS (tirs),
HST/AST (tirs cadrés), HC/AC (corners), HF/AF (fautes), HY/AY (jaunes), HR/AR (rouges).
Une statistique absente du fichier est renvoyée comme None et affichée « n/d ».
Chaque bloc indique sa source, la date de téléchargement du fichier et le nombre de matchs utilisés.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import settings

COLS = {"shots": ("HS", "AS"), "shots_on_target": ("HST", "AST"), "corners": ("HC", "AC"),
        "fouls": ("HF", "AF"), "yellows": ("HY", "AY"), "reds": ("HR", "AR"), "ht_goals": ("HTHG", "HTAG")}


def _mean(series: pd.Series):
    s = pd.to_numeric(series, errors="coerce").dropna()
    return round(float(s.mean()), 2) if len(s) else None


def retrieved_at(code: str) -> str | None:
    files = list(Path(settings.history_dir).glob(f"{code}_*.csv"))
    if not files:
        return None
    return datetime.fromtimestamp(max(f.stat().st_mtime for f in files)).strftime("%Y-%m-%d %H:%M")


def team_view(df: pd.DataFrame, team: str, before: datetime) -> pd.DataFrame:
    """Matchs de l'équipe avant `before`, vus de son côté (for/against)."""
    d = df[(df["date"] < before) & ((df["home"] == team) | (df["away"] == team))].dropna(subset=["hg", "ag"])
    rows = []
    for _, r in d.iterrows():
        home = r["home"] == team
        row = {"date": r["date"], "venue": "dom" if home else "ext", "opponent": r["away"] if home else r["home"],
               "gf": r["hg"] if home else r["ag"], "ga": r["ag"] if home else r["hg"]}
        for name, (h, a) in COLS.items():
            if h in r and a in r:
                row[f"{name}_for"] = r[h] if home else r[a]
                row[f"{name}_against"] = r[a] if home else r[h]
        rows.append(row)
    return pd.DataFrame(rows)


def _block(v: pd.DataFrame) -> dict:
    if v.empty:
        return {"matches": 0}
    pts = (v["gf"] > v["ga"]) * 3 + (v["gf"] == v["ga"])
    out = {"matches": int(len(v)), "wins": int((v["gf"] > v["ga"]).sum()), "draws": int((v["gf"] == v["ga"]).sum()),
           "losses": int((v["gf"] < v["ga"]).sum()), "points_per_match": round(float(pts.mean()), 2),
           "goals_for": _mean(v["gf"]), "goals_against": _mean(v["ga"]),
           "clean_sheets": int((v["ga"] == 0).sum()), "failed_to_score": int((v["gf"] == 0).sum()),
           "over_2_5": int(((v["gf"] + v["ga"]) > 2.5).sum()), "btts": int(((v["gf"] > 0) & (v["ga"] > 0)).sum()),
           "form": "".join("V" if g > a else "N" if g == a else "D" for g, a in zip(v["gf"][-5:], v["ga"][-5:]))}
    for name in COLS:
        if f"{name}_for" in v:
            out[f"{name}_for"] = _mean(v[f"{name}_for"])
            out[f"{name}_against"] = _mean(v[f"{name}_against"])
    return out


def team_stats(df: pd.DataFrame, team: str, before: datetime) -> dict:
    v = team_view(df, team, before).sort_values("date") if not df.empty else pd.DataFrame()
    if v.empty:
        return {"team": team, "available": False}
    season_start = before - pd.Timedelta(days=330)
    cur = v[v["date"] >= season_start]
    return {"team": team, "available": True,
            "last5": _block(v.tail(5)), "last10": _block(v.tail(10)), "last15": _block(v.tail(15)),
            "season": _block(cur), "home": _block(cur[cur["venue"] == "dom"]), "away": _block(cur[cur["venue"] == "ext"]),
            "last_match": str(v["date"].max().date())}


def head_to_head(df: pd.DataFrame, home: str, away: str, before: datetime, n: int = 6) -> list[dict]:
    d = df[(df["date"] < before) & (((df["home"] == home) & (df["away"] == away)) |
                                    ((df["home"] == away) & (df["away"] == home)))].dropna(subset=["hg", "ag"])
    return [{"date": str(r["date"].date()), "home": r["home"], "away": r["away"], "score": f"{int(r['hg'])}-{int(r['ag'])}"}
            for _, r in d.sort_values("date", ascending=False).head(n).iterrows()]
