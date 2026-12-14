"""Veille des cotes boostées : lecture de la page Winamax, retraits, notification immédiate, refus respectés."""
import json
from datetime import timedelta

import pytest

from valuebet import boosts, cloud, db, loop, veille
from valuebet.cloud import utcnow
from valuebet.config import settings
from valuebet.sources import boost_pages
from valuebet.sources.direct import Refused

MSG = '15798:42["m",{"matches":{"10":{"matchId":10,"mainBetId":77,"matchStart":1796760000}},"bets":{"77":{"outcomes":[555]}}}]'


def b(text="Barcelona gagne", odds=3.0, book="winamax", start=None):
    return {"book": book, "title": "Barcelona - Manchester City", "text": text, "odds": odds, "old": None, "max": None, "start": start}


def test_start_time_and_cards():
    s = veille.Starts()
    s.feed(MSG)
    s.feed("3probe"), s.feed(None), s.feed('42["m",{cassé')
    assert s.get("555") == "2026-12-08T20:00:00" and s.get("999") is None
    cards = [None, {"id": "555", "title": "Cote Boostée : Ligue des Champions", "text": "Michael Olise et Raphinha marquent", "odds": "8,00", "old": "6,46"},
             {"id": "1", "title": "X", "text": "sans cote", "odds": "", "old": ""}]
    assert veille.cards_to_boosts(cards, {"555": s.get("555")}) == [
        {"book": "winamax", "title": "Ligue des Champions", "text": "Michael Olise et Raphinha marquent", "odds": 8.0, "old": 6.46, "max": None, "start": "2026-12-08T20:00:00"}]


class Win:
    def __init__(self, reads): self.reads, self.closed = list(reads), 0
    def read(self):
        x = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        if isinstance(x, Exception): raise x
        return x
    def wait(self, s): veille.time.sleep(0.01)
    def close(self): self.closed += 1


def test_only_changes_are_judged_again(monkeypatch):
    monkeypatch.setattr(veille, "STEP_S", 0)
    v = veille.Veille(Win([[b()], [b()], [b(odds=2.5)]]), lambda: None)
    v.look()
    assert v.changed()
    v.mark(v.fresh())
    v.look()
    assert not v.changed()
    v.look()
    assert v.changed() and v.fresh()["winamax"][0]["odds"] == 2.5


def test_refusal_is_respected(monkeypatch):
    monkeypatch.setattr(veille, "STEP_S", 0)
    w = Win([Refused("refus 403"), [b()]])
    v = veille.Veille(w, lambda: None)
    v.look(), v.look()
    assert v.fresh() == {} and w.closed == 1 and "pause" in v.status()["winamax"] and v.next["winamax"] > veille.time.time() + 5 * 3600


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Un site déjà publié, avec un match demain et des chances connues ; les notifications envoyées sont notées."""
    from tests.test_boosts import Imp
    start = (utcnow() + timedelta(hours=5)).replace(microsecond=0)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "state.db"))
    con = db.connect()
    con.executescript(cloud.SCHEMA), boosts.prepare(con), con.commit(), con.close()
    (tmp_path / "data.json").write_text('{"boosts": [], "play": []}')
    cloud.LIVE.clear()
    cloud.LIVE.update(events={"e1": {"home": "Barcelona", "away": "Manchester City", "league": "soccer_uefa_champs_league", "start": start}},
                      quotes=[], mps={}, imps={"e1": Imp()})
    sent = []
    monkeypatch.setattr(cloud, "notify", lambda t, body, **k: sent.append(body) or True)
    yield tmp_path, sent
    cloud.LIVE.clear()


def test_good_boost_is_notified_at_once_then_leaves_when_cut(site):
    out, sent = site
    page = lambda: json.loads((out / "data.json").read_text())["boosts"]
    assert cloud.quick_boosts(out, {"winamax": [b(odds=1.5)]}) is False and sent == []                       # mauvais boost : rien
    assert cloud.quick_boosts(out, {"winamax": [b(odds=2.4)]}) is True and len(sent) == 1                    # relevé : notifié
    assert page()[0]["play"] and "2,40" in sent[0]
    assert cloud.quick_boosts(out, {"winamax": [b(odds=2.4)]}) is False and len(sent) == 1                   # une seule fois
    assert cloud.quick_boosts(out, {"winamax": [b(odds=1.6)]}) is True and not page()[0]["play"]             # baissé : sort de « À jouer »
    cloud.quick_boosts(out, {"winamax": [b("Manchester City gagne", 1.5)]})
    assert [x["text"] for x in page()] == ["Manchester City gagne"]                                          # retiré : disparaît aussitôt
    cloud.quick_boosts(out, {"unibet-fr": [b(book="unibet-fr", odds=1.5)]})
    assert len(page()) == 2                                                                                  # une liste Unibet ne retire rien chez Winamax


def test_watch_publishes_only_when_needed(site, monkeypatch):
    out, sent = site
    pub = []
    monkeypatch.setattr(veille, "STEP_S", 0)
    monkeypatch.setattr(loop, "publish", lambda o: pub.append(1))
    v = veille.Veille(Win([[b(odds=1.5)], [b(odds=1.55)], [b(odds=2.4)]]), lambda: None)
    loop.watch(v, out, veille.time.time() + 1.5, [])
    assert len(sent) == 1 and len(pub) == 1
    sent.clear(), pub.clear()
    loop.watch(veille.Veille(Win([[b("Barcelona gagne et les deux équipes marquent", 9.0)]]), lambda: None), out, veille.time.time() + 0.5, [veille.time.time()] * 5)
    assert pub == []                                                                                         # plafond horaire atteint


def test_coteur_only_adds_max_stake_when_live(site, monkeypatch):
    out, _ = site
    cloud.quick_boosts(out, {"winamax": [b(odds=2.4)]})
    con = db.connect()
    monkeypatch.setattr(boost_pages, "unibet", lambda: pytest.fail("déjà suivi en direct"))
    monkeypatch.setattr(boost_pages, "coteur", lambda: [{**b(odds=9.9), "max": 20}])
    found, _ = cloud.fetch_boosts(con, {"winamax": [b(odds=2.4)], "unibet-fr": []})
    assert [x["odds"] for x in found] == [2.4] and db.rows(con, "SELECT max_stake, odds FROM c_boosts")[0] == {"max_stake": 20, "odds": 2.4}


def nba(odds, old, book="winamax"):
    start = (utcnow() + timedelta(hours=6)).replace(microsecond=0).isoformat()
    return {"book": book, "title": "NBA", "text": "Boston gagne par au moins 5 points d'écart", "odds": odds, "old": old, "max": 20, "start": start}


def test_unverifiable_boosts_are_not_proposed(site):
    out, sent = site                                   # autre sport : résultat invérifiable, ni affiché ni notifié
    cloud.quick_boosts(out, {"winamax": [nba(3.9, 2.21)]})
    assert json.loads((out / "data.json").read_text())["boosts"] == [] and sent == []


def test_any_sport_is_judged_from_the_old_price(site, monkeypatch):
    monkeypatch.setattr(boosts, "NEEDS_MATCH", False)     # jugement sur l'ancienne cote, toujours calculé (gardé pour plus tard)
    out, sent = site
    page = lambda: json.loads((out / "data.json").read_text())["boosts"][0]
    cloud.quick_boosts(out, {"winamax": [nba(2.65, 2.21)]})
    x = page()
    assert (x["verdict"], x["source"], x["why"]) == ("éviter", boosts.OLD, "autre sport que le football") and abs(x["prob"] - 0.76 / 2.21) < 1e-3 and sent == []
    cloud.quick_boosts(out, {"winamax": [nba(3.9, 2.21)]})                                # vrai gros boost : notifié, demi-mise
    assert page()["verdict"] == "jouer" and page()["play"] and 0 < page()["stake_pct"] <= 0.0125 and len(sent) == 1
    cloud.quick_boosts(out, {"winamax": [nba(2.65, None)]})                               # ancienne cote déjà connue : conservée
    assert page()["old"] == 2.21
    cloud.quick_boosts(out, {"winamax": [{**nba(3.0, None), "text": "Pari sans ancienne cote"}]})
    assert page()["verdict"] == "non analysé"


def test_one_warning_when_a_good_boost_is_cut_or_removed(site, monkeypatch):
    monkeypatch.setattr(boosts, "NEEDS_MATCH", False)     # avertissements testés avec un boost d'un autre sport
    out, sent = site
    monkeypatch.setattr(cloud, "GONE_S", 0)
    cloud.quick_boosts(out, {"winamax": [nba(3.9, 2.21)]})
    cloud.quick_boosts(out, {"winamax": [nba(3.85, 2.21)]})                               # petite baisse, toujours bonne : silence
    assert len(sent) == 1
    cloud.quick_boosts(out, {"winamax": [nba(2.6, 2.21)]})
    assert len(sent) == 2 and "3,90 à 2,60" in sent[1]
    cloud.quick_boosts(out, {"winamax": [nba(2.4, 2.21)]})
    assert len(sent) == 2                                                                  # une seule fois
    cloud.quick_boosts(out, {"unibet-fr": [nba(3.9, 2.21, "unibet-fr")]})
    cloud.quick_boosts(out, {"unibet-fr": [{**nba(2.5, 2.4, "unibet-fr"), "text": "Autre"}]})
    assert len(sent) == 4 and "retiré" in sent[3]


def test_player_stats_shift_scorer_chances():
    pq = {("e", "ANYTIME_GOALSCORER", "p:x"): 0.40, ("e", "ANYTIME_GOALSCORER@1", "p:x"): 0.21, ("e", "PLAYER_TO_SCORE_2_PLUS", "p:x"): 0.20}
    up, same = boosts.with_player_stats(pq, {("e", "p:x"): (0.6, 0.4)}), boosts.with_player_stats(pq, {("e", "p:autre"): (0.6, 0.4)})
    assert same == pq and 0.40 < up[("e", "ANYTIME_GOALSCORER", "p:x")] < 0.5 and up[("e", "ANYTIME_GOALSCORER@1", "p:x")] > 0.21 and up[("e", "PLAYER_TO_SCORE_2_PLUS", "p:x")] < 0.20


def test_boost_families():
    k = lambda *t: boosts.kind([{"event": "e", "conds": [{"t": x} for x in t]}])
    assert (k("res"), k("res", "btts"), k("kpl"), k("res", "pl"), boosts.kind([])) == ("Résultat", "Combiné", "Buteurs", "Buteurs", "Autre sport ou championnat")
