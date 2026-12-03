"""Historique gratuit football-data.co.uk : résultats + cotes (dont Pinnacle d'ouverture et de clôture).

Fichiers : https://www.football-data.co.uk/mmz4281/{saison}/{code}.csv  (ex. 2526/F1.csv = Ligue 1 2025-26).
Utilisé pour (1) entraîner le modèle, (2) le backtest, (3) régler les paris en secours.
Limite : Betclic n'y figure pas ; le backtest utilise Bet365 comme approximation d'un bookmaker « grand public ».
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

from ..config import settings

log = logging.getLogger(__name__)
URL = "https://www.football-data.co.uk/mmz4281/{season}/{code}.csv"


def download(code: str, seasons: list[str] | None = None, dest: str | None = None, force_current=True) -> list[Path]:
    dest_dir = Path(dest or settings.history_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    seasons = seasons or settings.history_seasons
    out = []
    for i, season in enumerate(seasons):
        path = dest_dir / f"{code}_{season}.csv"
        is_current = i == len(seasons) - 1
        if path.exists() and not (is_current and force_current):
            out.append(path)
            continue
        try:
            r = requests.get(URL.format(season=season, code=code), timeout=30)
            if r.status_code == 200 and len(r.content) > 200:
                path.write_bytes(r.content)
                out.append(path)
            else:
                log.warning("Pas de fichier %s %s (HTTP %s)", code, season, r.status_code)
        except requests.RequestException as e:
            log.warning("Téléchargement %s %s impossible : %s", code, season, e)
            if path.exists():
                out.append(path)
    return out


def load(code: str, dest: str | None = None) -> pd.DataFrame:
    """Charge tous les CSV d'une compétition, colonnes normalisées : date, home, away, hg, ag + cotes."""
    dest_dir = Path(dest or settings.history_dir)
    frames = []
    for p in sorted(dest_dir.glob(f"{code}_*.csv")):
        try:
            df = pd.read_csv(p, encoding="latin-1", on_bad_lines="skip")
        except Exception as e:  # fichier corrompu : on l'ignore mais on le signale
            log.warning("Lecture impossible %s : %s", p, e)
            continue
        frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["date", "home", "away", "hg", "ag"])
    df = pd.concat(frames, ignore_index=True)
    df = df.dropna(subset=["HomeTeam", "AwayTeam", "Date"]).copy()
    df["date"] = pd.to_datetime(df["Date"] + " " + df.get("Time", pd.Series("15:00", index=df.index)).fillna("15:00"),
                                dayfirst=True, errors="coerce")
    df = df.dropna(subset=["date"])
    df = df.rename(columns={"HomeTeam": "home", "AwayTeam": "away", "FTHG": "hg", "FTAG": "ag"})
    df = df.drop_duplicates(subset=["date", "home", "away"]).sort_values("date").reset_index(drop=True)
    df["league_code"] = code
    return df


def data_quality(df: pd.DataFrame) -> dict:
    """Indicateurs de qualité des données d'une compétition."""
    if df.empty:
        return {"matches": 0, "seasons": 0, "has_pinnacle": False, "last_date": None}
    return {"matches": int(len(df)), "seasons": int(df["date"].dt.year.nunique()),
            "has_pinnacle": bool("PSH" in df and df["PSH"].notna().mean() > 0.8),
            "last_date": str(df["date"].max().date())}
