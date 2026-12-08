"""Relevés directs du 1N2 (Unibet, Winamax) : lecture, rattachement, mouvements, garde-fous."""
import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from valuebet import cloud, db
from valuebet.boards import EventIndex, Quote
from valuebet.sources import direct

LG = "soccer_uefa_champs_league"


def _event(mid, home, away, odds, labels=None, start="2026-12-08T21:00:00"):
    labels = labels or (home, "N", away)
    cells = "".join(f'<td><button><span class="psel-outcome__label">{l}</span><!----><span class="psel-outcome__data">{o}</span></button></td>'
                    for l, o in zip(labels, odds))
    ld = {"@type": "SportsEvent", "startDate": start, "url": f"https://www.unibet.fr/paris-football/x/y/{mid}/a-vs-b",
          "homeTeam": {"name": home}, "awayTeam": {"name": away}}
    return ld, f'<a class="psel-event__link" title="t" href="/paris-football/x/y/{mid}/a-vs-b"></a><table><tr>{cells}</tr></table>'


def _page(*evs):
    return ('<script id="sport-main-jsonLd" type="application/ld+json">' + json.dumps([e[0] for e in evs]) + "</script>"
            + "".join(e[1] for e in evs))


def test_unibet_page_keeps_only_real_1x2():
    got = direct.parse_unibet(_page(
        _event(1, "FC Barcelone", "Man. City", ("2,00", "4,40", "3,20")),
        _event(2, "Bayern Munich", "Slavia Prague", ("1,13", "7,50", "11")),
        _event(3, "AS Rome", "Sporting", ("2,90",), labels=("Oui",)),                       # cote boostée
        _event(4, "Naples", "Bruges", ("2,00", "1,50", "3,00"), labels=("Naples", "Pas de but", "Bruges")),
        _event(5, "Lens", "Nice", ("9,00", "9,00", "9,00"))))                               # cotes incohérentes
    assert [(e["home"], e["odds"]) for e in got] == [("FC Barcelone", (2.0, 4.4, 3.2)), ("Bayern Munich", (1.13, 7.5, 11.0))]
    assert got[0]["startTime"] == "2026-12-08T20:00:00+00:00"          # 21 h à Paris
    assert direct.parse_unibet("<html>maintenance</html>") == []


def test_winamax_rows_are_grouped_and_checked():
    def row(out, odds, **k):
        return {"sport": "football", "competition": "Ligue des Champions", "eventId": "9", "homeTeam": "Arsenal",
                "awayTeam": "Real Madrid", "startTime": "2026-12-09T20:00:00Z", "isLive": False, "marketType": "1x2",
                "outcome": out, "oddsDecimal": odds, **k}
    full = [row("home", 2.1), row("draw", 3.6), row("away", 3.3)]
    got = direct.parse_winamax(full + [row("home", 1.5, eventId="10"), row("over", 1.9, marketType="over_under")]
                               + [dict(r, eventId="11", isLive=True) for r in full]
                               + [dict(r, eventId="12", competition="Ligue des Champions Féminine") for r in full])
    assert list(got) == [LG] and len(got[LG]) == 1 and got[LG][0]["odds"] == (2.1, 3.6, 3.3)


class _Resp:
    def __init__(self, code, text="", js=None):
        self.status_code, self.text, self._js = code, text, js

    def json(self):
        return self._js

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def test_refusal_pauses_the_source(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "a.db"))
    con.executescript(cloud.SCHEMA)
    calls = []
    monkeypatch.setattr(direct.requests, "get", lambda *a, **k: calls.append(a) or _Resp(403))
    monkeypatch.setattr(direct, "pause", lambda: None)
    mins = {LG: 100, "soccer_epl": 200}
    got, rep = cloud.fetch_direct(con, mins)
    assert got == {} and "pause" in rep["unibet-fr"] and len(calls) == 1      # pas de deuxième essai après un refus
    _, rep = cloud.fetch_direct(con, mins)
    assert len(calls) == 1 and "refus 403" in rep["unibet-fr"]


def test_token_never_in_url_or_report(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "b.db"))
    con.executescript(cloud.SCHEMA)
    seen = {}

    def post(url, **k):
        seen.update(url=url, **k)
        raise requests.ConnectionError("SECRET123")
    monkeypatch.setenv("DIRECT_UNIBET", "0")
    monkeypatch.setattr(direct.requests, "post", post)
    _, rep = cloud.fetch_direct(con, {LG: 100}, " SECRET123\n")
    assert "SECRET123" not in seen["url"] + str(seen["params"]) + str(rep)
    assert seen["headers"]["Authorization"] == "Bearer SECRET123"


@pytest.fixture
def live(tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    idx, start = EventIndex(), cloud.utcnow() + timedelta(hours=5)
    ev = {"home": "Barcelona", "away": "Manchester City", "startTime": start.replace(tzinfo=timezone.utc).isoformat()}
    eid = idx.resolve(ev, LG)

    def put(book, odds, age_min):
        at = (cloud.utcnow() - timedelta(minutes=age_min)).isoformat()
        cloud._store(con, idx, LG, None, [Quote(eid, book, "MATCH_RESULT", "FULL_TIME", "", k, k, o, at)
                                          for k, o in zip(("HOME", "DRAW", "AWAY"), odds)], replace=False)
        db.kv_set(con, f"c_last:ps:{LG}", at)
    def read(*odds):
        return {("unibet-fr", LG): [{"home": "FC Barcelone", "away": "Man. City", "startTime": ev["startTime"], "odds": odds}]}
    stored = lambda: tuple(r["odds"] for r in db.rows(con, "SELECT odds FROM c_quotes WHERE book='unibet-fr' ORDER BY"
                                                           " CASE outcome WHEN 'HOME' THEN 0 WHEN 'DRAW' THEN 1 ELSE 2 END"))
    return con, idx, eid, put, read, stored


def test_stable_odds_are_stored_next_to_recent_pinnacle(live):
    con, idx, eid, put, read, stored = live
    put("ps3838", (2.05, 4.3, 3.3), 30); put("unibet-fr", (2.0, 4.4, 3.2), 30)
    q, moved = cloud.direct_moves(con, idx, read(2.02, 4.4, 3.2))
    assert len(q) == 3 and not moved
    assert cloud.store_direct(con, q, moved, set()) == 1 and stored() == (2.02, 4.4, 3.2)


def test_old_pinnacle_never_compared_with_fresh_odds(live):
    con, idx, eid, put, read, stored = live
    put("ps3838", (2.05, 4.3, 3.3), 300); put("unibet-fr", (2.0, 4.4, 3.2), 300)
    q, moved = cloud.direct_moves(con, idx, read(2.02, 4.4, 3.2))
    assert cloud.store_direct(con, q, moved, set()) == 0 and stored() == (2.0, 4.4, 3.2)


def test_move_asks_for_resync_until_all_books_are_read_again(live):
    con, idx, eid, put, read, stored = live
    put("ps3838", (2.05, 4.3, 3.3), 30); put("unibet-fr", (2.0, 4.4, 3.2), 30)
    q, moved = cloud.direct_moves(con, idx, read(2.3, 4.2, 2.8))
    assert cloud.leagues_to_resync(idx, moved) == {LG}
    assert cloud.store_direct(con, q, moved, set()) == 0               # Pinnacle pas relu : cote non comparée
    q, moved = cloud.direct_moves(con, idx, read(2.3, 4.2, 2.8))
    assert moved                                                       # toujours signalé tant que rien n'est relu
    assert cloud.store_direct(con, q, moved, {LG}) == 1 and stored() == (2.3, 4.2, 2.8)
    db.kv_set(con, f"c_last:oa:{LG}", (cloud.utcnow() + timedelta(seconds=1)).isoformat())
    _, moved = cloud.direct_moves(con, idx, read(2.3, 4.2, 2.8))
    assert not moved                                                   # nouveau point de départ après le relevé commun


def test_unknown_match_is_ignored(live):
    con, idx, eid, put, read, stored = live
    n = len(idx.events)
    q, moved = cloud.direct_moves(con, idx, {("unibet-fr", LG): [
        {"home": "Inconnu", "away": "Personne", "startTime": "2030-01-01T20:00:00+00:00", "odds": (2.0, 3.4, 3.9)}]})
    assert q == [] and not moved and len(idx.events) == n


def test_small_step_on_a_longshot_is_not_a_move(live):
    con, idx, eid, put, read, stored = live
    put("ps3838", (1.12, 9.0, 21.0), 30); put("unibet-fr", (1.11, 7.6, 11.5), 30)
    assert not cloud.direct_moves(con, idx, read(1.11, 7.6, 13.0))[1]
