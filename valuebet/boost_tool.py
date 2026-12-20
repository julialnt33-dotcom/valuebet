"""Données de l'outil « Évaluer une cote boostée ».

Les bookmakers n'exposent pas leurs cotes boostées dans une source gratuite : l'utilisateur tape la cote boostée
dans l'application, qui calcule la vraie chance du pari à partir des données publiées ici, match par match :

- la grille des scores (match entier, 1re et 2e mi-temps, 0 à 7 buts par équipe). Priorité à la grille reconstituée
  à partir des prix de Pinnacle (la plus juste) ; à défaut, celle d'OddsMaker ou du modèle Elo (coupes d'Europe) ;
- la chance de marquer de chaque joueur coté comme buteur chez Betclic, Winamax ou Unibet : cote médiane des
  bookmakers, marge retirée (environ 18 %, la marge habituelle de ces marchés en France).

Le calcul lui-même (combinés compris) est fait dans l'application : voir boostEval() dans web_cloud/index.html.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

import numpy as np

SIZE = 8                  # 0 à 7 buts par équipe
SCORER_KEEP = 0.71        # part de 1/cote qui se réalise sur les buteurs (115 paris réglés au 16 déc. 2026 : 18 gagnés pour 25,3 annoncés ; avant 0,82)
HORIZON_D = 4             # matchs des 4 prochains jours


def _grid(m) -> list | None:
    if m is None:
        return None
    m = np.asarray(m, dtype=float)
    g = np.zeros((SIZE, SIZE))
    n = min(SIZE, m.shape[0])
    g[:n, :n] = m[:n, :n]
    return [[(round(float(x), 4) if x >= 5e-5 else 0) for x in row] for row in g]


def grids(imp, mp) -> tuple[str, dict] | None:
    """Grilles du match : Pinnacle reconstitué en priorité, sinon OddsMaker ou Elo."""
    if imp is not None and getattr(imp, "ft", None) is not None:
        return "marché" if getattr(imp, "live", False) else "Pinnacle", {"ft": _grid(imp.ft), "fh": _grid(imp.fh), "sh": _grid(imp.sh)}
    if mp is not None and hasattr(mp, "m1"):
        return ("Elo" if hasattr(mp, "elo") else "OddsMaker"), {"ft": _grid(mp.ft), "fh": _grid(mp.m1), "sh": _grid(mp.m2)}
    if isinstance(mp, np.ndarray):
        return "modèle de buts", {"ft": _grid(mp)}
    return None


def scorers(quotes: list, event: str) -> list[dict]:
    """Chance de marquer de chaque joueur (au moins un but), à partir des cotes buteur des bookmakers français."""
    by = {}
    for q in quotes:
        if q.event == event and q.market == "ANYTIME_GOALSCORER" and q.period == "FULL_TIME" and q.book != "ps3838" and q.odds > 1:
            name = q.label.split(" : ", 1)[-1]
            d = by.setdefault(q.outcome, {"name": name, "odds": {}})
            d["odds"][q.book] = q.odds
    out = []
    for k, d in by.items():
        p = SCORER_KEEP * median(1 / o for o in d["odds"].values())
        if 0.005 < p < 0.95:
            out.append({"k": k, "name": d["name"], "p": round(p, 4)})
    return sorted(out, key=lambda x: -x["p"])


def export(events: dict, quotes: list, mps: dict, imps: dict, now: datetime) -> list[dict]:
    out = []
    end = now + timedelta(days=HORIZON_D)
    for eid, e in sorted(events.items(), key=lambda kv: kv[1]["start"]):
        if not (now < e["start"] < end):
            continue
        g = grids((imps or {}).get(eid), mps.get(eid))
        if not g:
            continue
        src, gr = g
        out.append({"event": eid, "match": f"{e['home']} – {e['away']}", "home": e["home"], "away": e["away"],
                    "league": e["league"], "start": e["start"].isoformat(), "source": src, **gr,
                    "players": scorers(quotes, eid)})
    return out
