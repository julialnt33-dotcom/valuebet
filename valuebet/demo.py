"""Données de DÉMONSTRATION entièrement fictives (équipes, scores, cotes).

Sert à tester la chaîne complète sans clé API. Toutes les données portent la source « DEMO »
et l'interface affiche un bandeau rouge tant qu'elles sont présentes. Ne jamais parier dessus.

Principe : un « vrai » modèle de Dixon-Coles caché génère les résultats. Les cotes Pinnacle
sont proches des vraies probabilités (marge ~2,5 %), les cotes Betclic sont plus bruitées
(marge ~7 %) : certaines sélections présentent donc une value réelle, d'autres une fausse.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .markets import SelKey, fair_odds_from_matrix
from .models.dixon_coles import DixonColes

DEMO_LEAGUE = "demo_ligue_fictive"
TEAMS = ["FC Alpha", "AS Bravo", "Racing Charlie", "Olympique Delta", "Stade Echo", "US Foxtrot",
         "SC Golf", "AC Hotel", "FC India", "Juliett AC", "Kilo United", "Lima Sport", "Mike City",
         "November FC", "Oscar Athletic", "Papa Rovers", "Quebec SC", "Romeo FC", "Sierra AS", "Tango FC"]


def _true_model(rng: np.random.Generator) -> DixonColes:
    m = DixonColes()
    strength = np.sort(rng.normal(0, 0.35, len(TEAMS)))[::-1]
    m.attack = {t: float(s * 0.6 + rng.normal(0, 0.1)) for t, s in zip(TEAMS, strength)}
    mean_att = np.mean(list(m.attack.values()))
    m.attack = {t: a - mean_att for t, a in m.attack.items()}
    m.defence = {t: float(s * 0.5 + rng.normal(0, 0.1)) for t, s in zip(TEAMS, strength)}
    m.home_adv, m.rho, m.teams = 0.22, -0.08, list(TEAMS)
    return m


def _sample_score(model: DixonColes, home: str, away: str, rng) -> tuple[int, int]:
    mat = model.score_matrix(home, away)
    k = rng.choice(mat.size, p=mat.ravel())
    return divmod(int(k), mat.shape[1])


def _price(p: float, margin: float, noise: float, rng) -> float:
    p_b = min(0.97, max(0.02, p * (1 + margin) * math.exp(rng.normal(0, noise))))
    return round(max(1.01, 1 / p_b), 2)


def _odds_set(model, home, away, rng, margin, noise) -> dict[SelKey, float]:
    mat = model.score_matrix(home, away)
    keys = [SelKey("h2h", s) for s in ("home", "draw", "away")]
    keys += [SelKey("totals", s, l) for l in (1.5, 2.5, 3.5) for s in ("over", "under")]
    keys += [SelKey("spreads", "home", -0.5), SelKey("spreads", "away", 0.5)]
    raw = {k: 1 / fair_odds_from_matrix(k, mat) * math.exp(rng.normal(0, noise)) for k in keys}
    groups = [keys[0:3]] + [keys[i:i + 2] for i in range(3, len(keys), 2)]
    out = {}
    for g in groups:  # chaque marché garde une marge réaliste (somme des probabilités = 1 + marge)
        tot = sum(raw[k] for k in g)
        for k in g:
            out[k] = round(max(1.01, 1 / (raw[k] / tot * (1 + margin))), 2)
    return out


def generate(history_dir: Path, now: datetime, seed: int = 7, seasons: int = 3, n_upcoming: int = 20):
    """Écrit un CSV au format football-data.co.uk et renvoie les matchs à venir avec leurs cotes."""
    rng = np.random.default_rng(seed)
    truth = _true_model(rng)
    rows = []
    start = now - timedelta(days=365 * seasons)
    d = start
    while d < now - timedelta(days=1):
        order = rng.permutation(TEAMS)
        for i in range(0, len(order), 2):
            h, a = order[i], order[i + 1]
            hg, ag = _sample_score(truth, h, a, rng)
            ps = _odds_set(truth, h, a, rng, 0.025, 0.02)
            ps_close = _odds_set(truth, h, a, rng, 0.02, 0.01)
            b365 = _odds_set(truth, h, a, rng, 0.07, 0.06)
            rows.append({
                "Div": "DEMO", "Date": d.strftime("%d/%m/%Y"), "Time": "20:00", "HomeTeam": h, "AwayTeam": a,
                "FTHG": hg, "FTAG": ag, "FTR": "H" if hg > ag else ("A" if hg < ag else "D"),
                "PSH": ps[SelKey("h2h", "home")], "PSD": ps[SelKey("h2h", "draw")], "PSA": ps[SelKey("h2h", "away")],
                "PSCH": ps_close[SelKey("h2h", "home")], "PSCD": ps_close[SelKey("h2h", "draw")],
                "PSCA": ps_close[SelKey("h2h", "away")],
                "B365H": b365[SelKey("h2h", "home")], "B365D": b365[SelKey("h2h", "draw")],
                "B365A": b365[SelKey("h2h", "away")],
                "P>2.5": ps[SelKey("totals", "over", 2.5)], "P<2.5": ps[SelKey("totals", "under", 2.5)],
                "PC>2.5": ps_close[SelKey("totals", "over", 2.5)], "PC<2.5": ps_close[SelKey("totals", "under", 2.5)],
                "B365>2.5": b365[SelKey("totals", "over", 2.5)], "B365<2.5": b365[SelKey("totals", "under", 2.5)],
            })
        d += timedelta(days=7)
        if d.month in (6, 7):  # trêve estivale
            d = d.replace(month=8, day=10)
    history_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(history_dir / "DEMO_all.csv", index=False)

    upcoming = []
    pairs = []
    for _ in range(2):  # deux journées à venir
        order = rng.permutation(TEAMS)
        pairs += [(order[2 * i], order[2 * i + 1]) for i in range(len(TEAMS) // 2)]
    for i, (h, a) in enumerate(pairs[:n_upcoming]):
        kickoff = (now + timedelta(hours=6 + 4 * i)).replace(minute=0, second=0, microsecond=0)
        upcoming.append({
            "id": f"demo-{i:03d}", "league": DEMO_LEAGUE, "home": h, "away": a, "commence_time": kickoff,
            "books": {"pinnacle": _odds_set(truth, h, a, rng, 0.025, 0.02),
                      "betclic_fr": _odds_set(truth, h, a, rng, 0.05, 0.08)},
        })
    return upcoming, truth


def seed(con, now: datetime | None = None, replay_days: int = 70) -> dict:
    """Remplit la base avec la ligue fictive : historique rejoué (prédictions puis règlement,
    sans information future) et matchs à venir. Utilise exactement le même pipeline que la production."""
    from . import db, pipeline
    from .config import settings

    settings.demo = True
    settings.dc_half_life_days = 400.0  # la ligue fictive est stationnaire : mémoire longue
    now = now or pipeline.utcnow()
    hist_dir = Path(settings.history_dir)
    upcoming, _ = generate(hist_dir, now)
    from .sources import football_data
    df = football_data.load("DEMO")
    league = DEMO_LEAGUE
    sharp, target = settings.sharp_book, settings.target_book

    def snap(eid, book, key, price, t):
        return {"event_id": eid, "bookmaker": book, "market": key.market, "selection": key.selection,
                "line": key.line, "price": float(price), "fetched_at": t.isoformat(), "source": "DEMO"}

    # ---- 1. rejeu des dernières semaines (Bet365 joue le rôle de Betclic dans l'historique fictif)
    past = df[(df["date"] >= now - timedelta(days=replay_days)) & (df["date"] < now - timedelta(hours=3))]
    cols = {SelKey("h2h", "home"): ("PSH", "PSCH", "B365H"), SelKey("h2h", "draw"): ("PSD", "PSCD", "B365D"),
            SelKey("h2h", "away"): ("PSA", "PSCA", "B365A"),
            SelKey("totals", "over", 2.5): ("P>2.5", "PC>2.5", "B365>2.5"),
            SelKey("totals", "under", 2.5): ("P<2.5", "PC<2.5", "B365<2.5")}
    n_replayed = 0
    for day, games in past.groupby(past["date"].dt.normalize()):
        ko = games["date"].min().to_pydatetime()
        t_open, t_close = ko - timedelta(hours=6), ko - timedelta(minutes=10)
        events, snaps = [], []
        for _, g in games.iterrows():
            eid = f"demo-h-{g['date']:%Y%m%d}-{g['home'][:6]}-{g['away'][:6]}".replace(" ", "")
            events.append({"id": eid, "league": league, "home": g["home"], "away": g["away"],
                           "commence_time": g["date"].to_pydatetime().isoformat(), "source": "DEMO"})
            for key, (op, cl, bk) in cols.items():
                snaps.append(snap(eid, sharp, key, g[op], t_open))
                snaps.append(snap(eid, sharp, key, g[cl], t_close))
                snaps.append(snap(eid, target, key, g[bk], t_open))
        pipeline.store_odds(con, events, snaps)
        pipeline._MODELS[league] = DixonColes(half_life_days=settings.dc_half_life_days).fit(df, ref_date=t_open)
        pipeline.cycle_select(con, now=t_open + timedelta(minutes=1), kind="demo-replay")
        for e, (_, g) in zip(events, games.iterrows()):
            pipeline.settle_event(con, e, (int(g["hg"]), int(g["ag"])))
        n_replayed += len(events)

    # ---- 2. modèle courant + matchs à venir
    model = DixonColes(half_life_days=settings.dc_half_life_days).fit(df, ref_date=now)
    pipeline._MODELS[league] = model
    con.execute("UPDATE models SET active=0 WHERE league=?", (league,))
    con.execute("INSERT INTO models(league, version, created_at, params, metrics, active) VALUES(?,?,?,?,?,1)",
                (league, settings.model_version, db.now_iso(), __import__("json").dumps(model.to_dict()),
                 __import__("json").dumps({"train_size": model.train_size})))
    db.kv_set(con, f"quality:{league}", football_data.data_quality(df))
    rng = np.random.default_rng(11)
    events, snaps = [], []
    for u in upcoming:
        events.append({"id": u["id"], "league": league, "home": u["home"], "away": u["away"],
                       "commence_time": u["commence_time"].isoformat(), "source": "DEMO"})
        for book, odds in u["books"].items():
            for key, price in odds.items():
                drift = float(np.exp(rng.normal(0, 0.03)))
                snaps.append(snap(u["id"], book, key, round(max(1.01, price * drift), 2), now - timedelta(hours=20)))
                snaps.append(snap(u["id"], book, key, price, now - timedelta(minutes=10)))
    pipeline.store_odds(con, events, snaps)
    res = pipeline.cycle_select(con, now=now)
    db.kv_set(con, "demo", True)
    return {"replayed_matches": n_replayed, "upcoming": len(upcoming), **res}
