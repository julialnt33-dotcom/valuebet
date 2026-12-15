"""Couverture élargie : compétitions lues seulement sur Unibet, tous les types de paris de chaque match, sans quota."""
import gzip
from datetime import datetime, timedelta
from pathlib import Path

from valuebet import cloud, db
from valuebet.boards import EventIndex
from valuebet.sources import direct

PAGE = gzip.decompress((Path(__file__).parent / "data" / "unibet_event.html.gz").read_bytes()).decode()
NOW = datetime(2026, 12, 18, 12, 0)
LG = "soccer_netherlands_eredivisie"        # compétition sans PulseScore ni crédit The Odds API


def _con(tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    return con


def test_competitions_and_paths(monkeypatch, tmp_path):
    con = _con(tmp_path)
    assert LG in cloud.UNIBET_ONLY and LG in cloud.ALL_LEAGUES and LG not in cloud.LEAGUE_NAMES
    hub = '<a href="/paris-football/pays-bas/eredivisie">E</a><a href="/paris-football/ecosse/premiership">S</a>'
    monkeypatch.setattr(direct, "get_unibet", lambda url, session=None: hub)
    monkeypatch.setattr(direct, "pause", lambda: None)
    paths = cloud.unibet_paths(con, NOW)
    assert paths[LG] == "pays-bas/eredivisie" and paths["soccer_spl"] == "ecosse/premiership"
    assert paths["soccer_germany_bundesliga"] == "allemagne/bundesliga-1"      # vérifié, toujours présent
    calls = []
    monkeypatch.setattr(direct, "get_unibet", lambda url, session=None: calls.append(url) or hub)
    cloud.unibet_paths(con, NOW + timedelta(hours=1))
    assert calls == []          # relu toutes les 12 h seulement


def test_schedule_from_unibet_when_no_odds_api(tmp_path, monkeypatch):
    con = _con(tmp_path)
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    db.kv_set(con, "c_schedule", {"at": NOW.isoformat(), "kickoffs": {}})
    db.kv_set(con, f"ub_kick:{LG}", [(NOW + timedelta(hours=5)).isoformat() + "+00:00"])      # heure UTC, comme lue sur Unibet
    assert round(cloud.schedule(con, "")[LG]) == 300


def _event(con, idx, start, sharp_at=None):
    ev = {"home": "FC Barcelone", "away": "Real Sociedad", "startTime": start.isoformat(),
          "url": "https://www.unibet.fr/paris-football/pays-bas/eredivisie/1/x"}
    eid = idx.resolve(ev, LG)
    cloud.save_events(con, idx)
    db.kv_set(con, f"ub_ev:{LG}", [ev])
    if sharp_at:
        con.execute("INSERT INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)",
                    (eid, cloud.SHARP_BOOK, "MATCH_RESULT", "FULL_TIME", "", "HOME", "x", 1.1, sharp_at.isoformat()))
    return eid


def test_full_pages_are_read_and_stored(monkeypatch, tmp_path):
    con, idx = _con(tmp_path), EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    eid = _event(con, idx, NOW + timedelta(hours=3))
    monkeypatch.setattr(direct, "get_unibet", lambda url, session=None: PAGE)
    rep = cloud.fetch_unibet_full(con, idx, NOW)
    assert rep["matchs lus"] == 1 and rep["cotes"] >= 200
    n = con.execute("SELECT COUNT(*) FROM c_quotes WHERE event=? AND book='unibet-fr'", (eid,)).fetchone()[0]
    kinds = con.execute("SELECT COUNT(DISTINCT market) FROM c_quotes WHERE event=?", (eid,)).fetchone()[0]
    assert n >= 200 and kinds >= 20
    # relu seulement après l'intervalle prévu (90 min à 3 h du match)
    assert cloud.fetch_unibet_full(con, idx, NOW + timedelta(minutes=30))["matchs lus"] == 0
    assert cloud.fetch_unibet_full(con, idx, NOW + timedelta(minutes=95))["matchs lus"] == 1


def test_stale_pinnacle_blocks_full_reads(monkeypatch, tmp_path):
    """Un match coté par Pinnacle il y a plus d'1 h : une cote Unibet fraîche créerait de faux avantages, pas de lecture."""
    con, idx = _con(tmp_path), EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    _event(con, idx, NOW + timedelta(hours=3), sharp_at=NOW - timedelta(hours=2))
    monkeypatch.setattr(direct, "get_unibet", lambda url, session=None: (_ for _ in ()).throw(AssertionError("lu")))
    assert cloud.fetch_unibet_full(con, idx, NOW)["matchs lus"] == 0


def test_refusal_pauses_unibet(monkeypatch, tmp_path):
    con, idx = _con(tmp_path), EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    _event(con, idx, NOW + timedelta(hours=3))

    def refuse(url, session=None):
        raise direct.Refused("refus 403")
    monkeypatch.setattr(direct, "get_unibet", refuse)
    rep = cloud.fetch_unibet_full(con, idx, NOW)
    assert rep.get("refus") and db.kv_get(con, "direct_pause:unibet-fr")["until"] > NOW.isoformat()
    assert cloud.fetch_unibet_full(con, idx, NOW) == {}         # en pause : plus aucune requête


def test_direct_1n2_without_pinnacle_is_kept(monkeypatch, tmp_path):
    con, idx = _con(tmp_path), EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    got = {("unibet-fr", LG): [{"home": "Ajax", "away": "PSV", "startTime": (NOW + timedelta(hours=4)).isoformat(),
                                "odds": (2.1, 3.4, 3.2), "url": "u"}]}
    quotes, moved = cloud.direct_moves(con, idx, got)
    assert len(quotes) == 3 and len(idx.events) == 1         # match créé : la compétition n'a pas d'autre source
    cloud.save_events(con, idx)
    assert cloud.store_direct(con, quotes, moved, set()) == 1


def test_cup_rules():
    from valuebet import learning
    from valuebet.config import CUPS
    assert "soccer_italy_coppa_italia" in CUPS and "soccer_italy_coppa_italia" in cloud.KNOCKOUT_NO_REG
    assert not learning.verifiable("MATCH_RESULT", "FIRST_HALF", "soccer_england_efl_cup")
    assert not learning.verifiable("OVER_UNDER", "FIRST_HALF", "soccer_uefa_europa_league")    # aucune mi-temps : jamais vérifiable
    assert learning.verifiable("OVER_UNDER", "FULL_TIME", "soccer_england_efl_cup")


def test_model_far_from_market_is_not_trusted_without_pinnacle():
    """Sans Pinnacle, un match dont le 1N2 du modèle s'écarte de plus de 12 points de celui des bookmakers est écarté de
    Stats : presque toujours une erreur du modèle, et tous ses paris dérivés paraîtraient rentables."""
    from valuebet import stats_picks
    from valuebet.boards import Quote
    now = datetime(2026, 1, 1, 10)

    class MP:
        def __init__(self, ph):
            self.ph = ph

        def prob(self, market, period, line, outcome, home="", away=""):
            if market == "MATCH_RESULT":
                return {"HOME": self.ph, "DRAW": 0.25, "AWAY": 0.75 - self.ph}[outcome]
            return 0.60
    ev = {e: {"home": "A", "away": "B", "league": "l", "start": now + timedelta(hours=5)} for e in ("ok", "faux")}
    qs = []
    for e in ev:
        for o, odds in (("HOME", 2.05), ("DRAW", 3.6), ("AWAY", 3.6)):         # marché : domicile ≈ 47 %
            qs.append(Quote(e, "unibet-fr", "MATCH_RESULT", "FULL_TIME", "", o, o, odds, now.isoformat()))
        qs.append(Quote(e, "unibet-fr", "BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "YES", "2+", 2.0, now.isoformat()))
    mps = {"ok": MP(0.50), "faux": MP(0.70)}                                   # « faux » : 70 % contre 47 %
    got = {c["event"] for c in stats_picks.candidates(qs, ev, mps, None, now)}
    assert "ok" in got and "faux" not in got


def test_far_match_is_flagged_for_the_site():
    from valuebet import stats_picks
    from valuebet.boards import Quote
    now = datetime(2026, 1, 1, 10)

    class MP:
        def prob(self, market, period, line, outcome, home="", away=""):
            return {"HOME": 0.75, "DRAW": 0.15, "AWAY": 0.10}.get(outcome, 0.5)
    ev = {"x": {"home": "A", "away": "B", "league": "l", "start": now + timedelta(hours=5)}}
    qs = [Quote("x", "unibet-fr", "MATCH_RESULT", "FULL_TIME", "", o, o, odds, now.isoformat())
          for o, odds in (("HOME", 2.6), ("DRAW", 3.3), ("AWAY", 2.7))]
    stats_picks.picks(qs, ev, {"x": MP()}, None, now)
    assert stats_picks.LAST_INCOHERENT == {"x"}
