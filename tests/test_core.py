"""Tests du cœur de calcul : python -m pytest -q"""
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from valuebet.backtest import BTParams, run
from valuebet.engine import evaluate_event
from valuebet.markets import SelKey, expected_value, fair_odds_from_matrix, outcome_probs
from valuebet.models.dixon_coles import DixonColes
from valuebet.models.margin import fair_probs, overround
from valuebet.staking import cap_exposure, kelly_fraction, stake, value_pct
from valuebet.teams import match_team


def test_value_formula_example_du_cahier_des_charges():
    # 60 % estimé, cote Betclic 2,10 -> cote juste 1,67, proba implicite 47,62 %, value +26 %
    assert round(1 / 0.60, 2) == 1.67
    assert round(1 / 2.10, 4) == 0.4762
    assert round(value_pct(0.60, 2.10), 2) == 0.26


@pytest.mark.parametrize("method", ["multiplicative", "power", "shin"])
def test_margin_removal_sums_to_one(method):
    probs = fair_probs([1.80, 3.60, 4.75], method)
    assert abs(sum(probs) - 1) < 1e-9
    assert overround([1.80, 3.60, 4.75]) > 0


def test_power_method_takes_more_margin_from_outsider():
    raw = [1 / 1.25, 1 / 4.5]
    mult = fair_probs([1.25, 4.5], "multiplicative")
    pw = fair_probs([1.25, 4.5], "power")
    assert pw[1] < mult[1] and pw[0] > mult[0]


def _matrix(lam=1.4, mu=1.1):
    from scipy.stats import poisson
    g = np.arange(11)
    return np.outer(poisson.pmf(g, lam), poisson.pmf(g, mu))


def test_markets_consistency():
    m = _matrix()
    m /= m.sum()
    p = lambda k: 1 / fair_odds_from_matrix(k, m)
    assert abs(p(SelKey("h2h", "home")) + p(SelKey("h2h", "draw")) + p(SelKey("h2h", "away")) - 1) < 1e-9
    assert abs(p(SelKey("totals", "over", 2.5)) + p(SelKey("totals", "under", 2.5)) - 1) < 1e-9
    # Draw No Bet : cote juste = cote juste du gain en excluant le nul
    ph, pa = p(SelKey("h2h", "home")), p(SelKey("h2h", "away"))
    assert abs(fair_odds_from_matrix(SelKey("dnb", "home"), m) - (ph + pa) / ph) < 1e-9
    # Ligne entière : remboursement possible
    o = outcome_probs(SelKey("totals", "over", 2.0), m)
    assert o["push"] > 0 and abs(sum(o.values()) - 1) < 1e-9
    # Quart de ligne : demi-gain / demi-perte
    q = outcome_probs(SelKey("spreads", "home", -0.25), m)
    assert q["half_loss"] > 0
    # Espérance nulle à la cote juste
    k = SelKey("spreads", "away", 0.75)
    assert abs(expected_value(k, m, fair_odds_from_matrix(k, m))) < 1e-9


def test_kelly_and_caps():
    assert kelly_fraction(0.5, 2.0) == 0
    assert kelly_fraction(0.6, 2.1) == pytest.approx((0.6 * 2.1 - 1) / 1.1)
    assert stake(0.6, 2.1, 1000, "élevée", "kelly", 0.25, 0.02) == 20.0   # plafond 2 %
    assert stake(0.6, 2.1, 1000, "faible") == 0.0                          # jamais de mise en confiance faible
    assert sum(cap_exposure([20] * 10, 1000, 0.10)) <= 100.0 + 1e-6


def test_no_martingale_stake_depends_only_on_bankroll():
    assert stake(0.55, 2.0, 900, "élevée") < stake(0.55, 2.0, 1000, "élevée")


def test_team_matching():
    teams = ["Paris SG", "Marseille", "Man United", "Man City", "St Etienne"]
    assert match_team("Paris Saint Germain", teams) == "Paris SG"
    assert match_team("Manchester United", teams) == "Man United"
    assert match_team("Manchester City", teams) == "Man City"
    assert match_team("AS Saint-Étienne", teams) == "St Etienne"
    assert match_team("Real Madrid", teams) is None


@pytest.fixture(scope="module")
def demo_df(tmp_path_factory):
    from valuebet.demo import generate
    from valuebet.sources import football_data
    d = tmp_path_factory.mktemp("hist")
    generate(d, datetime(2026, 12, 1))
    return football_data.load("DEMO", dest=str(d))


def test_dixon_coles_uses_only_past(demo_df):
    cutoff = demo_df["date"].iloc[len(demo_df) // 2]
    m = DixonColes().fit(demo_df, ref_date=cutoff)
    assert m.train_size == int((demo_df["date"] < cutoff).sum()) or m.train_size <= (demo_df["date"] < cutoff).sum()
    assert m.fitted_at == cutoff
    lam, mu = m.rates(m.teams[0], m.teams[1])
    assert 0.2 < lam < 4 and 0.2 < mu < 4


def test_engine_refuses_stale_and_started(demo_df):
    m = DixonColes().fit(demo_df)
    now = datetime(2026, 12, 2, 12)
    h, a = m.teams[0], m.teams[1]
    book = {SelKey("h2h", "home"): (2.5, now - timedelta(hours=6)), SelKey("h2h", "draw"): (3.4, now),
            SelKey("h2h", "away"): (3.0, now)}
    ev = {"id": "x", "league": "demo_ligue_fictive", "home": h, "away": a,
          "commence_time": now - timedelta(minutes=5), "books": {"betclic_fr": book}}
    cands = evaluate_event(ev, m, (h, a), now)
    assert all(not c.exploitable for c in cands)
    assert any("commencé" in r for c in cands for r in c.reasons_excluded)
    assert any("non vérifiée" in r for c in cands for r in cands[0].reasons_excluded)


def test_multi_bookmaker_best_price_and_errors():
    from valuebet.ranking import build_selections, top_errors, top_value
    now = datetime(2026, 12, 2, 12)
    ko = now + timedelta(days=1)
    pin = {SelKey("h2h", "home"): (2.00, now), SelKey("h2h", "draw"): (3.60, now), SelKey("h2h", "away"): (4.20, now)}
    mk = lambda h: {SelKey("h2h", "home"): (h, now), SelKey("h2h", "draw"): (3.40, now), SelKey("h2h", "away"): (3.90, now)}
    ev = {"id": "m1", "league": "soccer_france_ligue_one", "home": "A", "away": "B", "commence_time": ko,
          "books": {"pinnacle": pin, "betclic_fr": mk(2.02), "winamax_fr": mk(2.15), "unibet_fr": mk(2.05)}}
    cands = evaluate_event(ev, None, None, now)
    assert {c.bookmaker for c in cands} == {"betclic_fr", "winamax_fr", "unibet_fr"}
    home = [c for c in cands if c.key == SelKey("h2h", "home")]
    best = [c for c in home if c.best_price]
    assert len(best) == 1 and best[0].bookmaker == "winamax_fr"
    assert best[0].other_books == {"betclic_fr": 2.02, "unibet_fr": 2.05}
    # erreurs : une ligne par bookmaker ; meilleures cotes : une ligne par pari
    errs = top_errors(cands)
    assert errs[0].bookmaker == "winamax_fr" and len([c for c in errs if c.key == SelKey("h2h", "home")]) == 3
    vals = top_value(cands)
    assert len([c for c in vals if c.key == SelKey("h2h", "home")]) == 1
    sel = build_selections(cands, 1000)
    assert sel and sel[0].bookmaker == "winamax_fr" and 0 < sel[0].stake_pct <= 0.02
    assert any("meilleure cote chez Winamax" in c.decision for c in home if c.bookmaker == "betclic_fr")


def test_engine_without_any_independent_estimate_returns_nothing():
    now = datetime(2026, 12, 2, 12)
    ev = {"id": "x", "league": "x", "home": "A", "away": "B", "commence_time": now + timedelta(days=1),
          "books": {"betclic_fr": {SelKey("h2h", "home"): (2.0, now)}}}
    assert evaluate_event(ev, None, None, now) == []


def test_backtest_runs_and_no_future_leakage(demo_df):
    r = run(demo_df, BTParams(league_codes=["DEMO"], half_life_days=400))
    assert "summary" in r and r["n_evaluated"] > 0
    # Le modèle Pinnacle doit être mieux calibré que le modèle seul sur ces données
    assert r["quality"]["sharp"]["log_loss"] <= r["quality"]["model"]["log_loss"] + 0.01


SAMPLE = [{"id": "e1", "sport_key": "soccer_france_ligue_one", "commence_time": "2026-12-05T20:00:00Z",
           "home_team": "Paris Saint Germain", "away_team": "Lens", "bookmakers": [
               {"key": "betclic_fr", "title": "Betclic", "markets": [
                   {"key": "h2h", "outcomes": [{"name": "Paris Saint Germain", "price": 1.45},
                                               {"name": "Lens", "price": 6.2}, {"name": "Draw", "price": 4.4}]},
                   {"key": "totals", "outcomes": [{"name": "Over", "price": 1.62, "point": 2.5},
                                                  {"name": "Under", "price": 2.2, "point": 2.5}]}]},
               {"key": "pinnacle", "title": "Pinnacle", "markets": [
                   {"key": "h2h", "outcomes": [{"name": "Paris Saint Germain", "price": 1.50},
                                               {"name": "Lens", "price": 6.6}, {"name": "Draw", "price": 4.6}]},
                   {"key": "spreads", "outcomes": [{"name": "Paris Saint Germain", "price": 1.95, "point": -1.25},
                                                   {"name": "Lens", "price": 1.93, "point": 1.25}]}]}]}]


def test_odds_api_parsing_and_pipeline(tmp_path, monkeypatch):
    from valuebet import db, pipeline
    from valuebet.sources.odds_api import normalize_events
    events, snaps = normalize_events(SAMPLE, "soccer_france_ligue_one", "2026-12-04T10:00:00")
    assert len(events) == 1 and len(snaps) == 10
    keys = {(s["bookmaker"], s["market"], s["selection"], s["line"]) for s in snaps}
    assert ("betclic_fr", "h2h", "draw", None) in keys and ("pinnacle", "spreads", "home", -1.25) in keys

    class FakeAPI:
        remaining, used_last = 480, 3
        def events(self, league, hours_ahead=72): return [{"id": "e1"}] if league == "soccer_france_ligue_one" else []
        def odds(self, league): return SAMPLE

    con = db.connect(str(tmp_path / "t.db"))
    monkeypatch.setattr(pipeline, "utcnow", lambda: datetime(2026, 12, 4, 10, 5))
    rep = pipeline.cycle_odds(con, FakeAPI())
    assert "1 matchs" in rep["soccer_france_ligue_one"]
    res = pipeline.cycle_select(con, now=datetime(2026, 12, 4, 10, 5))
    assert res["candidates"] >= 3  # h2h comparable à Pinnacle ; totals sans référence ni modèle -> ignorés
    pipeline.settle_event(con, db.rows(con, "SELECT * FROM events")[0], (2, 1))
    settled = db.rows(con, "SELECT label, result, clv FROM predictions WHERE settled_at IS NOT NULL")
    assert any(r["result"] == 1 for r in settled) and all(r["clv"] is not None for r in settled)


def _seeded(tmp_path, monkeypatch):
    from valuebet import db, demo
    from valuebet.config import settings
    monkeypatch.setattr(settings, "history_dir", str(tmp_path / "h"))
    con = db.connect(str(tmp_path / "d.db"))
    res = demo.seed(con, now=datetime(2026, 12, 2, 1, 0))
    return con, res


def test_decision_journal_movements_alerts_and_real_bets(tmp_path, monkeypatch):
    from valuebet import db, pipeline
    con, res = _seeded(tmp_path, monkeypatch)
    preds = db.rows(con, "SELECT details, recommended FROM predictions WHERE run_id=?", (res["run_id"],))
    import json
    decisions = [json.loads(p["details"])["decision"] for p in preds]
    assert all(d.startswith(("retenu", "rejeté")) for d in decisions)
    assert sum(d.startswith("retenu") for d in decisions) == sum(p["recommended"] for p in preds)
    assert any("corrélés" in d or "pas de value" in d for d in decisions)
    # mouvements et alertes enregistrés
    assert db.rows(con, "SELECT COUNT(*) n FROM odds_moves")[0]["n"] == res["moves"]
    kinds = {a["kind"] for a in db.rows(con, "SELECT kind FROM alerts")}
    assert "nouvelle opportunité" in kinds
    # pari réel : réglé avec la cote réellement obtenue, distinct de la simulation
    p = db.rows(con, "SELECT * FROM predictions WHERE run_id=? AND recommended=1", (res["run_id"],))[0]
    con.execute("""INSERT INTO real_bets(created_at, prediction_id, event_id, market, selection, line, label, odds_taken, stake)
                   VALUES('x',?,?,?,?,?,?,?,10)""", (p["id"], p["event_id"], p["market"], p["selection"], p["line"], p["label"], 2.0))
    ev = db.rows(con, "SELECT * FROM events WHERE id=?", (p["event_id"],))[0]
    pipeline.settle_event(con, ev, (3, 0))
    b = db.rows(con, "SELECT * FROM real_bets")[0]
    assert b["settled_at"] is not None and b["pnl"] in (10.0, -10.0, 5.0, -5.0, 0.0)


def test_unjustified_move_detected(tmp_path):
    from valuebet import db, movements, pipeline
    con = db.connect(str(tmp_path / "m.db"))
    t0, t1 = datetime(2026, 12, 1, 10), datetime(2026, 12, 1, 12)
    ev = {"id": "e", "league": "x", "home": "A", "away": "B", "commence_time": "2026-12-03T20:00:00", "source": "t"}
    snaps = []
    for t, b_home in ((t0, 2.00), (t1, 2.30)):   # Betclic monte de 15 %
        for book, prices in (("betclic_fr", (b_home, 3.4, 3.6)), ("pinnacle", (2.05, 3.5, 3.9))):  # Pinnacle stable
            for sel, pr in zip(("home", "draw", "away"), prices):
                snaps.append({"event_id": "e", "bookmaker": book, "market": "h2h", "selection": sel, "line": None,
                              "price": pr, "fetched_at": t.isoformat(), "source": "t"})
    pipeline.store_odds(con, [ev], snaps)
    kinds = {m["kind"] for m in movements.detect_all(con, datetime(2026, 12, 1, 13))}
    assert "hausse anormale" in kinds and "variation sans justification" in kinds


def test_team_stats_are_real_or_none(demo_df):
    from valuebet.stats import team_stats, head_to_head
    t = demo_df["home"].iloc[0]
    s = team_stats(demo_df, t, demo_df["date"].max())
    assert s["available"] and s["last5"]["matches"] == 5 and len(s["last5"]["form"]) == 5
    assert "shots_for" not in s["season"]  # colonne absente de la source -> pas de valeur inventée
    assert isinstance(head_to_head(demo_df, t, demo_df["away"].iloc[0], demo_df["date"].max()), list)


def test_run_daily_with_extended_exploration(tmp_path, monkeypatch):
    """Cycle quotidien complet sur une API factice : cotes principales peu nombreuses -> exploration."""
    from valuebet import db, pipeline
    from valuebet.config import settings
    from valuebet.sources import football_data
    monkeypatch.setattr(football_data, "download", lambda *a, **k: [])
    monkeypatch.setattr(settings, "history_dir", str(tmp_path / "h"))
    now = datetime(2026, 12, 4, 9, 0)
    monkeypatch.setattr(pipeline, "utcnow", lambda: now)
    monkeypatch.setattr(db, "now_iso", lambda: now.isoformat())

    def ev(eid, home, away, b, p):
        return {"id": eid, "commence_time": "2026-12-05T18:00:00Z", "home_team": home, "away_team": away,
                "bookmakers": [{"key": "betclic_fr", "markets": [{"key": "h2h", "outcomes": [
                    {"name": home, "price": b[0]}, {"name": "Draw", "price": b[1]}, {"name": away, "price": b[2]}]}]},
                    {"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
                        {"name": home, "price": p[0]}, {"name": "Draw", "price": p[1]}, {"name": away, "price": p[2]}]}]}]}

    class FakeAPI:
        remaining, used_last = 470, 1
        def sports(self):
            return [{"key": "soccer_denmark_superliga", "group": "Soccer", "title": "Superliga", "has_outrights": False},
                    {"key": "soccer_norway_eliteserien", "group": "Soccer", "title": "Eliteserien", "has_outrights": False}]
        def events(self, league, hours_ahead=72):
            return [{"id": "x"}] if league in ("soccer_france_ligue_one", "soccer_denmark_superliga", "soccer_norway_eliteserien") else []
        def odds(self, league):
            if league == "soccer_france_ligue_one":
                return [ev("l1", "Lens", "Nice", (2.10, 3.30, 3.60), (2.15, 3.50, 3.70))]
            if league == "soccer_denmark_superliga":  # erreur Betclic sur l'extérieur
                return [ev("dk", "Brondby", "Midtjylland", (2.40, 3.40, 3.40), (2.30, 3.60, 3.10))]
            return [{"id": "no", "commence_time": "2026-12-05T18:00:00Z", "home_team": "A", "away_team": "B",
                     "bookmakers": [{"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
                         {"name": "A", "price": 2.0}, {"name": "Draw", "price": 3.4}, {"name": "B", "price": 3.8}]}]}]}]
        def scores(self, league, days_from=3):
            return []

    con = db.connect(str(tmp_path / "daily.db"))
    rep = pipeline.run_daily(con, FakeAPI())
    assert rep["matches"] == 2 and "Superliga" in rep["extended"]
    assert db.kv_get(con, "coverage:soccer_norway_eliteserien")["betclic"] == 0   # mémorisé : à ignorer 14 jours
    top = db.rows(con, "SELECT league, label, value FROM predictions WHERE rank_errors=1")
    assert top and top[0]["league"] == "soccer_denmark_superliga" and top[0]["value"] > 0
    # les volets sont remplis même pour les cotes sans value
    assert db.rows(con, "SELECT COUNT(*) n FROM predictions WHERE rank_value IS NOT NULL")[0]["n"] == 6
    # Eliteserien (Betclic absent) n'est plus explorée lors d'un nouveau passage
    again = pipeline.cycle_extended(con, FakeAPI(), force=True)
    assert "soccer_norway_eliteserien" not in again
    assert db.kv_get(con, "reports")[-1]["date"] == "2026-12-04"


def test_only_real_opportunities_are_pushed(tmp_path, monkeypatch):
    from valuebet import alerts, db
    from valuebet.config import settings
    monkeypatch.setattr(settings, "ntfy_url", "https://ntfy.sh/test-topic")
    sent = []
    class R:
        def raise_for_status(self): pass
    monkeypatch.setattr(alerts.requests, "post", lambda url, **kw: sent.append(kw["data"].decode()) or R())
    con = db.connect(str(tmp_path / "a.db"))
    for kind, msg in (("mouvement : baisse rapide", "bruit"), ("nouvelle opportunité", "Lens – Nice : Lens à 2,30")):
        con.execute("INSERT INTO alerts(created_at, kind, event_id, label, message, dedupe) VALUES('x',?,?,?,?,?)",
                    (kind, "e", "l", msg, kind))
    assert alerts.send_pending(con) == 1
    assert sent == ["Lens – Nice : Lens à 2,30"]
    assert {r["sent"] for r in db.rows(con, "SELECT sent FROM alerts")} == {1, 2}


def test_pulsescore_parsing_and_league_mapping():
    from valuebet.sources.pulsescore import map_league, parse_markets
    ev = {"markets": [
        {"canonicalMarket": "MATCH_RESULT", "period": "FULL_TIME", "selections": [
            {"canonicalOutcome": "HOME", "odds": 2.25}, {"canonicalOutcome": "DRAW", "odds": 3.05}, {"canonicalOutcome": "AWAY", "odds": 2.87}]},
        {"canonicalMarket": "MATCH_RESULT", "period": "SECOND_HALF", "selections": [{"canonicalOutcome": "HOME", "odds": 9.0}]},
        {"canonicalMarket": "OVER_UNDER", "period": "FULL_TIME", "selections": [
            {"canonicalOutcome": "OVER", "line": 2.5, "odds": 2.1}, {"canonicalOutcome": "UNDER", "line": 2.5, "odds": 1.51}]},
        {"canonicalMarket": "BOTH_TEAMS_TO_SCORE", "period": "FULL_TIME", "selections": [
            {"canonicalOutcome": "YES", "odds": 1.8}, {"canonicalOutcome": "NO", "odds": 1.9}]},
        {"canonicalMarket": "DOUBLE_CHANCE", "period": "FULL_TIME", "selections": [{"canonicalOutcome": "HOME_DRAW", "odds": 1.31}]},
        {"canonicalMarket": "ASIAN_HANDICAP", "period": "FULL_TIME", "selections": [{"canonicalOutcome": "HOME", "line": 0.5, "odds": 1.9}]},
        {"canonicalMarket": "OTHER", "period": "FULL_TIME", "selections": [{"canonicalOutcome": "OTHER", "odds": 5}]},
    ]}
    m = parse_markets(ev)
    assert m[SelKey("h2h", "home")] == 2.25 and m[SelKey("totals", "under", 2.5)] == 1.51
    assert m[SelKey("btts", "yes")] == 1.8 and m[SelKey("dc", "1X")] == 1.31 and m[SelKey("spreads", "home", 0.5)] == 1.9
    assert len(m) == 9
    names = ["Algérie Ligue 1", "Ligue 1 McDonald’s®", "Ligue 2 BKT®", "Angl. Premier League", "EAU Premier League",
             "Galles Premier League", "Liga Betclic", "Espagne LaLiga", "Espagne LaLiga 2", "Italie Serie A", "Brésil Serie A",
             "Ligue des Champions", "Roumanie Liga 1"]
    assert map_league(names, "soccer_france_ligue_one", "betclic") == "Ligue 1 McDonald’s®"
    assert map_league(names, "soccer_france_ligue_two", "betclic") == "Ligue 2 BKT®"
    assert map_league(names, "soccer_epl", "betclic") == "Angl. Premier League"
    assert map_league(names, "soccer_spain_la_liga", "betclic") == "Espagne LaLiga"
    assert map_league(names, "soccer_italy_serie_a", "betclic") == "Italie Serie A"
    assert map_league(["England - Premier League", "England - Premier League 2", "France - Ligue 1"], "soccer_epl", "ps3838") == "England - Premier League"


def test_same_match_from_two_sources_is_merged(tmp_path):
    from valuebet import db, pipeline
    con = db.connect(str(tmp_path / "m.db"))
    pipeline.store_odds(con, [{"id": "oa1", "league": "soccer_france_ligue_one", "home": "Paris Saint Germain", "away": "Olympique Marseille",
                               "commence_time": "2026-12-06T20:00:00", "source": "the-odds-api"}], [])
    pipeline.store_odds(con, [{"id": "ps:9", "league": "soccer_france_ligue_one", "home": "Paris SG", "away": "Marseille",
                               "commence_time": "2026-12-06T20:00:00", "source": "pulsescore"}],
                        [{"event_id": "ps:9", "bookmaker": "betclic_fr", "market": "btts", "selection": "yes", "line": None,
                          "price": 1.7, "fetched_at": "2026-12-05T10:00:00", "source": "pulsescore"}])
    assert db.rows(con, "SELECT COUNT(*) n FROM events")[0]["n"] == 1
    assert db.rows(con, "SELECT event_id FROM odds_snapshots")[0]["event_id"] == "oa1"


def test_watcher_prioritises_kickoff_window(tmp_path, monkeypatch):
    """Budget gratuit : la compétition dont le match commence dans 1 h est vérifiée, la lointaine attend."""
    from valuebet import db, pipeline, watcher
    from valuebet.config import settings
    now = datetime(2026, 12, 5, 17, 0)
    monkeypatch.setattr(pipeline, "utcnow", lambda: now)
    monkeypatch.setattr(watcher, "_now", lambda: now)
    monkeypatch.setattr(db, "now_iso", lambda: now.isoformat())
    monkeypatch.setattr(settings, "pulsescore_key", "")
    monkeypatch.setattr(watcher, "_leagues", lambda con: ["soccer_epl", "soccer_italy_serie_a"])
    calls = []

    class FakeAPI:
        remaining, used_last = 460, 1
        def events(self, league, hours_ahead=72):
            t = "2026-12-05T18:00:00Z" if league == "soccer_epl" else "2026-12-06T19:45:00Z"
            return [{"id": league, "commence_time": t}]
        def odds(self, league):
            calls.append(league)
            return []
    con = db.connect(str(tmp_path / "w.db"))
    db.kv_set(con, "quota_remaining", 460)
    db.kv_set(con, "bucket:odds", {"tokens": 3.0, "ts": now.isoformat()})
    watcher.watch_once(con, FakeAPI())
    assert calls == ["soccer_epl"]                      # Serie A (match demain) garde ses crédits
    assert watcher.near_interval(15) == 10 and watcher.near_interval(650) == 2
    calls.clear()
    watcher.watch_once(con, FakeAPI())                  # juste après : rien n'est dû
    assert calls == []
