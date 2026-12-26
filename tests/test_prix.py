"""Onglet Stats : le prix d'abord, 3 paris au plus par match (ni proches ni opposés), liste figée à 9 h."""
from datetime import datetime, timedelta

import pytest

from valuebet import cloud, db, joueurs, prix, stats_track
from valuebet.boards import Quote

NOW = datetime(2026, 12, 21, 8, 10)              # 9 h 10 à Paris


def bet(market, outcome, line="", period="FULL_TIME", ev="e", ret=0.98, of="team"):
    return {"event": ev, "market": market, "period": period, "line": line, "outcome": outcome, "ret": ret, "of": of}


def trio(ev, book, o, at=NOW):
    return [Quote(ev, book, "MATCH_RESULT", "FULL_TIME", "", k, f"Résultat : {k}", x, at.isoformat()) for k, x in zip(("HOME", "DRAW", "AWAY"), o)]


def game(ev="e", h=10, **k):
    return {ev: {"home": f"{ev}1", "away": f"{ev}2", "league": "soccer_epl", "start": NOW + timedelta(hours=h), **k}}


class MP:
    def __init__(self, p=0.5):
        self.p = p

    def prob(self, *a, **k):
        return self.p


def base(tmp_path):
    con = db.connect(str(tmp_path / "p.db"))
    con.executescript(cloud.SCHEMA), con.executescript(stats_track.SCHEMA), con.executescript(joueurs.SCHEMA)
    return con


def test_same_scenario_and_opposite_bets_are_not_paired():
    win, over = bet("MATCH_RESULT", "HOME"), bet("OVER_UNDER", "OVER", "2.5")
    assert prix.corr(win, win) == pytest.approx(1.0)
    assert abs(prix.corr(win, over)) < 0.35 and prix.fits(over, [win])                                    # peu de lien : les deux
    assert prix.corr(win, bet("MATCH_RESULT", "DRAW")) < -0.2 and not prix.fits(bet("MATCH_RESULT", "DRAW"), [win])      # opposés
    assert not prix.fits(bet("DOUBLE_CHANCE", "HOME_DRAW"), [win])                                           # presque le même
    assert not prix.fits(bet("AWAY_OVER_UNDER", "UNDER", "1.5"), [bet("OVER_UNDER", "UNDER", "2.5")])
    assert not prix.fits(bet("HALF_TIME_RESULT", "HOME", period="FIRST_HALF"), [win])
    L = prix.choose([win, over, bet("BOTH_TEAMS_TO_SCORE", "YES"), bet("MATCH_RESULT", "AWAY", ev="f", ret=0.99)], [], {}, 10)
    assert [c["event"] for c in L].count("e") <= 2 and L[0]["event"] == "f"


def test_three_bets_per_match_at_most(monkeypatch):
    monkeypatch.setattr(prix, "corr", lambda *a: 0.0)                  # paris sans lien : seule la limite par match joue
    bets = [bet("OVER_UNDER", "OVER", str(k + 0.5), ret=1 - k / 100) for k in range(5)]
    assert prix.choose(bets, [], {}, 10) == bets[:3]
    assert prix.choose(bets[2:], bets[:2], {}, 10) == bets[2:3]        # les paris déjà figés comptent


def test_price_is_judged_on_pinnacle_not_on_our_model():
    ev = game()
    # Pinnacle : 50 % ; Betclic paie 2,02 (juste prix 2,00), Winamax 1,90 ; nos stats adorent le nul à 3,40 (Pinnacle : 27 %)
    q = trio("e", "ps3838", (1.95, 3.60, 4.20)) + trio("e", "betclic", (2.05, 3.30, 3.70)) + trio("e", "winamax", (1.90, 3.40, 3.80))
    out, info = prix.candidates(q, ev, {"e": MP(0.5)}, None, None, NOW)
    assert [(c["outcome"], c["book"], c["ref"]) for c in out] == [("HOME", "betclic", "Pinnacle")]
    c = out[0]
    assert c["ret"] >= 1 and c["min_odds"] <= c["odds"] and round(c["min_odds"] * c["prob_low"], 2) >= 0.97 and info["e"]["ref"] == "Pinnacle"
    # Pinnacle trop ancien par rapport à la cote : il faut deux bookmakers et l'accord de nos statistiques
    old = trio("e", "ps3838", (1.95, 3.60, 4.20), NOW - timedelta(hours=12))
    books = trio("e", "betclic", (2.12, 3.30, 3.50)) + trio("e", "winamax", (1.95, 3.50, 3.90))
    assert all(c["ref"] == "bookmakers" for c in prix.candidates(old + books, ev, {"e": MP(0.55)}, None, None, NOW)[0])
    assert prix.candidates(old + books, ev, {}, None, None, NOW)[0] == []
    # 5 h d'écart et un 1N2 qui a glissé : le marché a bougé entre les deux relevés, ce n'est pas un bon prix
    moved = trio("e", "ps3838", (1.95, 3.60, 4.20), NOW - timedelta(hours=5)) + trio("e", "betclic", (2.12, 3.30, 3.30))
    assert prix.candidates(moved, ev, {"e": MP(0.55)}, None, None, NOW)[0] == []
    still = trio("e", "ps3838", (1.95, 3.60, 4.20), NOW - timedelta(hours=5)) + trio("e", "betclic", (2.02, 3.70, 4.10))
    assert [c["outcome"] for c in prix.candidates(still, ev, {}, None, None, NOW)[0]] == ["HOME"]
    # cote trop belle (pari mal reconnu) ou trop grosse : jamais dans la liste
    assert not [c for c in prix.candidates(trio("e", "ps3838", (1.95, 3.60, 4.20)) + trio("e", "betclic", (2.60, 3.60, 4.60)), ev, {}, None, None, NOW)[0]
                if c["odds"] > prix.MAX_ODDS or c["ret"] > prix.TOO_GOOD]


def test_daily_list_is_frozen_at_nine_then_only_great_prices_are_added(tmp_path, monkeypatch):
    monkeypatch.setattr(prix, "NEAR_MIN", 0), monkeypatch.setattr(prix, "NEAR_MAX", 0)      # la liste seule ; « Les plus intéressants » a ses tests
    con, ev = base(tmp_path), {**game("a"), **game("b", 11), **game("c", 12)}
    pin = lambda e, at=NOW: trio(e, "ps3838", (1.95, 3.60, 4.20), at)
    q = pin("a") + trio("a", "betclic", (2.02, 3.2, 3.6)) + pin("b") + trio("b", "betclic", (1.80, 3.2, 3.6))
    early = NOW - timedelta(minutes=30)
    L, st = prix.daily(con, ev, q, {}, None, None, [], early)
    assert L == [] and not st["ouverte"] and st["heure"] == "09:00" and st["matchs"] == 3                 # 8 h 40 : pas encore de liste
    L, st = prix.daily(con, ev, q, {}, None, None, [], NOW)
    assert [(x["event"], x["odds"], x["added"]) for x in L] == [("a", 2.02, "liste")] and st["ouverte"]
    # 12 h : la cote de « a » baisse (reste figée à 2,02), « b » passe à 1,95 (bon prix, pas assez pour un ajout), « c » a enfin des cotes
    t = NOW + timedelta(hours=3)
    q = pin("a", t) + trio("a", "betclic", (1.85, 3.2, 3.6), t) + pin("b", t) + trio("b", "betclic", (1.95, 3.2, 3.6), t) + pin("c", t) + trio("c", "betclic", (2.0, 3.2, 3.6), t)
    L, st = prix.daily(con, ev, q, {}, None, None, [], t)
    assert {x["event"]: (x["odds"], x["low_now"]) for x in L} == {"a": (2.02, 1.85), "c": (2.0, None)}
    # 15 h : « b » paie plus que le juste prix : il s'ajoute
    t = NOW + timedelta(hours=6)
    q = pin("b", t) + trio("b", "betclic", (2.10, 3.2, 3.6), t)
    L, st = prix.daily(con, ev, q, {}, None, None, [], t)
    assert {x["event"]: x["added"] for x in L} == {"a": "liste", "c": "liste", "b": "ajout"} and st["ajouts"] == 1
    # après le coup d'envoi, le pari reste dans la liste ; le lendemain, nouvelle liste
    ev2 = {k: e for k, e in ev.items() if k != "a"}
    L, _ = prix.daily(con, ev2, [], {}, None, None, [], NOW + timedelta(hours=10, minutes=30))
    assert len(L) == 3 and [x["started"] for x in L if x["event"] == "a"] == [True]
    L, st = prix.daily(con, game("z", 30), [], {}, None, None, [], NOW + timedelta(hours=20))
    assert L == [] and st["matchs"] == 1 and not st["ouverte"]


def test_first_day_keeps_what_was_already_shown(tmp_path):
    con, ev = base(tmp_path), game("a")
    con.execute("INSERT INTO c_top(day, event, label, of, match, league, start, book, odds, prob, value, value_low, solid, market, period, line, outcome, type, seen_at)"
                " VALUES('2026-12-21','a','Résultat : 1','team','a1 – a2','soccer_epl',?,'betclic',2.4,0.5,0.2,0.1,1,'MATCH_RESULT','FULL_TIME','','HOME','résultat · match','x')",
                (ev["a"]["start"].isoformat(),)) if con.executescript(stats_track.TOP_SCHEMA) else None
    q = trio("a", "ps3838", (1.95, 3.60, 4.20)) + trio("a", "betclic", (2.0, 3.2, 3.6))
    L, _ = prix.daily(con, ev, q, {}, None, None, [], NOW)
    assert [(x["odds"], x["added"]) for x in L] == [(2.4, "avant")] and L[0]["book_name"] == "Betclic"


def test_learned_weight_counts_matches_not_bets(tmp_path):
    """83 matchs et des milliers de paris liés avaient porté le poids du modèle à 0,5 : il se compte maintenant en matchs."""
    from valuebet.oddsmaker import tracker
    con = db.connect(str(tmp_path / "w.db"))
    con.executescript(tracker.SCHEMA)
    for m in range(40):
        for i in range(50):
            won = (m + i) % 2
            con.execute("INSERT INTO om_pred(event, market, period, line, outcome, league, start, p_model, p_market, sharp, won) VALUES(?,?,?,?,?,?,?,?,?,1,?)",
                        (f"e{m}", "OVER_UNDER", "FULL_TIME", str(i), "OVER", "l", "2026-12-01T20:00:00", 0.8 if won else 0.2, 0.5, float(won)))
    t = tracker.fit(con, {"buts · match": 0.05})["types"]["buts · match"]
    assert t["n"] == 2000 and t["n_matchs"] == 40 and t["poids_optimal"] >= 0.5 and t["poids"] < 0.08


def test_morning_refresh_before_the_list(tmp_path):
    """Entre 7 h 45 et 9 h 15, les compétitions du jour sont relues, sans prendre plus de la moitié des crédits d'avant-match."""
    con, mins = base(tmp_path), {"soccer_epl": 600, "soccer_spain_la_liga": 700, "soccer_italy_serie_a": 2000}
    t = datetime(2026, 12, 21, 7, 0)                                          # 8 h à Paris
    db.kv_set(con, "c_last:ps:soccer_spain_la_liga", (t - timedelta(hours=1)).isoformat())
    assert cloud.morning(con, mins, "ps", t) == ["soccer_epl"]                  # Liga relue il y a 1 h, Serie A joue un autre jour
    assert cloud.morning(con, mins, "ps", t + timedelta(hours=2)) == [] and cloud.morning(con, mins, "ps", t - timedelta(hours=2)) == []
    assert cloud.morning_allowed(["a", "b", "c", "d"], 16, 4) and cloud.morning_allowed(["a", "b", "c", "d"], 12, 4)
    assert not cloud.morning_allowed(["a", "b", "c", "d"], 8, 4) and cloud.morning_allowed(["a"], 4, 4) and not cloud.morning_allowed([], 3, 4)


def _day(tmp_path, odds, at=NOW):
    ev = {k: v for i, e in enumerate(odds) for k, v in game(e, 10 + i / 10).items()}
    return ev, [x for e, o in odds.items() for x in trio(e, "ps3838", (1.95, 3.60, 4.20), at) + trio(e, "betclic", (o, 3.0, 3.4), at)]


def test_best_bets_of_the_day_fifteen_to_twenty_five_in_order(tmp_path):
    """26 décembre 2026 : 15 à 25 paris sous le seuil, à part, du meilleur au moins bon, jamais sous 0,90, sans toucher à la liste."""
    con = base(tmp_path)
    ev, q = _day(tmp_path, {"top": 2.02, **{f"b{i:02}": 1.91 for i in range(30)}, "nul": 1.70})
    L, st = prix.daily(con, ev, q, {}, None, None, [], NOW)
    near = [x for x in L if x["added"] == "proche"]
    assert [x["event"] for x in L if x["added"] == "liste"] == ["top"] and L[0]["event"] == "top"      # la liste garde son seuil
    assert len(near) == 25 and st["ajouts"] == 0 and all(prix.NEAR_FLOOR <= x["ret"] < prix.FLOOR and x["min_odds"] <= x["odds"] for x in near)
    # plus tard : rien ne bouge, un ajout de la liste passe toujours, et une cote montée est signalée
    t, up = NOW + timedelta(hours=3), near[0]["event"]
    free = next(e for e in ev if e.startswith("b") and e not in {x["event"] for x in near})
    q = [x for e in (free, up) for x in trio(e, "ps3838", (1.95, 3.60, 4.20), t) + trio(e, "betclic", (2.10, 3.0, 3.4), t)]
    M, st = prix.daily(con, ev, q, {}, None, None, [], t)
    assert [(x["event"], x["odds"]) for x in M if x["added"] == "proche"] == [(x["event"], x["odds"]) for x in near]
    assert [x["event"] for x in M if x["added"] == "ajout"] == [free] and {x["event"]: x["up_now"] for x in M if x["up_now"]} == {up: 2.10}
    assert prix.bilan(con)["suivis"] == 2 and prix.bilan(con, ("proche",))["suivis"] == 25


def test_best_bets_are_completed_to_fifteen_but_never_under_the_floor(tmp_path):
    ev, q = _day(tmp_path, {**{f"g{i}": 1.91 for i in range(4)}, **{f"m{i:02}": 1.80 + i / 1000 for i in range(20)}, "nul": 1.70})
    L, _ = prix.daily(base(tmp_path), ev, q, {}, None, None, [], NOW)
    assert len(L) == 15 and [x["event"][0] for x in L] == ["g"] * 4 + ["m"] * 11                 # les bons prix, puis les meilleurs suivants
    assert [x["ret"] for x in L] == sorted((x["ret"] for x in L), reverse=True) and [x["rank"] for x in L] == list(range(1, 16))
    assert min(x["ret"] for x in L) >= prix.NEAR_LOW and "m19" in {x["event"] for x in L} and "m00" not in {x["event"] for x in L}


def test_best_bets_leave_room_for_the_list(monkeypatch):
    monkeypatch.setattr(prix, "corr", lambda *a: 0.0)
    bets = [bet("OVER_UNDER", "OVER", str(k + 0.5), ret=0.95 - k / 100) for k in range(4)]
    assert len(prix.choose(bets, [], {}, 25, prix.NEAR_PER_MATCH)) == 2 and len(prix.choose(bets, [], {}, 25)) == 3


def test_no_best_bets_when_prices_are_bad(tmp_path):
    q = trio("a", "ps3838", (1.95, 3.60, 4.20)) + trio("a", "betclic", (1.70, 3.0, 3.2))
    assert prix.daily(base(tmp_path), game("a"), q, {}, None, None, [], NOW)[0] == []
