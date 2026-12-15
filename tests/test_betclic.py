"""Betclic lu directement (pages publiques, sans quota) et Coupe du Roi suivie même sans calendrier The Odds API."""
import gzip
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from valuebet import cloud, db
from valuebet.boards import EventIndex
from valuebet.oddsmaker.markets import MatchProbs
from valuebet.sources import betclic_full as bc
from valuebet.sources import direct

DATA = Path(__file__).parent / "data"
EVENT = gzip.decompress((DATA / "betclic_event.html.gz").read_bytes()).decode()          # Saragosse – Barcelone
COMP = gzip.decompress((DATA / "betclic_competition.html.gz").read_bytes()).decode()     # Coupe du Roi, 15 déc. 2026
NOW = datetime(2026, 12, 15, 13, 0)            # 14 h à Paris
CDR = "soccer_spain_copa_del_rey"


def _con(tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    return con


def test_competition_page_gives_dates_times_and_1x2():
    evs = bc.parse_competition(COMP, NOW)
    assert len(evs) == 10
    z = next(e for e in evs if e["away"] == "Barcelone")
    assert z["home"] == "Saragosse" and z["startTime"] == "2026-12-15T20:00:00+00:00"        # 21 h à Paris
    assert z["odds"] == (17.0, 10.0, 1.08) and z["url"].endswith("saragosse-barcelone-m1305217277644802")
    assert sum(e["startTime"].startswith("2026-12-16") for e in evs) == 5                   # « Demain »
    c = next(e for e in evs if e["home"] == "Castellon")
    assert c["names"] == ("CD Castellon", "Albacete Balompie")                              # nom long recollé


def test_match_page_markets():
    rows = bc.parse_event(EVENT, "Saragosse", "Barcelone")
    kinds = {r[0] for r in rows}
    assert {"MATCH_RESULT", "DOUBLE_CHANCE", "OVER_UNDER", "HOME_OVER_UNDER", "AWAY_OVER_UNDER", "BOTH_TEAMS_TO_SCORE",
            "CORRECT_SCORE", "WINNING_MARGIN", "ASIAN_HANDICAP", "ANYTIME_GOALSCORER"} <= kinds
    d = {r[:4]: r[5] for r in rows}
    assert d[("MATCH_RESULT", "FULL_TIME", "", "AWAY")] == 1.08
    assert d[("MATCH_RESULT", "FIRST_HALF", "", "AWAY")] == 1.30 and d[("MATCH_RESULT", "SECOND_HALF", "", "DRAW")] == 4.45
    assert d[("OVER_UNDER", "FULL_TIME", "3.5", "UNDER")] == 2.68
    assert d[("AWAY_OVER_UNDER", "FULL_TIME", "2.5", "OVER")] == 1.27
    assert d[("ASIAN_HANDICAP", "FULL_TIME", "1.5", "HOME")] == 3.43               # « ne perd pas ou perd de 1 but »
    assert d[("CORRECT_SCORE", "FULL_TIME", "", "s:0-2")] == 9.5
    assert d[("ANYTIME_GOALSCORER", "FULL_TIME", "", "p:raphinha")] == 1.46
    # paris impossibles à vérifier au score à 90 min : jamais lus
    assert not any(r[0] in ("FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE") for r in rows)
    assert not any("qualif" in r[4].lower() or "avance" in r[4].lower() for r in rows)
    assert len(rows) >= 50


def test_match_page_is_priced_by_the_model():
    g = np.outer([0.6, 0.3, 0.1], [0.2, 0.3, 0.3, 0.2])
    g = np.pad(g, ((0, 7), (0, 6)))
    g = g / g.sum()
    mp = MatchProbs(g, g, (0.5, 1.5), (0.5, 1.5))
    rows = bc.parse_event(EVENT, "Saragosse", "Barcelone")
    priced = [r for r in rows if mp.prob(r[0], r[1], r[2], r[3], "Saragosse", "Barcelone") is not None]
    assert len(priced) >= 0.9 * len(rows) - sum(r[0] == "ANYTIME_GOALSCORER" for r in rows)


def test_impossible_margin_is_dropped():
    bad = EVENT.replace(">1,08\n<", ">3,08\n<")            # 1N2 dont la somme des 1/cote tombe sous 1 : lecture faussée
    rows = bc.parse_event(bad, "Saragosse", "Barcelone")
    assert not any(r[0] == "MATCH_RESULT" and r[1] == "FULL_TIME" for r in rows)
    assert any(r[0] == "OVER_UNDER" for r in rows)


def test_copa_del_rey_tonight_without_odds_api_schedule(monkeypatch, tmp_path):
    """15 déc. 2026 : The Odds API ne listait aucun match de Coupe du Roi. Le calendrier vient des pages Betclic et Unibet,
    les matchs sont créés (coupe), puis la page de chaque match est lue en entier."""
    monkeypatch.setenv("DIRECT_BETCLIC", "1")
    monkeypatch.setenv("DIRECT_UNIBET", "0")
    con, idx = _con(tmp_path), EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    db.kv_set(con, "c_schedule", {"at": NOW.isoformat(), "kickoffs": {}})
    assert CDR not in cloud.schedule(con, "")
    seen = []

    def get(url, session=None):
        seen.append(url)
        if "-m" in url.rsplit("/", 1)[-1]:
            return EVENT
        return COMP if "-c47" in url else "<html></html>"
    monkeypatch.setattr(direct, "get_betclic", get)
    got, rep = cloud.fetch_direct(con, cloud.schedule(con, ""))
    assert any("espagne-coupe-du-roi-c47" in u for u in seen)
    assert len(got[("betclic", CDR)]) == 10 and "betclic" in rep
    quotes, _ = cloud.direct_moves(con, idx, got)
    cloud.save_events(con, idx)
    assert sum(e["league"] == CDR for e in idx.events.values()) == 10
    m = cloud.schedule(con, "")
    assert round(m[CDR]) == 300                         # premiers matchs à 19 h, dans 5 h
    rep = cloud.fetch_betclic_full(con, idx, NOW)
    assert rep["matchs lus"] == 8 and rep["cotes"] >= 50          # les 2 matchs à plus de 30 h attendent
    assert rep["par compétition"] == {"Coupe du Roi": 8}


def test_betclic_refusal_pauses_it(monkeypatch, tmp_path):
    monkeypatch.setenv("DIRECT_BETCLIC", "1")
    monkeypatch.setenv("DIRECT_UNIBET", "0")
    con = _con(tmp_path)
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    calls = []
    monkeypatch.setattr(direct, "get_betclic", lambda url, session=None: calls.append(url) or (_ for _ in ()).throw(direct.Refused("refus 403")))
    got, rep = cloud.fetch_direct(con, {CDR: 300})
    assert got == {} and "pause" in rep["betclic"] and len(calls) == 1
    got, rep = cloud.fetch_direct(con, {CDR: 300})
    assert "en pause" in rep["betclic"] and len(calls) == 1


def test_loop_stops_when_main_has_a_new_version(monkeypatch):
    from valuebet import loop

    class R:
        stdout = "b" * 40 + "\trefs/heads/main\n"
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_REPOSITORY", "x/y")
    monkeypatch.setattr(loop.subprocess, "run", lambda *a, **k: R())
    assert loop.new_version() == "b" * 40
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    assert loop.new_version() is None
