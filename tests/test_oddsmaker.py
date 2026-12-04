"""OddsMaker : modèle maison, probabilités de tous les paris, règlement, auto-contrôle et branchement sur ValueBet."""
import sqlite3
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from valuebet import board_engine as be
from valuebet.boards import Quote
from valuebet.oddsmaker import tracker
from valuebet.oddsmaker.model import Config, MatchModel

NOW = datetime(2026, 12, 3, 12)
T = NOW.isoformat()


def _league(n_seasons=2, seed=1):
    """Championnat fictif : 12 équipes de forces connues, buts, mi-temps et tirs simulés."""
    rng = np.random.default_rng(seed)
    teams = [f"T{i}" for i in range(12)]
    strength = np.linspace(-0.45, 0.45, 12)
    rows, d = [], pd.Timestamp("2024-08-01")
    for s in range(n_seasons):
        for h in range(12):
            for a in range(12):
                if h == a:
                    continue
                lam, mu = np.exp(0.35 + strength[h] - strength[a]), np.exp(0.1 + strength[a] - strength[h])
                h1, a1 = rng.poisson(lam * 0.45), rng.poisson(mu * 0.45)
                h2, a2 = rng.poisson(lam * 0.55), rng.poisson(mu * 0.55)
                hst, ast = rng.poisson(lam * 3), rng.poisson(mu * 3)
                rows.append({"date": d, "home": teams[h], "away": teams[a], "hg": h1 + h2, "ag": a1 + a2,
                             "HTHG": h1, "HTAG": a1, "HS": hst + rng.poisson(7), "AS": ast + rng.poisson(6),
                             "HST": hst, "AST": ast})
                d += pd.Timedelta(hours=14)
    return pd.DataFrame(rows)


@pytest.fixture(scope="module")
def model():
    return MatchModel(Config(alpha=0.5)).fit(_league(), ref_date=pd.Timestamp("2026-06-01"))


def test_model_learns_strengths_and_halves(model):
    assert model.att["T11"] > model.att["T0"] and model.dfn["T11"] > model.dfn["T0"]
    assert 0.38 < model.f1h < 0.52 and 0.38 < model.f1a < 0.52
    assert {"S", "ST"} <= set(model.shots)
    mp = model.match("T11", "T0")
    assert mp.prob("MATCH_RESULT", "FULL_TIME", "", "HOME") > 0.6


def test_all_markets_are_coherent(model):
    mp = model.match("T6", "T5")
    p = lambda *a: mp.prob(*a, home="T6", away="T5")
    assert abs(sum(p("MATCH_RESULT", "FULL_TIME", "", o) for o in ("HOME", "DRAW", "AWAY")) - 1) < 1e-9
    assert abs(sum(p("HALF_TIME_FULL_TIME", "FULL_TIME", "", f"hf:{a}|{b}") for a in ("HOME", "DRAW", "AWAY")
                   for b in ("HOME", "DRAW", "AWAY")) - 1) < 1e-6
    # la somme mi-temps/fin de match « x / domicile » redonne la victoire à domicile
    assert abs(sum(p("HALF_TIME_FULL_TIME", "FULL_TIME", "", f"hf:{a}|HOME") for a in ("HOME", "DRAW", "AWAY"))
               - p("MATCH_RESULT", "FULL_TIME", "", "HOME")) < 1e-6
    assert abs(p("HALF_TIME_RESULT", "FIRST_HALF", "", "HOME") - p("MATCH_RESULT", "FIRST_HALF", "", "HOME")) < 1e-12
    assert abs(p("FIRST_TEAM_TO_SCORE", "FULL_TIME", "", "HOME") + p("FIRST_TEAM_TO_SCORE", "FULL_TIME", "", "AWAY")
               + p("FIRST_TEAM_TO_SCORE", "FULL_TIME", "", "NEITHER") - 1) < 1e-9
    assert abs(p("FIRST_TEAM_TO_SCORE", "FULL_TIME", "", "NEITHER") - p("CORRECT_SCORE", "FULL_TIME", "", "s:0-0")) < 1e-3
    assert abs(sum(p("HALF_WITH_MOST_GOALS", "FULL_TIME", "", o) for o in ("FIRST_HALF", "EQUAL", "SECOND_HALF")) - 1) < 1e-9
    # handicap asiatique −0,5 = victoire ; 0 = remboursé si nul ; +0,5 adverse = complément
    assert abs(p("ASIAN_HANDICAP", "FULL_TIME", "-0.5", "HOME") - p("MATCH_RESULT", "FULL_TIME", "", "HOME")) < 1e-9
    assert abs(p("ASIAN_HANDICAP", "FULL_TIME", "0", "HOME") - p("DRAW_NO_BET", "FULL_TIME", "", "HOME")) < 1e-9
    assert abs(p("ASIAN_HANDICAP", "FULL_TIME", "-1.5", "HOME") + p("ASIAN_HANDICAP", "FULL_TIME", "1.5", "AWAY") - 1) < 1e-9
    assert p("ASIAN_HANDICAP", "FULL_TIME", "-0.25", "HOME") is None          # quart de ligne non traité
    assert abs(sum(p("EUROPEAN_HANDICAP", "FULL_TIME", "-1", o) for o in ("HOME", "DRAW", "AWAY")) - 1) < 1e-9
    q = lambda o: mp.prob("WINNING_MARGIN", "FULL_TIME", "", o, home="Olympique Lyonnais", away="OGC Nice")
    wm = [q(f"n:{t} par exactement {k} but") for t in ("lyon", "nice") for k in (1, 2)]
    wm += [q(f"n:{t} par 3 buts ou plus") for t in ("lyon", "nice")]
    assert abs(sum(wm) + q("n:nul") - 1) < 1e-6
    assert abs(q("n:lyon gagne d au moins 3 buts d ecart") - q("n:lyon par 3 buts ou plus")) < 1e-12
    assert q("n:dijon par 1 but") is None
    assert 0 < p("SHOTS_ON_TARGET_OVER_UNDER", "FULL_TIME", "7.5", "OVER") < 1
    assert p("ANYTIME_GOALSCORER", "FULL_TIME", "", "p:x") is None


def test_settlement_of_every_family():
    r = {"fh": 2, "fa": 1, "hh": 0, "ha": 1, "HS": 14, "AS": 9, "HST": 5, "AST": 3}
    res = lambda *a: tracker.result(*a, r, "Lyon", "Nice")
    assert res("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:AWAY|HOME") == 1
    assert res("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:DRAW|HOME") == 0
    assert res("FIRST_TEAM_TO_SCORE", "FULL_TIME", "", "AWAY") == 1     # seul Nice a marqué en 1re mi-temps
    assert res("LAST_TEAM_TO_SCORE", "FULL_TIME", "", "HOME") == 1       # seul Lyon a marqué en 2e mi-temps
    assert res("HALF_WITH_MOST_GOALS", "FULL_TIME", "", "SECOND_HALF") == 1
    assert res("HOME_WIN_EITHER_HALF", "FULL_TIME", "", "YES") == 1
    assert res("AWAY_WIN_BOTH_HALVES", "FULL_TIME", "", "YES") == 0
    assert res("ASIAN_HANDICAP", "FULL_TIME", "-1", "HOME") is None       # remboursé
    assert res("ASIAN_HANDICAP", "FULL_TIME", "-0.5", "HOME") == 1
    assert res("WINNING_MARGIN", "FULL_TIME", "", "n:lyon par exactement 1 but") == 1
    assert res("SHOTS_OVER_UNDER", "FULL_TIME", "22.5", "OVER") == 1
    assert res("HOME_SHOTS_ON_TARGET_OVER_UNDER", "FULL_TIME", "5.5", "UNDER") == 1
    assert res("MATCH_RESULT", "SECOND_HALF", "", "HOME") == 1
    r2 = {"fh": 1, "fa": 1, "hh": 1, "ha": 1}
    assert tracker.result("FIRST_TEAM_TO_SCORE", "FULL_TIME", "", "HOME", r2) is None   # ordre inconnu


def test_tracker_learns_and_cuts_a_bad_type():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(tracker.SCHEMA)
    rng = np.random.default_rng(3)
    rows = []
    for k in range(400):
        p_true = rng.uniform(0.2, 0.8)
        won = float(rng.random() < p_true)
        # tirs : modèle juste ; mi-temps/fin de match : modèle faux (bruit), marché juste
        rows.append((f"e{k}", "SHOTS_OVER_UNDER", "FULL_TIME", "20.5", "OVER", "l", "2026-01-01", "v", p_true,
                     min(0.95, max(0.05, p_true + rng.normal(0, 0.08))), 0, T, won, T))
        rows.append((f"e{k}", "HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:HOME|HOME", "l", "2026-01-01", "v",
                     float(rng.uniform(0.05, 0.95)), p_true, 1, T, won, T))
    con.executemany("INSERT INTO om_pred VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    learned = tracker.fit(con)
    shots, htft = learned["types"]["tirs · match"], learned["types"]["scores et combinés · match"]
    assert shots["poids_optimal"] >= 0.4 and shots["poids"] > tracker.PRIOR_W and not shots["coupé"]
    assert htft["coupé"] and htft["poids_optimal"] == 0
    ap = tracker.Applier(learned)
    assert ap.adjust("HALF_TIME_FULL_TIME", "FULL_TIME", 0.3) == (None, 0.0)
    p, w = ap.adjust("SHOTS_OVER_UNDER", "FULL_TIME", 0.5)
    assert p is not None and w > 0.15


def test_valuebet_uses_oddsmaker_without_pinnacle(model):
    """Un pari que Pinnacle ne cote pas (mi-temps/fin de match) reçoit une probabilité d'OddsMaker."""
    mp = model.match("T11", "T0")
    events = {"m1": {"home": "T11", "away": "T0", "start": NOW + timedelta(days=1), "league": "soccer_epl"}}
    p_hh = mp.prob("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:HOME|HOME")
    quotes = [Quote("m1", b, "HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:HOME|HOME", "MT/FM : 1/1", o, T)
              for b, o in (("betclic", 1.0 / p_hh * 1.25), ("winamax", 1.0 / p_hh * 0.9), ("unibet-fr", 1.0 / p_hh * 0.92))]
    res = be.evaluate(quotes, events, {"m1": mp}, NOW, {"om": tracker.Applier(None)})
    b = next(x for x in res["stats"] + res["errors"] if x.book == "betclic")
    assert b.sources["modèle"] == pytest.approx(p_hh) and b.sources["Pinnacle"] is None
    assert any("OddsMaker" in w for w in b.why)
    # un type coupé par l'auto-contrôle n'est plus utilisé
    cut = tracker.Applier({"types": {"scores et combinés · match": {"coupé": True}}})
    res = be.evaluate(quotes, events, {"m1": mp}, NOW, {"om": cut})
    assert all(x.sources["modèle"] is None for x in res["stats"] + res["errors"])


def test_freeze_then_settle_cycle(model, monkeypatch):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(tracker.SCHEMA)
    con.execute("CREATE TABLE c_events (id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, start TEXT, radar TEXT)")
    start = NOW + timedelta(hours=5)
    events = {"m1": {"home": "T3", "away": "T8", "start": start, "league": "soccer_epl"}}
    quotes = [Quote("m1", b, "MATCH_RESULT", "FULL_TIME", "", o, o, v, T) for b, odds in
              (("ps3838", (2.6, 3.3, 2.8)), ("betclic", (2.5, 3.2, 2.7))) for o, v in zip(("HOME", "DRAW", "AWAY"), odds)]
    assert tracker.freeze(con, events, {"m1": model.match("T3", "T8")}, quotes, NOW, "v1") == 3
    row = con.execute("SELECT * FROM om_pred WHERE outcome='HOME'").fetchone()
    assert row["sharp"] == 1 and 0.3 < row["p_market"] < 0.4
    monkeypatch.setattr(tracker, "scores", lambda con, ev: {"m1": {"fh": 2, "fa": 0, "hh": 1, "ha": 0, "home": "T3", "away": "T8"}})
    assert tracker.settle(con, NOW + timedelta(days=1)) == 3
    won = {r["outcome"]: r["won"] for r in con.execute("SELECT outcome, won FROM om_pred")}
    assert won == {"HOME": 1.0, "DRAW": 0.0, "AWAY": 0.0}


def test_walk_forward_has_no_lookahead():
    from valuebet.oddsmaker.tune import score, walk_forward
    df = _league(n_seasons=3)
    pred = walk_forward(df, Config(), df["date"].iloc[300], df["date"].iloc[340], step_days=7)
    assert len(pred) > 20
    first = pred.iloc[0]
    # le modèle de la 1re semaine prédite n'a été entraîné qu'avec les matchs antérieurs
    m = MatchModel(Config()).fit(df, ref_date=df["date"].iloc[300])
    assert m.n_train == (df["date"] < df["date"].iloc[300]).sum()
    s = score(pred)
    assert s["1N2"]["modèle"] < s["1N2"]["fréquences seules"]


def test_errors_are_checked_by_oddsmaker(model):
    """Sans Pinnacle, une « erreur » (cote bien au-dessus des autres bookmakers) que nos cotes contredisent
    nettement est écartée ; celle qu'elles confirment est gardée et marquée."""
    mp = model.match("T11", "T0")
    events = {"m1": {"home": "T11", "away": "T0", "start": NOW + timedelta(days=1), "league": "soccer_epl"}}
    p = mp.prob("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:HOME|HOME")

    def run(betclic_odds, others_fair):
        qs = [Quote("m1", b, "HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:HOME|HOME", "MT/FM : 1/1", o, T)
              for b, o in (("betclic", betclic_odds), ("winamax", others_fair * 0.88), ("unibet-fr", others_fair * 0.9))]
        return [e for e in be.evaluate(qs, events, {"m1": mp}, NOW, {"om": tracker.Applier(None)})["errors"]
                if e.book == "betclic"]
    # autres bookmakers sous-évalués (cote juste des autres = 1/p × 0,6) : Betclic semble « en erreur » à 1/p × 0,8,
    # mais nos cotes disent que 1/p × 0,8 reste 20 % sous le prix juste → écartée
    assert run(1 / p * 0.8, 1 / p * 0.6) == []
    # Betclic à 1/p × 1,2 : nos cotes confirment (+20 %) → gardée et marquée
    ok = run(1 / p * 1.2, 1 / p * 0.95)
    assert ok and ok[0].om_edge > 0.15 and any("confirment" in w for w in ok[0].why)
