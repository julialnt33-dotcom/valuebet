"""Fiche statistique de chaque équipe (principe 5), à partir des matchs de championnat de football-data.co.uk.

Pour chaque équipe : forme sur 5 et 10 matchs, buts marqués et encaissés, « occasions » estimées à partir des tirs
(seule donnée gratuite proche des xG), bilan à domicile ou à l'extérieur, jours de repos depuis le dernier match
(coupes d'Europe comprises quand elles sont dans la base), confrontations directes, note Elo.

Ce qui entre dans les probabilités : les modèles (OddsMaker, Elo) utilisent déjà les buts, les tirs, la forme récente
(les matchs récents pèsent plus) et l'avantage du terrain. Le repos et les confrontations directes sont affichés pour
information : ils ne sont pas ajoutés au calcul tant qu'un test sur les saisons passées n'a pas montré qu'ils
améliorent les pronostics. Blessures, suspensions et motivation : pas de source gratuite ; le prix de Pinnacle, qui
sert de référence, en tient compte.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from .teams import match_team

XG_ON, XG_OFF = 0.29, 0.03          # buts « attendus » par tir cadré / non cadré (moyennes des grands championnats)


def load_all(history_dir: str | None = None) -> pd.DataFrame:
    from .config import settings
    from .sources import football_data
    d = Path(history_dir or settings.history_dir)
    codes = sorted({p.name.split("_")[0] for p in d.glob("*_*.csv")} - {"DEMO"})
    frames = [football_data.load(c, dest=str(d)) for c in codes]
    frames = [f for f in frames if len(f)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "home", "away", "hg", "ag"])


class TeamStats:
    def __init__(self, df: pd.DataFrame, now: datetime, extra_dates: dict | None = None):
        self.df = df[df["date"] < pd.Timestamp(now)].dropna(subset=["home", "away", "hg", "ag"]).sort_values("date")
        self.now = now
        self.teams = sorted(set(self.df["home"]) | set(self.df["away"]))
        self.extra = extra_dates or {}        # {nom bookmaker: [dates de matchs hors championnat]}
        self._cache = {}

    def name(self, bookmaker_name: str) -> str | None:
        if bookmaker_name not in self._cache:
            self._cache[bookmaker_name] = match_team(bookmaker_name, self.teams)
        return self._cache[bookmaker_name]

    def profile(self, bookmaker_name: str, side: str, at: datetime | None = None) -> dict | None:
        """Fiche d'une équipe ; `at` = coup d'envoi du match (jours de repos comptés jusque-là)."""
        at = at or self.now
        t = self.name(bookmaker_name)
        if not t:
            return None
        m = self.df[(self.df["home"] == t) | (self.df["away"] == t)].tail(10)
        if m.empty:
            return None
        rows = []
        for _, r in m.iterrows():
            home = r["home"] == t
            gf, ga = (r["hg"], r["ag"]) if home else (r["ag"], r["hg"])
            sf = _xg(r, "H" if home else "A")
            sa = _xg(r, "A" if home else "H")
            rows.append({"date": r["date"], "home": home, "gf": int(gf), "ga": int(ga), "xgf": sf, "xga": sa,
                         "res": "V" if gf > ga else "N" if gf == ga else "D", "opp": r["away"] if home else r["home"]})
        pts = lambda rr: sum({"V": 3, "N": 1, "D": 0}[x["res"]] for x in rr) / max(1, len(rr))
        venue = [x for x in rows if x["home"] == (side == "home")]
        last = max([rows[-1]["date"].to_pydatetime()] + [d for d in self.extra.get(bookmaker_name, []) if d < at - timedelta(hours=3)])
        xs = [x for x in rows if x["xgf"] is not None]
        return {
            "équipe": t, "forme5": "".join(x["res"] for x in rows[-5:]), "points5": round(pts(rows[-5:]), 2),
            "points10": round(pts(rows), 2), "buts_pour10": round(sum(x["gf"] for x in rows) / len(rows), 2),
            "buts_contre10": round(sum(x["ga"] for x in rows) / len(rows), 2),
            "occasions_pour10": round(sum(x["xgf"] for x in xs) / len(xs), 2) if xs else None,
            "occasions_contre10": round(sum(x["xga"] for x in xs) / len(xs), 2) if xs else None,
            "lieu": "domicile" if side == "home" else "extérieur", "matchs_lieu": len(venue),
            "points_lieu": round(pts(venue), 2) if venue else None,
            "repos_jours": (at - last).days,
            "ancien": (self.now - rows[-1]["date"].to_pydatetime()).days > 45,   # historique pas à jour
            "derniers": [f"{'dom.' if x['home'] else 'ext.'} {x['opp']} {x['gf']}-{x['ga']}" for x in rows[-5:]][::-1],
        }

    def h2h(self, home: str, away: str, n: int = 5) -> list[str]:
        h, a = self.name(home), self.name(away)
        if not h or not a:
            return []
        m = self.df[((self.df["home"] == h) & (self.df["away"] == a)) | ((self.df["home"] == a) & (self.df["away"] == h))].tail(n)
        return [f"{r['date']:%d/%m/%Y} {r['home']} {int(r['hg'])}-{int(r['ag'])} {r['away']}" for _, r in m.iloc[::-1].iterrows()]


def _xg(r, side: str) -> float | None:
    try:
        s, st = float(r[f"{side}S"]), float(r[f"{side}ST"])
        if math.isnan(s) or math.isnan(st):
            return None
        return XG_ON * st + XG_OFF * max(0.0, s - st)
    except (KeyError, TypeError, ValueError):
        return None


def profiles(con, events: dict, event_ids: set, now: datetime) -> dict:
    """{event: {"home": fiche, "away": fiche, "h2h": [...], "elo": (nom, note, nom, note)}} pour les matchs affichés."""
    from . import db, elo
    df = load_all()
    if df.empty:
        return {}
    extra = {}
    for r in db.rows(con, "SELECT home, away, start FROM c_events WHERE start < ?", (now.isoformat(),)):
        for t in (r["home"], r["away"]):
            extra.setdefault(t, []).append(datetime.fromisoformat(r["start"]))
    ts = TeamStats(df, now, extra)
    rt = elo.ratings(con)
    out = {}
    for eid in event_ids:
        e = events.get(eid)
        if not e:
            continue
        item = {"home": ts.profile(e["home"], "home", e["start"]), "away": ts.profile(e["away"], "away", e["start"]),
                "h2h": ts.h2h(e["home"], e["away"])}
        if rt:
            h, a = elo.find(e["home"], rt), elo.find(e["away"], rt)
            if h and a:
                item["elo"] = [h, round(rt[h]["elo"]), a, round(rt[a]["elo"])]
        if item["home"] or item["away"] or item.get("elo"):
            out[eid] = item
    return out
