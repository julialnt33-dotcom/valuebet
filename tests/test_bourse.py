"""Juste prix en temps réel : lecture de la bourse Smarkets, réunion avec Pinnacle, cotes périmées, relectures et clôture."""
import json
from datetime import datetime, timedelta

import pytest

from valuebet import board_engine, bourse, cloture, cloud, combines, db, implied, joueurs, learning, prix, stats_track
from valuebet.boards import EventIndex, Quote
from valuebet.sources import smarkets as S
from valuebet.sources.direct import Refused

NOW = datetime(2026, 12, 21, 12, 0)
RES = ("HOME", "DRAW", "AWAY")


def iso(h=0.0):
    return (NOW + timedelta(hours=h)).isoformat()


class Answer:
    def __init__(self, data, code=200, left=None):
        self.data, self.status_code = data, code
        self.headers = {"x-ratelimit-limit": "20", "x-ratelimit-remaining": str(left), "x-ratelimit-reset": "30"} if left is not None else {}

    def json(self):
        return self.data

    def raise_for_status(self):
        assert self.status_code < 400


class Fake:
    """API Smarkets simulée : un match, quatre marchés ; `p` : chance de chaque issue, `w` : écart acheteur / vendeur."""
    KINDS = {"1": ("WINNER_3_WAY", None, RES), "2": ("OVER_UNDER", "2.5", ("OVER", "UNDER")), "3": ("CORRECT_SCORE", None, ("SCORE",)),
             "4": ("ASIAN_HANDICAP", "-0.5", ("HOME", "AWAY")), "5": ("HALF_TIME_WINNER_3_WAY", None, RES), "6": ("BTTS", None, ("YES", "NO"))}

    def __init__(self, p=None, w=0.01, code=200, start="2026-12-21T20:00:00Z", left=None):
        self.p = {"1": (0.50, 0.27, 0.23), "2": (0.55, 0.45), "3": (0.1,), "4": (0.50, 0.50), "5": (0.38, 0.40, 0.22), "6": (0.56, 0.44), **(p or {})}
        self.w, self.code, self.start, self.left, self.paths = w, code, start, left, []

    def get(self, url, params=None, headers=None, timeout=None):
        assert "ValueBet" in headers["User-Agent"]
        path = url[len(S.BASE):]
        self.paths.append(path)
        if self.code != 200:
            return Answer({}, self.code)
        if path == "/events/":
            ev = [{"id": 9, "name": "Chelsea vs Aston Villa", "start_datetime": self.start, "full_slug": "/sport/football/england-premier-league/x"},
                  {"id": 8, "name": "Chelsea Women vs Aston Villa Women", "start_datetime": self.start, "full_slug": "/sport/football/england-women/x"}]
            return Answer({"events": ev, "pagination": {"next_page": None}})
        if path.startswith("/events/9/markets"):
            return Answer({"markets": [{"id": i, "state": "open", "market_type": {"name": k, "param": a}} for i, (k, a, _) in self.KINDS.items()]})
        ids = path.split("/")[2].split(",")
        if "contracts" in path:
            return Answer({"contracts": [{"id": f"{i}{j}", "market_id": i, "name": c, "contract_type": {"name": c}} for i in ids for j, c in enumerate(self.KINDS[i][2])]})
        book = lambda p: {"bids": [{"price": round((p - self.w / 2) * 10000), "quantity": 1}], "offers": [{"price": round((p + self.w / 2) * 10000), "quantity": 1}]}
        return Answer({f"{i}{j}": book(p) for i in ids for j, p in enumerate(self.p[i])}, left=self.left)


EV = {"e": {"home": "Chelsea", "away": "Aston Villa", "league": "soccer_epl", "start": NOW + timedelta(hours=8)}}


def base(tmp_path, events=EV, name="b.db"):
    con = db.connect(str(tmp_path / name))
    for s in (cloud.SCHEMA, learning.SCHEMA, stats_track.SCHEMA, joueurs.SCHEMA):
        con.executescript(s)
    for k, e in events.items():
        con.execute("INSERT INTO c_events VALUES(?,?,?,?,?,NULL)", (k, e["league"], e["home"], e["away"], e["start"].isoformat()))
    bourse.prepare(con)
    return con


def trio(book, o, h=0.0, ev="e"):
    return [Quote(ev, book, "MATCH_RESULT", "FULL_TIME", "", k, f"Résultat : {k}", x, iso(h)) for k, x in zip(RES, o)]


def book(h=0.0, p=(0.50, 0.27, 0.23), w=0.004, hist=(), more=None):
    d = {("MATCH_RESULT", "FULL_TIME", "", k): (x, w) for k, x in zip(RES, p)}
    return bourse.Book(iso(h), {**d, ("OVER_UNDER", "FULL_TIME", "2.5", "OVER"): (0.55, w), ("OVER_UNDER", "FULL_TIME", "2.5", "UNDER"): (0.45, w), **(more or {})},
                       [(iso(t), v) for t, v in hist])


# ------------------------------------------------------------------ lecture
def test_each_smarkets_bet_gets_the_same_name_as_the_bookmakers_one():
    f = S.selection
    assert f("WINNER_3_WAY", None, "DRAW") == ("MATCH_RESULT", "FULL_TIME", "", "DRAW")
    assert f("HALF_TIME_WINNER_3_WAY", None, "HOME") == ("MATCH_RESULT", "FIRST_HALF", "", "HOME")
    assert f("FIRST_HALF_HOME_TEAM_OVER_UNDER", "0.5", "OVER") == ("HOME_OVER_UNDER", "FIRST_HALF", "0.5", "OVER")
    assert f("ASIAN_HANDICAP", "-2.0", "AWAY") == ("ASIAN_HANDICAP", "FULL_TIME", "2", "AWAY")        # ligne de l'équipe choisie
    assert f("ASIAN_HANDICAP", "0.0", "AWAY")[2] == "0" and f("ASIAN_HANDICAP", "-0.25", "HOME")[2] == "-0.25"
    assert f("HANDICAP_3_WAY", "-2.0", "AWAY") == ("EUROPEAN_HANDICAP", "FULL_TIME", "-2", "AWAY")    # ligne du domicile
    assert f("WIN_TO_NIL", "AWAY", "YES") == ("AWAY_WIN_TO_NIL", "FULL_TIME", "", "YES")
    assert f("BTTS_FIRST_HALF", None, "NO") == ("BOTH_TEAMS_TO_SCORE", "FIRST_HALF", "", "NO")
    assert f("CORNERS_OVER_UNDER", "9.5", "OVER") is None and f("CORRECT_SCORE", None, "SCORE") is None


def test_refresh_reads_prices_once_a_pass_and_keeps_a_short_history(tmp_path):
    con, web = base(tmp_path), Fake()
    rep = bourse.refresh(con, EV, NOW, S.Client(web, sleep=lambda s: None))
    assert rep["matchs"] == 1 and rep["appels"] == 4                          # calendrier, marchés, issues, carnets
    bk = bourse.load(con, NOW)["e"]
    assert bk.p[("MATCH_RESULT", "FULL_TIME", "", "HOME")][0] == pytest.approx(0.50) and bk.p[("ASIAN_HANDICAP", "FULL_TIME", "0.5", "AWAY")][0] == pytest.approx(0.5)
    assert not any(k[0] == "CORRECT_SCORE" for k in bk.p)
    # passages suivants : seulement les carnets, et une ligne d'historique quand le prix change
    for i, p in enumerate(((0.50, 0.27, 0.23), (0.53, 0.26, 0.21)), 1):
        web2 = Fake({"1": p})
        rep = bourse.refresh(con, EV, NOW + timedelta(minutes=15 * i), S.Client(web2, sleep=lambda s: None))
        assert rep["appels"] == 1 and "quotes" in web2.paths[0]
    bk = bourse.load(con, NOW + timedelta(minutes=30))["e"]
    assert len(bk.hist) == 2 and bk.drift(iso()) == pytest.approx(0.03) and bk.drift(iso(0.5)) == 0 and bk.drift(iso(-5)) is None
    assert bk.drift(iso(0.4)) == pytest.approx(0.03) and bk.drift(iso(-0.2)) == pytest.approx(0.03)      # bougé 6 minutes après la lecture : vu


def test_a_refusal_pauses_the_exchange_and_a_rate_limit_is_respected(tmp_path):
    con = base(tmp_path)
    rep = bourse.refresh(con, EV, NOW, S.Client(Fake(code=403), sleep=lambda s: None))
    assert "refus" in rep and "pause" in bourse.refresh(con, EV, NOW + timedelta(minutes=15), S.Client(Fake(), sleep=lambda s: None))["état"]
    naps, t = [], [1000.0]
    api = S.Client(Fake(left=1), sleep=lambda s: (naps.append(s), t.__setitem__(0, t[0] + s)), clock=lambda: t[0])
    api.get("/markets/1/quotes/")
    api.get("/markets/1/quotes/")                                                     # dernier appel permis : on attend la minute suivante
    assert naps == [31.0]
    with pytest.raises(S.Busy):
        [api.get("/markets/1/quotes/") for _ in range(3)]                              # attente totale plafonnée : le reste au prochain passage
    with pytest.raises(Refused):
        S.Client(Fake(code=429)).get("/events/")


def test_matches_are_paired_on_teams_and_time_only():
    mk = lambda h, a, t: {"id": h, "home": h, "away": a, "slug": "", "start": NOW + timedelta(hours=t)}
    assert S.pair([mk("Chelsea", "Aston Villa", 8)], EV)["e"]["id"] == "Chelsea"
    assert S.pair([mk("Chelsea", "Aston Villa", 10)], EV) == {} and S.pair([mk("Aston Villa", "Chelsea", 8)], EV) == {}


# ------------------------------------------------------------------ prix de référence
def test_blend_replaces_pinnacle_by_a_complete_margin_free_price():
    q = trio("betclic", (2.0, 3.4, 4.0)) + trio("ps3838", (1.95, 3.6, 4.3), -5)
    out = bourse.blend(q, {"e": book()})
    assert [x for x in out if x.book == "betclic"] == [x for x in q if x.book == "betclic"]
    ref = {x.sel[1:]: x for x in out if x.book == "ps3838"}
    nv = board_engine.no_vig(out)
    p = [nv[("e", "MATCH_RESULT", "FULL_TIME", "", k)]["ps3838"] for k in RES]
    assert sum(p) == pytest.approx(1) and 0.49 < p[0] < 0.505 and all(x.fetched_at == iso() and 0.003 <= x.err < 0.01 for x in ref.values())
    assert nv[("e", "OVER_UNDER", "FULL_TIME", "2.5", "OVER")]["ps3838"] == pytest.approx(0.55)       # pari que Pinnacle n'avait pas
    # Pinnacle du même moment : il compte autant ; vieux de 5 h : presque plus
    near = board_engine.no_vig(bourse.blend(trio("ps3838", (1.80, 3.7, 4.9)), {"e": book()}))[("e", "MATCH_RESULT", "FULL_TIME", "", "HOME")]["ps3838"]
    old = board_engine.no_vig(bourse.blend(trio("ps3838", (1.80, 3.7, 4.9), -7), {"e": book()}))[("e", "MATCH_RESULT", "FULL_TIME", "", "HOME")]["ps3838"]
    assert 0.505 < near < 0.535 and 0.5 <= old < near


def test_a_wrong_match_or_an_empty_book_is_not_used():
    q = trio("betclic", (5.0, 3.8, 1.6)) + trio("winamax", (5.1, 3.7, 1.6))
    assert bourse.blend(q, {"e": book()}) == q                                        # 50 % ici, 19 % chez les bookmakers : autre match
    assert bourse.blend(trio("betclic", (2.6, 3.2, 2.6)), {"e": book(w=0.06)}) == trio("betclic", (2.6, 3.2, 2.6))      # carnet trop large


def test_odds_read_before_the_market_moved_are_dropped_until_read_again():
    hist = [(-6, (0.50, 0.27, 0.23, 0.55)), (-1, (0.54, 0.25, 0.21, 0.55))]
    bk = {"e": book(p=(0.54, 0.25, 0.21), hist=hist)}
    buteur = Quote("e", "betclic", "ANYTIME_GOALSCORER", "FULL_TIME", "", "p:x", "Buteur", 3.0, iso(-5))
    q = bourse.blend(trio("betclic", (2.0, 3.5, 4.2), -5) + trio("winamax", (1.85, 3.6, 4.6), -0.5) + [buteur], bk)
    out = bourse.fresh(q, bk)
    assert {x.book for x in out if x.market == "MATCH_RESULT"} == {"winamax", "ps3838"} and buteur in out
    assert all(x.still for x in out if x.book == "winamax")
    # la même vieille cote n'est plus un faux « bon prix », mais elle le redevient si le marché n'a pas bougé
    calm = {"e": book(p=(0.54, 0.25, 0.21), hist=[(-6, (0.54, 0.25, 0.21, 0.55))])}
    assert any(x.book == "betclic" and x.still for x in bourse.fresh(bourse.blend(trio("betclic", (1.84, 3.6, 4.6), -5), calm), calm))


def test_moved_matches_are_read_again_first(tmp_path, monkeypatch):
    con = base(tmp_path)
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    con.executemany("INSERT INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [(q.event, q.book, q.market, q.period, q.line, q.outcome, q.label, q.odds, q.fetched_at) for q in trio("unibet-fr", (2.0, 3.4, 4.0), -5)])
    bourse.refresh(con, EV, NOW - timedelta(hours=6), S.Client(Fake(), sleep=lambda s: None))
    bourse.refresh(con, EV, NOW, S.Client(Fake({"1": (0.54, 0.25, 0.21)}), sleep=lambda s: None))
    idx = EventIndex()
    idx.events = dict(EV)
    m = cloud.Market(con, idx, NOW)
    assert m.live == {"e"} and m.moved == {"e": pytest.approx(0.04)} and m.every("e", 480, NOW) == cloud.URGENT_MIN
    assert cloud.Market().every("e", 480, NOW) == 360 and cloud.Market().every("e", 480, datetime(2026, 12, 21, 7, 0)) == 60      # 8 h à Paris : avant la liste
    # match suivi par la bourse : une cote fraîche est enregistrée même si Pinnacle est vieux
    con.executemany("INSERT INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [(q.event, q.book, q.market, q.period, q.line, q.outcome, q.label, q.odds, q.fetched_at) for q in trio("ps3838", (1.95, 3.6, 4.2), -9)])
    assert cloud.store_direct(con, trio("winamax", (1.9, 3.5, 4.1)), {}, set()) == 0
    assert cloud.store_direct(con, trio("winamax", (1.9, 3.5, 4.1)), {}, set(), m.live) == 1


def test_price_list_uses_the_live_price_and_its_precision():
    ev = {"e": dict(EV["e"])}
    q = trio("betclic", (2.02, 3.3, 3.9), -0.2) + trio("winamax", (1.9, 3.4, 4.0), -0.2)
    ref = bourse.blend(q, {"e": book()})
    out, info = prix.candidates(ref, ev, {}, None, None, NOW)
    assert [(c["outcome"], c["book"], c["ref"]) for c in out] == [("HOME", "betclic", "bourse")] and info["e"]["ref"] == "bourse"
    wide, _ = prix.candidates(bourse.blend(q, {"e": book(w=0.03)}), ev, {}, None, None, NOW, floor=0.9)
    assert wide[0]["ret"] < out[0]["ret"]                                             # carnet plus large : plus de prudence
    per = prix.candidates(ref, ev, {}, None, None, NOW, floor=0.9, per_book=True)[0]
    assert {c["book"] for c in per if c["outcome"] == "HOME"} == {"betclic", "winamax"}


def test_freebet_goes_to_the_bet_that_keeps_most_of_it():
    ev = {"e": dict(EV["e"]), "f": {**EV["e"], "home": "Leeds", "away": "Everton"}}
    q = trio("betclic", (1.9, 3.5, 4.2), -0.2) + trio("betclic", (3.0, 3.3, 2.3), -0.2, "f") + trio("winamax", (1.9, 3.4, 4.0), -0.2)
    ref = bourse.blend(q, {"e": book(), "f": book(p=(0.31, 0.28, 0.41))})
    L = prix.freebets(ref, ev, {}, None, None, NOW)
    b = [c for c in L if c["book"] == "betclic"]
    assert len(b) == 2 and len({c["event"] for c in b}) == 2 and b[0]["free"] >= b[1]["free"]          # un pari par match
    assert b[0]["outcome"] == "AWAY" and b[0]["free"] == pytest.approx(3.2 * 0.226, abs=0.03) and all(2.5 <= c["odds"] <= 6 for c in L)
    json.dumps(L)


# ------------------------------------------------------------------ quota et clôture
def test_quota_goes_to_betclic_when_the_other_prices_are_known(tmp_path):
    con = base(tmp_path)
    idx = EventIndex()
    idx.events = dict(EV)
    row = lambda b, i, h: ("e", b, f"M{i}", "FULL_TIME", "", "HOME", "x", 2.0, iso(h))
    assert cloud.ps_books(con, idx, "soccer_epl", set(), NOW) == cloud.BOOKS               # la bourse ne suit pas ce match
    assert cloud.ps_books(con, idx, "soccer_epl", {"e"}, NOW) == cloud.BOOKS               # Pinnacle jamais lu en entier
    con.executemany("INSERT INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [row("ps3838", i, -20) for i in range(5)] + [row("unibet-fr", i, -2) for i in range(10)])
    assert cloud.ps_books(con, idx, "soccer_epl", {"e"}, NOW) == ("betclic", "winamax")
    con.executemany("INSERT INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [row("winamax", i, -1) for i in range(10)])
    assert cloud.ps_books(con, idx, "soccer_epl", {"e"}, NOW) == ("betclic",)


def test_closing_price_judges_each_proposed_bet(tmp_path):
    con, start = base(tmp_path), EV["e"]["start"]
    bourse.refresh(con, EV, start - timedelta(minutes=10), S.Client(Fake({"1": (0.55, 0.25, 0.20)}), sleep=lambda s: None))
    con.execute("INSERT INTO c_quotes VALUES('e','betclic','MATCH_RESULT','FULL_TIME','','HOME','1',1.9,?)", ((start - timedelta(hours=1)).isoformat(),))
    con.execute("INSERT INTO c_picks(created_at, event, match, league, start, market, label, book, odds, prob, value, stake_pct, kind, notified, period, line, outcome)"
                " VALUES(?,'e','Chelsea – Aston Villa','soccer_epl',?,'MATCH_RESULT','Résultat : 1','betclic',2.0,0.5,0.02,0.01,'stats',1,'FULL_TIME','','HOME')", (iso(), start.isoformat()))
    assert cloture.run(con, start - timedelta(minutes=5)) == 0                         # pas encore commencé
    assert cloture.run(con, start + timedelta(minutes=5)) == 1 and cloture.run(con, start + timedelta(minutes=20)) == 0
    assert cloture.clv(cloture.table(con), {"event": "e", "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME", "odds": 2.0}) == pytest.approx(0.10, abs=0.005)
    con.execute("UPDATE c_picks SET result='perdu'")
    past = cloud.past_bets(con, start + timedelta(hours=4))
    assert past[0]["c"] == pytest.approx(0.10, abs=0.005) and past[0]["r"] == 0          # perdu, mais bien payé


def test_fit_is_the_same_when_restarted_from_the_previous_one():
    imp = implied.build((0.4, 0.1, -0.15, -0.2, -0.2))
    keys = [("MATCH_RESULT", "FULL_TIME", "", k) for k in RES] + [("OVER_UNDER", "FULL_TIME", l, o) for l in ("1.5", "2.5", "3.5") for o in ("OVER", "UNDER")] + \
        [("MATCH_RESULT", "FIRST_HALF", "", k) for k in RES] + [("ASIAN_HANDICAP", "FULL_TIME", "-0.5", "HOME"), ("BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "YES")]
    T = {k: float(implied.prob(imp, *k)) for k in keys}
    a, b = implied.fit(T), implied.fit(T, (0.6, 0.0, 0.0, -0.1, -0.3))
    assert a.fit_error < 1e-3 and b.fit_error < 1e-3
    for k in [*keys, ("CORRECT_SCORE", "FULL_TIME", "", "s:2-1"), ("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:HOME|HOME")]:
        assert implied.prob(a, *k) == pytest.approx(implied.prob(imp, *k), abs=2e-3) and implied.prob(b, *k) == pytest.approx(implied.prob(a, *k), abs=2e-3)


def test_watch_before_kickoff_reads_the_bookmaker_again_and_alerts(tmp_path, monkeypatch):
    """Composition connue à 1 h du match : la bourse bouge de 6 points, Unibet pas encore. Sa page est relue et le pari notifié."""
    ev = {"e": {**EV["e"], "start": NOW + timedelta(hours=1.5)}}
    con = base(tmp_path, ev, "state.db")
    start = (NOW + timedelta(hours=1.5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    put = lambda q: con.executemany("INSERT OR REPLACE INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [(x.event, x.book, x.market, x.period, x.line, x.outcome, x.label, x.odds, x.fetched_at) for x in q])
    put(trio("unibet-fr", (1.95, 3.4, 4.0), -0.5) + trio("betclic", (1.95, 3.4, 4.1), -0.5))
    bourse.refresh(con, ev, NOW - timedelta(hours=1), S.Client(Fake(start=start), sleep=lambda s: None))
    con.commit()
    con.close()
    (tmp_path / "data.json").write_text(json.dumps({"play": [], "notifs": []}))
    sent, pages = [], []
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    monkeypatch.setattr(cloud, "notify", lambda title, body, **k: sent.append(title) or True)
    monkeypatch.setattr(cloud, "matrices", lambda *a: {})
    real = bourse.refresh
    monkeypatch.setattr(bourse, "refresh", lambda c, e, n, only=None: real(c, e, n, S.Client(Fake({"1": (0.56, 0.24, 0.20)}, start=start), sleep=lambda s: None), only))

    def unibet(c, idx, now, market):
        pages.append(dict(market.moved))
        c.executemany("INSERT OR REPLACE INTO c_quotes VALUES(?,?,?,?,?,?,?,?,?)", [(x.event, x.book, x.market, x.period, x.line, x.outcome, x.label, x.odds, x.fetched_at) for x in trio("unibet-fr", (1.95, 3.4, 4.0))])
        return {"matchs lus": 1}
    monkeypatch.setattr(cloud, "fetch_unibet_full", unibet)
    monkeypatch.setattr(cloud, "fetch_winamax_full", lambda *a: {})
    monkeypatch.setattr(cloud, "LIVE", {"events": ev, "quotes": [], "imps": {}})
    assert cloud.quick_market(tmp_path) is True
    assert pages and pages[0]["e"] == pytest.approx(0.06) and len(sent) == 1 and "Unibet" in sent[0]
    play = json.loads((tmp_path / "data.json").read_text())["play"]
    assert [(b["outcome"], b["book"]) for b in play] == [("HOME", "unibet-fr")] and 0.05 < play[0]["value"] < 0.12
    assert cloud.quick_market(tmp_path) is False and len(sent) == 1                      # rien de nouveau : pas de deuxième alerte


def test_clubs_have_the_same_name_everywhere():
    """20 décembre 2026 : neuf championnats d'Unibet n'étaient jamais lus, et des clubs n'étaient pas reconnus d'un site à l'autre."""
    from valuebet.sources import direct, unibet_full
    from valuebet.teams import same_team
    for a, b in (("Queens Park R.", "QPR"), ("FortunaSittard", "For Sittard"), ("Louvain", "OH Leuven"), ("St Trond", "Sint-Truidense"), ("Celta Fortuna", "Celta B"),
                 ("Sporting", "Sp Lisbon"), ("Aris Salonique", "Aris Thessaloniki"), ("AEK Athènes", "AEK Athens"), ("NEC Nimègue", "Nijmegen"), ("Padoue", "Padova")):
        assert same_team(a, b), (a, b)
    for a, b in (("Celta Fortuna", "Celta Vigo"), ("Real Sociedad B", "Real Sociedad"), ("Sporting", "Sporting Gijon")):
        assert not same_team(a, b), (a, b)
    page = '<a href="/paris-football/pays-bas/d1-pays-bas/1234567/az-psv">'          # une page de pays ne cite que ses matchs
    assert unibet_full.competitions(page) == {"pays-bas/d1-pays-bas"} and direct.discover_unibet([page]) == {"soccer_netherlands_eredivisie": "pays-bas/d1-pays-bas"}
    assert {lg for lg in cloud.ALL_LEAGUES if lg.startswith("soccer_")} - set(direct.UNIBET_PAGES) <= {"soccer_germany_dfb_pokal", "soccer_uefa_europa_conference_league"}


def test_thinly_traded_match_has_no_reference():
    q = trio("betclic", (1.5, 4.2, 6.0))
    assert bourse.blend(q, {"e": book(p=(0.62, 0.22, 0.16), w=0.04)}) == q                    # coupe entre petits clubs : 4 points d'écart
    assert any(x.book == "ps3838" for x in bourse.blend(q, {"e": book(p=(0.62, 0.22, 0.16), w=0.02)}))


def test_thin_match_is_not_live_and_an_old_exchange_gives_way_to_pinnacle(tmp_path):
    con = base(tmp_path)
    bourse.refresh(con, EV, NOW, S.Client(Fake(w=0.05), sleep=lambda s: None))
    assert bourse.load(con, NOW) == {}                                               # relevé, mais pas assez échangé pour juger une cote
    q = trio("betclic", (2.0, 3.4, 4.0)) + trio("ps3838", (1.95, 3.6, 4.3))
    assert bourse.blend(q, {"e": book(-3)}) == q                                     # bourse muette depuis 3 h, Pinnacle vient d'être lu
