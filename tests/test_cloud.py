import math
"""Moteur « tous les paris » et passage automatique (version en ligne)."""
from datetime import datetime, timedelta

from valuebet import board_engine as be
from valuebet.boards import EventIndex, Quote, event_quotes

NOW = datetime(2026, 12, 3, 12)
T = NOW.isoformat()


def _ev(n, odds_bc, odds_wx, odds_ub, odds_ps):
    eid = f"m{n}"
    q = []
    for book, (h, d, a) in (("betclic", odds_bc), ("winamax", odds_wx), ("unibet-fr", odds_ub), ("ps3838", odds_ps)):
        for o, v in (("HOME", h), ("DRAW", d), ("AWAY", a)):
            q.append(Quote(eid, book, "MATCH_RESULT", "FULL_TIME", "", o, f"Résultat : {o}", v, T))
    return eid, q


def test_error_boost_and_stake():
    events, quotes = {}, []
    for n in range(6):
        eid, q = _ev(n, (2.0, 3.4, 3.8), (2.02, 3.3, 3.7), (1.98, 3.35, 3.9), (2.08, 3.55, 3.95))
        events[eid] = {"home": f"A{n}", "away": f"B{n}", "start": NOW + timedelta(days=1), "league": "soccer_epl"}
        quotes += q
    # erreur nette chez Winamax sur le match 0 : 2,85 au lieu de ~2,0
    quotes = [Quote(q.event, q.book, q.market, q.period, q.line, q.outcome, q.label, 2.85, T)
              if (q.event, q.book, q.outcome) == ("m0", "winamax", "HOME") else q for q in quotes]
    res = be.evaluate(quotes, events, {}, NOW, {})
    top = res["errors"][0]
    assert (top.event, top.book, top.outcome, top.boost) == ("m0", "winamax", "HOME", True)
    assert top.market_edge > 0.3
    play = [b for b in res["play"] if b.event == "m0"]
    assert play and play[0].book == "winamax" and 0 < play[0].stake_pct <= 0.025


def test_play_keeps_three_unrelated_bets_per_match():
    """« À jouer » : résultat, buts et buteurs peuvent cohabiter, trois paris au plus par match."""
    events, quotes = {}, []
    odds = {"betclic": 2.0, "unibet-fr": 1.98, "winamax": 2.02, "ps3838": 2.08}
    for n in range(6):
        eid = f"m{n}"
        events[eid] = {"home": f"A{n}", "away": f"B{n}", "start": NOW + timedelta(hours=2), "league": "soccer_epl"}
        for book, v in odds.items():
            good = 2.5 if n == 0 and book == "winamax" else v
            for market, line, a, b in (("DRAW_NO_BET", "", "HOME", "AWAY"), ("OVER_UNDER", "2.5", "OVER", "UNDER")):
                quotes += [Quote(eid, book, market, "FULL_TIME", line, a, f"{market} {a}", good, T),
                           Quote(eid, book, market, "FULL_TIME", line, b, f"{market} {b}", 1.75, T)]
            for who in ("x", "y"):
                quotes.append(Quote(eid, book, "ANYTIME_GOALSCORER", "FULL_TIME", "", who, f"Buteur : {who}", 3.6 if good == 2.5 else v, T))
    groups = [be._corr_group(b.market, b.outcome) for b in be.evaluate(quotes, events, {}, NOW, {})["play"] if b.event == "m0"]
    assert len(groups) == 3 == len(set(groups))


def test_systematic_bias_is_not_an_error():
    """Un bookmaker ×2 sur TOUS les matchs : pari défini autrement, pas une erreur."""
    events, quotes = {}, []
    for n in range(6):
        eid = f"m{n}"
        events[eid] = {"home": f"A{n}", "away": f"B{n}", "start": NOW + timedelta(days=1), "league": "soccer_epl"}
        for book, v in (("betclic", 5.5), ("unibet-fr", 5.6), ("winamax", 12.0)):
            quotes.append(Quote(eid, book, "AWAY_WIN_BOTH_HALVES", "FULL_TIME", "", "YES", "x", v, T))
    res = be.evaluate(quotes, events, {}, NOW, {})
    assert not [b for b in res["errors"] if b.book == "winamax"]
    assert not res["play"]


def test_player_markets_match_across_books():
    idx = EventIndex()
    mk = lambda name, odds: {"canonicalMarket": "ANYTIME_GOALSCORER", "period": "FULL_TIME", "isActive": True,
                             "selections": [{"canonicalOutcome": "OTHER", "rawName": name, "odds": odds, "isActive": True,
                                             "context": {"player": name}}]}
    a = {"eventId": "1", "betradarId": "99", "home": "Paris SG", "away": "Lens", "startTime": "2026-12-05T20:00:00Z",
         "markets": [mk("Kylian Mbappé", 1.9)]}
    b = {"eventId": "x7", "home": "Paris Saint-Germain", "away": "RC Lens", "startTime": "2026-12-05T20:00:00Z",
         "markets": [mk("K. Mbappe", 2.0)]}
    qa = event_quotes("betclic", a, idx.resolve(a, "soccer_france_ligue_one"), T)
    qb = event_quotes("ps3838", b, idx.resolve(b, "soccer_france_ligue_one"), T)
    assert qa[0].sel == qb[0].sel


# ------------------------------------------------------------------ apprentissage
def test_learning_corrects_overconfident_category():
    import sqlite3
    from datetime import datetime, timedelta
    from valuebet import learning
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(learning.SCHEMA)
    # 200 pronostics « marché · joueurs » annoncés à 40 % qui ne gagnent que 25 % du temps, CLV négative
    for i in range(200):
        con.execute("INSERT INTO c_track(event,label,book,start,market,period,line,outcome,cat,prob,prob_raw,odds,clv,won)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"e{i}", "x", "winamax", (datetime.utcnow() - timedelta(days=3)).isoformat(), "ANYTIME_GOALSCORER", "FULL_TIME", "", "p:x",
                     "marché · joueurs", 0.4, 0.4, 2.8, -0.08, 1.0 if i % 4 == 0 else 0.0))
    st = learning.fit(con)
    c = st["cats"]["marché · joueurs"]
    assert st["global_delta"] + c["delta"] < -0.4          # chances nettement baissées
    assert c["trust"] < 0.85 and c["disabled"]               # mises réduites, type mis de côté
    assert st["level"] == "à surveiller"


def test_learning_shrinks_with_few_samples():
    import sqlite3
    from datetime import datetime, timedelta
    from valuebet import learning
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(learning.SCHEMA)
    for i in range(5):        # 5 pertes seulement : la correction doit rester faible
        con.execute("INSERT INTO c_track(event,label,book,start,market,period,line,outcome,cat,prob,prob_raw,odds,clv,won)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"e{i}", "x", "betclic", (datetime.utcnow() - timedelta(days=3)).isoformat(),
                    "MATCH_RESULT", "FULL_TIME", "", "HOME", "Pinnacle · résultat", 0.5, 0.5, 2.1, 0.02, 0.0))
    st = learning.fit(con)
    c = st["cats"]["Pinnacle · résultat"]
    assert abs(st["global_delta"] + c["delta"]) < 0.3 and not c["disabled"] and c["trust"] >= 1.0


def test_learner_adjust_and_results():
    from valuebet import learning
    from valuebet.board_engine import Bet
    b = Bet(event="e", match="A – B", league="l", start="2026-01-01T00:00:00", market="MATCH_RESULT", label="1",
            book="betclic", odds=2.2, prob=0.5, fair_odds=2.0, value=0.1, value_low=0.05, confidence="élevée",
            sources={"Pinnacle": 0.5, "modèle": None, "marché": 0.5}, outcome="HOME")
    learning.Learner({"global_delta": 0.0, "cats": {"Pinnacle · résultat": {"delta": -0.2, "trust": 0.7, "n_res": 80}}}).adjust(b)
    assert b.prob < 0.5 and b.prob_raw == 0.5 and b.trust == 0.7 and b.confidence == "moyenne"
    assert learning.outcome_result("MATCH_RESULT", "FULL_TIME", "", "HOME", (2, 1, 0, 1)) == 1.0
    assert learning.outcome_result("MATCH_RESULT", "FIRST_HALF", "", "HOME", (2, 1, 0, 1)) == 0.0
    assert learning.outcome_result("OVER_UNDER", "SECOND_HALF", "2.5", "OVER", (2, 1, 0, 1)) == 0.0
    assert learning.outcome_result("DRAW_NO_BET", "FULL_TIME", "", "HOME", (1, 1, 0, 0)) == 0.5


def test_clv_needs_newer_odds():
    """Sans cote relevée après le pronostic, pas de CLV (sinon le pronostic se validerait lui-même)."""
    import sqlite3
    from datetime import datetime
    from valuebet import learning
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(learning.SCHEMA)
    con.executescript("CREATE TABLE c_quotes (event TEXT, book TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT,"
                      " label TEXT, odds REAL, fetched_at TEXT)")
    for t, home_ps in (("2026-01-01T10:00:00", 2.0), ("2026-01-01T19:00:00", 1.8)):
        for bk, o in (("ps3838", home_ps), ("betclic", 2.2)):
            con.execute("DELETE FROM c_quotes WHERE book=? AND outcome='HOME'", (bk,))
            con.execute("INSERT INTO c_quotes VALUES('e',?,'MATCH_RESULT','FULL_TIME','','HOME','1',?,?)", (bk, o, t))
            con.execute("DELETE FROM c_quotes WHERE book=? AND outcome='AWAY'", (bk,))
            con.execute("INSERT INTO c_quotes VALUES('e',?,'MATCH_RESULT','FULL_TIME','','AWAY','2',?,?)", (bk, 1 / (1.03 - 1 / o), t))
    for first in ("2026-01-01T10:00:00", "2026-01-01T19:00:00"):
        con.execute("INSERT INTO c_track(event,label,book,start,market,period,line,outcome,cat,first_at,odds,prob,prob_raw)"
                    " VALUES('e','1',?,?,'MATCH_RESULT','FULL_TIME','','HOME','x',?,2.2,0.5,0.5)",
                    ("betclic" if first < "2026-01-01T12" else "winamax", "2026-01-01T20:00:00", first))
    learning.close(con, datetime(2026, 1, 1, 21))
    clv = {r["book"]: r["clv"] for r in con.execute("SELECT * FROM c_track")}
    assert clv["betclic"] is not None and clv["betclic"] > 0.1      # Pinnacle a baissé ensuite : la cote prise battait la clôture
    assert clv["winamax"] is None                                    # aucune cote plus récente que le pronostic


def test_push_keys_and_subscriptions(monkeypatch):
    import sqlite3
    from valuebet import push
    monkeypatch.setenv("NTFY_URL", "https://ntfy.sh/secret-topic")
    priv, pub = push.keys()
    priv2, pub2 = push.keys()
    assert pub == pub2 and len(pub) == 87                    # clé déterministe, point P-256 non compressé
    assert push.topic(pub).startswith("valuebet-sub-")
    ok = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}
    bad = {"endpoint": "https://evil.example.com/abc", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}
    assert push._valid(ok) and not push._valid(bad)
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(push.SCHEMA)
    assert push.count(con) == 0 and push.send(con, "t", "b") == 0


def test_power_no_vig_and_noise_aware_boost():
    from datetime import datetime, timedelta
    from valuebet.board_engine import no_vig, evaluate
    from valuebet.boards import Quote
    t = "2026-01-01T10:00:00"
    qs = [Quote("e", "ps3838", "MATCH_RESULT", "FULL_TIME", "", o, o, x, t) for o, x in (("HOME", 1.5), ("DRAW", 4.2), ("AWAY", 7.0))]
    nv = no_vig(qs)
    p = {k[4]: v["ps3838"] for k, v in nv.items()}
    assert abs(sum(p.values()) - 1) < 1e-6
    assert p["AWAY"] < (1 / 7.0) / sum(1 / x for x in (1.5, 4.2, 7.0))     # l'outsider perd plus de marge
    # un bookmaker toujours ~+50 % sur les buteurs à grosse cote : pas signalé comme boost
    now = datetime(2026, 1, 1, 10, 30)
    quotes, events = [], {}
    for i in range(10):
        ev = f"m{i}"
        events[ev] = {"home": f"H{i}", "away": f"A{i}", "league": "l", "start": now + timedelta(days=1)}
        for pl in range(3):
            o = f"p:x{i}{pl}"
            for book, odd in (("betclic", 10.0), ("unibet-fr", 10.5), ("winamax", 15.0 + (5 if (i, pl) == (0, 0) else 0))):
                quotes.append(Quote(ev, book, "ANYTIME_GOALSCORER", "FULL_TIME", "", o, f"Buteur {o}", odd, t))
    res = evaluate(quotes, events, {}, now, {})
    boosts = [b for b in res["errors"] if b.boost]
    assert all(b.outcome == "p:x00" for b in boosts)


def test_implied_fit_reproduces_pinnacle_and_derives_markets():
    from valuebet import implied
    true = implied.build((math.log(1.6), math.log(1.1), -0.3, 0.0, 0.0))     # distribution « vraie »
    sharp = {}
    for o in ("HOME", "DRAW", "AWAY"):
        sharp[("MATCH_RESULT", "FULL_TIME", "", o)] = implied.prob(true, "MATCH_RESULT", "FULL_TIME", "", o)
    for L in ("1.5", "2.5", "3.5", "2.25"):
        for o in ("OVER", "UNDER"):
            sharp[("OVER_UNDER", "FULL_TIME", L, o)] = implied.prob(true, "OVER_UNDER", "FULL_TIME", L, o)
    for L, o in (("-0.5", "HOME"), ("0.5", "AWAY"), ("-1", "HOME"), ("1", "AWAY")):
        sharp[("ASIAN_HANDICAP", "FULL_TIME", L, o)] = implied.prob(true, "ASIAN_HANDICAP", "FULL_TIME", L, o)
    imp = implied.fit(sharp)
    assert imp is not None and imp.fit_error < 0.01
    for key in (("BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "YES"), ("HOME_WIN_TO_NIL", "FULL_TIME", "", "YES"),
                ("CORRECT_SCORE", "FULL_TIME", "", "s:1-1")):
        assert abs(implied.prob(imp, *key) - implied.prob(true, *key)) < 0.02
    # double chance : exacte à partir du 1N2
    dc = implied.derived(imp, sharp, "DOUBLE_CHANCE", "FULL_TIME", "", "DRAW_AWAY")
    assert abs(dc - sharp[("MATCH_RESULT", "FULL_TIME", "", "DRAW")] - sharp[("MATCH_RESULT", "FULL_TIME", "", "AWAY")]) < 1e-9


def test_asian_handicap_pairs_opposite_lines():
    from valuebet.boards import Quote
    from valuebet.board_engine import no_vig
    t = "2026-01-01T10:00:00"
    qs = [Quote("e", "ps3838", "ASIAN_HANDICAP", "FULL_TIME", "-0.5", "HOME", "1 -0,5", 3.38, t),
          Quote("e", "ps3838", "ASIAN_HANDICAP", "FULL_TIME", "0.5", "AWAY", "2 +0,5", 1.35, t),
          Quote("e", "ps3838", "ASIAN_HANDICAP", "FULL_TIME", "-0.5", "AWAY", "2 -0,5", 2.06, t),
          Quote("e", "ps3838", "ASIAN_HANDICAP", "FULL_TIME", "0.5", "HOME", "1 +0,5", 1.833, t)]
    nv = no_vig(qs)
    h = nv[("e", "ASIAN_HANDICAP", "FULL_TIME", "-0.5", "HOME")]["ps3838"]
    a = nv[("e", "ASIAN_HANDICAP", "FULL_TIME", "0.5", "AWAY")]["ps3838"]
    assert abs(h + a - 1) < 1e-6 and 0.25 < h < 0.32


def test_pulsescore_credits_are_kept_for_prematch(tmp_path):
    """Les crédits du jour ne partent plus le matin : chaque compétition qui joue aujourd'hui garde son relevé
    d'avant-match, dans l'ordre des coups d'envoi."""
    from valuebet import cloud, db
    con = db.connect(str(tmp_path / "r.db"))
    now = datetime(2026, 12, 5, 7, 0)
    mins = {"L1": 12 * 60 + 45, "SA": 13 * 60, "L2": 60, "PL": 30 * 60}   # PL : demain
    reserve = cloud.prematch_reserve(con, mins, "ps", now)
    assert reserve == ["L2", "L1", "SA"]
    # le matin, budget de 16 (4 relevés) : un relevé « lointain » n'est permis que s'il en reste après la réserve
    assert not cloud.ps_allowed("L1", mins, reserve, 12, 4)
    assert cloud.ps_allowed("PL", mins, reserve, 16, 4)
    # L2 est dans sa fenêtre d'avant-match : prioritaire
    assert cloud.ps_allowed("L2", mins, reserve, 4, 4)
    db.kv_set(con, "c_last:ps:L2", now.isoformat())
    assert cloud.prematch_reserve(con, mins, "ps", now) == ["L1", "SA"]


def test_stat_picks_penalise_big_odds_unless_really_worth_it():
    from datetime import datetime, timedelta
    from valuebet import stats_picks
    from valuebet.boards import Quote
    now = datetime(2026, 1, 1, 10)
    t = now.isoformat()

    class MP:      # probabilités « selon les stats »
        P = {"HOME": 0.52, "OVER": 0.08, "AWAY": 0.16}

        def prob(self, market, period, line, outcome, home="", away=""):
            return self.P.get(outcome)
    ev = {"e": {"home": "A", "away": "B", "league": "soccer_epl", "start": now + timedelta(hours=5)}}
    qs = [Quote("e", "betclic", "MATCH_RESULT", "FULL_TIME", "", "HOME", "1", 2.2, t),        # +14 % sur une cote à 2,2
          Quote("e", "winamax", "OVER_UNDER", "FULL_TIME", "4.5", "OVER", "+4,5", 15.0, t),    # +20 % mais cote 15
          Quote("e", "unibet-fr", "MATCH_RESULT", "FULL_TIME", "", "AWAY", "2", 8.0, t),         # +28 % sur une cote 8
          Quote("e", "pmu", "MATCH_RESULT", "FULL_TIME", "", "AWAY", "2", 9.0, t)]              # bookmaker non suivi
    out = {c["label"]: c for c in stats_picks.picks(qs, ev, {"e": MP()}, None, now)}
    assert "1" in out and "2" in out and ("+4,5" not in out or not out["+4,5"]["solid"])      # grosse cote : au mieux « moins sûr »
    assert out["1"]["score"] > 0 and out["2"]["value_low"] >= stats_picks.need(8.0) and out["2"]["book"] == "unibet-fr"
    assert not out["1"]["wild"] and not out["2"]["wild"]
    # un avantage énorme (+96 %) n'est pas mélangé aux autres : il va dans la liste « à vérifier »
    qs2 = [Quote("e", "betclic", "MATCH_RESULT", "FULL_TIME", "", "HOME", "1", 3.77, t)]
    w = stats_picks.picks(qs2, ev, {"e": MP()}, None, now)
    assert len(w) == 1 and w[0]["wild"]


def test_stretch_keeps_total_and_widens_gap():
    import math
    from valuebet.oddsmaker import stretch
    p0 = stretch._res_probs(1.8, 0.9, 0.45, 0.45, -0.05, -0.05, 0.0)
    p1 = stretch._res_probs(1.8, 0.9, 0.45, 0.45, -0.05, -0.05, 0.3)
    assert abs(sum(p0) - 1) < 1e-6 and abs(sum(p1) - 1) < 1e-6
    assert p1[0] > p0[0] and p1[2] < p0[2]          # le favori monte, l'outsider baisse


def test_stats_track_settles_and_summarises():
    import sqlite3
    from datetime import datetime, timedelta
    from valuebet import stats_track
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(stats_track.SCHEMA)
    now = datetime(2026, 12, 7, 12)
    base = {"match": "A – B", "league": "l", "start": (now - timedelta(hours=5)).isoformat(), "period": "FULL_TIME",
            "line": "", "prob": 0.5, "value": 0.1}
    items = [dict(base, event="e", label="1", book="betclic", market="MATCH_RESULT", outcome="HOME", odds=2.2,
                  pinnacle=0.47, wild=False),
             dict(base, event="e", label="2", book="winamax", market="MATCH_RESULT", outcome="AWAY", odds=6.0,
                  pinnacle=0.12, wild=True)]
    assert stats_track.record(con, items, now) == 2 and stats_track.record(con, items, now) == 0
    assert stats_track.settle(con, {"e": (2, 0, 1, 0)}, now) == 2
    s = stats_track.summary(con)
    assert s["normaux"]["tous"]["gagnés"] == 1 and s["normaux"]["tous"]["bénéfice_unités"] == 1.2
    assert s["au-delà de 35 %"]["tous"]["bénéfice_unités"] == -1
    assert s["normaux"]["Pinnacle d'accord"]["réglés"] == 1


def test_elo_fit_recovers_parameters():
    import random
    from datetime import date, timedelta
    from valuebet import elo
    rnd = random.Random(1)
    true = {"c": 0.28, "h": 0.30, "k": 0.40, "rho": 0.0}
    rows = []
    d0 = date(2025, 1, 1)
    for i in range(4000):
        eh, ea = rnd.gauss(1700, 120), rnd.gauss(1700, 120)
        lam, mu = elo.rates(true, eh, ea)
        g = lambda l: sum(1 for _ in iter(lambda: rnd.random() < 0, True)) if False else _pois(rnd, l)
        rows.append((d0 + timedelta(days=i // 10), eh, ea, g(lam), g(mu), None))
    p = elo.fit(rows)
    assert abs(p["k"] - 0.40) < 0.05 and abs(p["h"] - 0.30) < 0.06 and abs(p["c"] - 0.28) < 0.05
    assert p["log_loss_1n2"]["Elo"] < p["log_loss_1n2"]["fréquences seules"]
    mp = elo.match_probs_from(p, 1900, 1600)
    assert mp.prob("MATCH_RESULT", "FULL_TIME", "", "HOME") > 0.6


def _pois(rnd, lam):
    import math
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p < L:
            return k
        k += 1


def test_elo_find_names():
    from valuebet import elo
    rt = {"Internazionale": {"elo": 1950, "country": "ITA", "level": 1}, "Inter Turku": {"elo": 1300, "country": "FIN", "level": 1},
          "Man City": {"elo": 1980, "country": "ENG", "level": 1}, "Man United": {"elo": 1800, "country": "ENG", "level": 1},
          "Atlético": {"elo": 1910, "country": "ESP", "level": 1}, "PSG": {"elo": 2000, "country": "FRA", "level": 1},
          "Sporting": {"elo": 1850, "country": "POR", "level": 1},
          "Slovan Liberec": {"elo": 1556, "country": "CZE", "level": 1}, "Bratislava": {"elo": 1620, "country": "SVK", "level": 1}}
    assert elo.find("Inter Milan", rt) == "Internazionale"
    assert elo.find("Manchester City", rt) == "Man City" and elo.find("Manchester United", rt) == "Man United"
    assert elo.find("Atlético Madrid", rt) == "Atlético" and elo.find("Paris Saint Germain", rt) == "PSG"
    assert elo.find("Sporting Lisbon", rt) == "Sporting"
    assert elo.find("ŠK Slovan Bratislava", rt) == "Bratislava"


def test_opening_odds_and_interest_index():
    import sqlite3
    from datetime import datetime, timedelta
    from valuebet import cloud, board_engine
    from valuebet.boards import Quote
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(cloud.SCHEMA)
    con.execute("INSERT INTO c_events VALUES('e','soccer_epl','A','B','2026-12-10T20:00:00',NULL)")
    t1, t2 = "2026-12-09T08:00:00", "2026-12-09T18:00:00"
    q1 = [Quote("e", "ps3838", "MATCH_RESULT", "FULL_TIME", "", o, o, x, t1) for o, x in (("HOME", 2.0), ("DRAW", 3.6), ("AWAY", 4.0))]
    op = cloud.record_open(con, q1)
    q2 = [Quote("e", "ps3838", "MATCH_RESULT", "FULL_TIME", "", o, o, x, t2) for o, x in (("HOME", 1.85), ("DRAW", 3.7), ("AWAY", 4.6))]
    op = cloud.record_open(con, q2)
    key = ("e", "MATCH_RESULT", "FULL_TIME", "", "HOME")
    assert op[key]["ps3838"] == 2.0 and 0.45 < op[key]["pin"] < 0.5          # première cote gardée
    now = datetime(2026, 12, 9, 19)
    ev = {"e": {"home": "A", "away": "B", "league": "soccer_epl", "start": datetime(2026, 12, 10, 20)}}
    qs = q2 + [Quote("e", "betclic", "MATCH_RESULT", "FULL_TIME", "", "HOME", "1", 2.05, t2),
               Quote("e", "betclic", "MATCH_RESULT", "FULL_TIME", "", "DRAW", "N", 3.3, t2),
               Quote("e", "betclic", "MATCH_RESULT", "FULL_TIME", "", "AWAY", "2", 3.6, t2)]
    res = board_engine.evaluate(qs, ev, {}, now, {"open": op})
    b = next(x for x in res["stats"] if x.outcome == "HOME" and x.book == "betclic")
    assert b.pin_move is not None and b.pin_move > 0.01 and b.margin is not None and b.margin > 0
    assert b.interest == 100.0 and b.liquidity == "grand · principal"


def test_team_profile_from_history():
    from datetime import datetime
    import pandas as pd
    from valuebet.team_stats import TeamStats
    clubs = ["Lens", "Lille", "Nantes", "Brest"]            # historique fabriqué ici : le test ne dépend d'aucun fichier
    df = pd.DataFrame([{"date": pd.Timestamp("2026-08-01") + pd.Timedelta(days=4 * i), "home": clubs[i % 4], "away": clubs[(i + 1 + i // 4 % 3) % 4],
                        "hg": i % 3, "ag": (i // 2) % 3} for i in range(28)])
    ts = TeamStats(df, datetime(2026, 12, 1))
    t = ts.teams[0]
    p = ts.profile(t, "home")
    assert p and len(p["forme5"]) == 5 and set(p["forme5"]) <= set("VND") and 0 <= p["points10"] <= 3
    assert p["repos_jours"] >= 0 and len(p["derniers"]) == 5
    other = next(x for x in ts.teams if x != t)
    assert isinstance(ts.h2h(t, other), list)


def test_reliability_metrics():
    from valuebet import learning
    rows = [{"league": "soccer_epl", "cat": "Pinnacle · résultat", "prob": 0.5, "odds": 2.1, "won": w, "clv": 0.02}
            for w in (1, 0, 1, 1, 0, 0, 1, 0, 1, 0)]
    r = learning.reliability(rows)
    g = r["global"]
    assert g["vérifiés"] == 10 and g["brier"] == 0.25 and abs(g["roi"] - (5 * 1.1 - 5) / 10) < 1e-9 and g["clv"] == 0.02
    assert r["calibration"][0]["observé"] == 0.5 and "soccer_epl" in r["championnats"]


def test_boost_tool_export():
    from datetime import datetime, timedelta
    from valuebet import boost_tool
    from valuebet.boards import Quote
    from valuebet.oddsmaker.model import half_matrix
    from valuebet.oddsmaker.markets import MatchProbs
    now = datetime(2026, 12, 9, 12)
    m1, m2 = half_matrix(0.7, 0.5, -0.05), half_matrix(0.9, 0.6, -0.05)
    mp = MatchProbs(m1, m2, (0.7, 0.5), (0.9, 0.6))
    ev = {"e": {"home": "A", "away": "B", "league": "soccer_epl", "start": now + timedelta(days=1)}}
    qs = [Quote("e", b, "ANYTIME_GOALSCORER", "FULL_TIME", "", "p:x", "Buteur : X Y", o, now.isoformat())
          for b, o in (("betclic", 2.2), ("winamax", 2.4), ("unibet-fr", 2.3))]
    out = boost_tool.export(ev, qs, {"e": mp}, {}, now)
    assert len(out) == 1 and out[0]["source"] == "OddsMaker" and len(out[0]["ft"]) == 8
    assert abs(sum(map(sum, out[0]["ft"])) - 1) < 0.01
    pl = out[0]["players"][0]
    from valuebet.boost_tool import SCORER_KEEP
    assert pl["name"] == "X Y" and abs(pl["p"] - SCORER_KEEP / 2.3) < 1e-3


def test_ensure_history_skips_when_present(tmp_path, monkeypatch):
    from valuebet import elo
    from valuebet.config import settings
    from valuebet.sources import football_data
    monkeypatch.setattr(settings, "history_dir", str(tmp_path))
    calls = []
    monkeypatch.setattr(football_data, "download", lambda code, **k: calls.append(code))
    for s in settings.history_seasons[-3:]:
        (tmp_path / f"E0_{s}.csv").write_text("x")
    assert elo.ensure_history(["E0", "D1"]) == 1 and calls == ["D1"]


def test_elo_only_validated_countries():
    import sqlite3
    from valuebet import elo, db
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
    db.kv_set(con, "elo_ratings", {"day": "2026-12-08", "clubs": {"Villarreal": [1805, "ESP", 1], "Sabah": [1566, "AZE", 1],
                                                                  "Lille": [1770, "FRA", 1]}})
    from datetime import datetime
    ev = {"a": {"home": "Villarreal", "away": "Sabah FK", "league": "soccer_uefa_champs_league", "start": datetime(2026, 12, 9)},
          "b": {"home": "Villarreal", "away": "Lille", "league": "soccer_uefa_champs_league", "start": datetime(2026, 12, 9)}}
    mps = elo.match_probs(con, ev)
    assert mps["a"].elo_ok is False and mps["b"].elo_ok is True


def test_stat_picks_top30_ranked_without_duplicates():
    from datetime import datetime, timedelta
    from valuebet import stats_picks
    from valuebet.boards import Quote
    now = datetime(2026, 1, 1, 10)

    class MP:
        def prob(self, market, period, line, outcome, home="", away=""):
            return {"1.5": 0.80, "2": 0.82}.get(line) or {"MATCH_RESULT": 0.56, "BOTH_TEAMS_TO_SCORE": 0.54}.get(market, 0.55)
    ev = {f"e{i}": {"home": f"A{i}", "away": f"B{i}", "league": ("soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a")[i % 3], "start": now + timedelta(hours=5)} for i in range(12)}
    qs = []
    for i, e in enumerate(ev):
        def add(market, line, outcome, odds, period="FULL_TIME"):
            qs.append(Quote(e, "betclic", market, period, line, outcome, f"{market} {period} {line} {outcome}", odds + i / 1000, now.isoformat()))
        add("ASIAN_HANDICAP", "1.5", "AWAY", 1.45)
        add("EUROPEAN_HANDICAP", "2", "AWAY", 1.42)                 # même idée que le handicap +1,5
        add("AWAY_CLEAN_SHEET", "", "YES", 2.10)
        add("HOME_OVER_UNDER", "", "UNDER", 2.05)                   # même pari sous un autre nom : même chance
        add("MATCH_RESULT", "", "HOME", 2.05)
        add("BOTH_TEAMS_TO_SCORE", "", "YES", 2.15)
    out = stats_picks.picks(qs, ev, {e: MP() for e in ev}, None, now)
    assert len(out) == 20 and [c["rank"] for c in out] == list(range(1, 21))
    assert all(a["score"] >= b["score"] for a, b in zip(out, out[1:]))
    for e in ev:
        mine = [c for c in out if c["event"] == e]
        assert len(mine) <= stats_picks.MAX_PER_MATCH
        assert sum("HANDICAP" in c["market"] for c in mine) <= 1
        assert sum(c["market"] in ("AWAY_CLEAN_SHEET", "HOME_OVER_UNDER") for c in mine) <= 1
    assert max(sum(c["event"] == e for c in out) for e in ev) >= 2


def test_stat_picks_flags_are_real_booleans():
    """Un booléen numpy était écrit « False » (texte) dans data.json, et le site affichait l'accord de Pinnacle à l'envers."""
    import json
    from datetime import datetime, timedelta
    import numpy as np
    from valuebet import stats_picks
    from valuebet.boards import Quote
    now = datetime(2026, 1, 1, 10)

    class MP:
        def prob(self, *a, **k):
            return np.float64(0.55)
    q = Quote("e", "betclic", "MATCH_RESULT", "FULL_TIME", "", "HOME", "1", 2.2, now.isoformat())
    out = stats_picks.picks([q], {"e": {"home": "A", "away": "B", "league": "soccer_epl", "start": now + timedelta(hours=5)}},
                            {"e": MP()}, None, now, lambda sel: np.float64(0.40))
    got = json.loads(json.dumps(out, default=str))[0]
    assert got["market_agrees"] is False and got["wild"] is False and got["rank"] == 1


def test_zero_learned_weight_does_not_stop_the_pass():
    """Poids appris « marché » = 0 (nuit du 9 décembre 2026) : un pari sans Pinnacle ne doit pas faire planter le passage."""
    events, quotes = {}, []
    for n in range(4):
        eid, q = _ev(n, (2.0, 3.4, 3.8), (2.02, 3.3, 3.7), (1.98, 3.35, 3.9), (2.08, 3.55, 3.95))
        events[eid] = {"home": f"A{n}", "away": f"B{n}", "start": NOW + timedelta(days=1), "league": "soccer_epl"}
        quotes += [x for x in q if x.book != "ps3838"]
    for w in ({"w_sharp": 0.9, "w_model": 0.1, "w_cons": 0.0}, {"w_sharp": 0.0, "w_model": 0.0, "w_cons": 0.0}):
        assert be.evaluate(quotes, events, {}, NOW, dict(w)) is not None


def test_stats_cover_one_match_day():
    from valuebet.stats_picks import match_day
    now = datetime(2026, 12, 9, 8, 0)                       # 9 h à Paris
    ev = {k: {"start": s} for k, s in (("matin", datetime(2026, 12, 9, 7, 0)), ("soir", datetime(2026, 12, 9, 20, 0)),
                                       ("minuit", datetime(2026, 12, 9, 23, 30)), ("vendredi", datetime(2026, 12, 11, 19, 45)))}
    assert match_day(ev, now) == ({"soir": ev["soir"]}, "2026-12-09")      # 23 h 30 UTC : déjà le 10 à Paris
    assert match_day(ev, datetime(2026, 12, 9, 20, 30)) == ({"minuit": ev["minuit"]}, "2026-12-10")
    assert match_day(ev, datetime(2026, 12, 10, 0, 0))[1] == "2026-12-11" and match_day({}, now) == ({}, None)


def test_stats_top_mixes_types_and_fills_to_twenty():
    from valuebet.stats_picks import top
    fam = ("résultat", "buts", "handicaps et écarts")
    team = [{"event": f"e{i % 6}", "type": fam[i % 3] + " · x", "value_low": 0.10 - i / 100, "solid": i < 9, "label": f"t{i}", "wild": False}
            for i in range(30)]
    players = [{"event": f"e{i % 6}", "verdict": "rentable" if i < 4 else "limite" if i < 6 else "cher", "value_low": 0.08 - i / 50,
                "odds": 6.0 if i == 3 else 3.0, "label": "Buteur", "src": "fdo"} for i in range(8)]
    L = top(team, players)
    assert len(L) == 20 and [c["rank"] for c in L] == list(range(1, 21))
    assert sum(c["type"].startswith("résultat") for c in L) <= 8 and any(c["of"] == "player" for c in L) and all(c.get("verdict") != "cher" for c in L)
    # joueurs (16 décembre) : seulement les « rentables » avec un avantage prudent suffisant, cote 5 au plus
    assert {c["value_low"] for c in L if c["of"] == "player"} == {0.08, 0.06, 0.04}
    assert len([c for c in top(team, players, strict_players=False) if c["of"] == "player"]) == 6        # ancienne règle
    first_weak = next(i for i, c in enumerate(L) if not c["solid"])
    assert first_weak >= 8 and not any(c["solid"] for c in L[first_weak:])                     # les sûrs d'abord
    assert next(c for c in L if c["of"] == "player")["src"] == "fdo"                           # la source des stats du joueur reste lisible
    assert max(sum(c["event"] == e for c in L) for e in {c["event"] for c in L}) <= 5


def test_coupe_du_roi_suivie_et_verifiable():
    """Coupe du Roi : relevée les jours de match, score accepté seulement s'il ne peut pas inclure de prolongation,
    pas de paris de mi-temps (aucune source du score à la pause)."""
    from valuebet import cloud, learning
    from valuebet.config import LEAGUES
    lg = "soccer_spain_copa_del_rey"
    assert lg in cloud.LEAGUE_NAMES and lg in cloud.DAY_ONLY and LEAGUES[lg]["name"] == "Coupe du Roi"
    t = "2026-12-15T20:00:00Z"
    assert cloud.regulation_only({"t": t, "u": "2026-12-15T21:54:00Z"})          # figé à 1 h 54 : 90 minutes
    assert not cloud.regulation_only({"t": t, "u": "2026-12-15T22:31:00Z"})      # 2 h 31 : prolongation possible
    assert not cloud.regulation_only({"t": t, "u": None})
    assert learning.verifiable("MATCH_RESULT", "FULL_TIME", lg)
    # mi-temps des coupes proposées depuis le 16 décembre 2026 : ESPN donne le score à la pause
    assert learning.verifiable("MATCH_RESULT", "FIRST_HALF", lg)
    assert learning.verifiable("HALF_TIME_FULL_TIME", "FULL_TIME", lg)
    assert learning.verifiable("MATCH_RESULT", "FIRST_HALF", "soccer_spain_la_liga")
