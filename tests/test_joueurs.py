"""Buteurs et décisifs : lecture des statistiques, chance d'un joueur, classement, résultats."""
import json
import math
from datetime import datetime, timedelta

import pytest

from valuebet import db, joueurs as J
from valuebet.boards import Quote

NOW = datetime(2026, 12, 8, 12)


def el(i, first, last, team=1, pos=3, mins=1200, starts=14, g=0, a=0, xg=0.5, xa=0.5, **k):
    return {"id": i, "first_name": first, "second_name": last, "web_name": last.split()[-1], "known_name": "", "team": team, "element_type": pos, "minutes": mins,
            "starts": starts, "goals_scored": g, "assists": a, "expected_goals": str(xg), "expected_assists": str(xa), "penalties_order": None, "status": "a",
            "chance_of_playing_next_round": None, "news": "", **k}


BOOT = {"teams": [{"id": 1, "name": "Man City"}, {"id": 2, "name": "Man Utd"}],
        "events": [{"id": 14, "deadline_time": "2026-12-05T11:00:00Z"}, {"id": 15, "deadline_time": "2026-12-12T11:00:00Z"}],
        "elements": [el(1, "Erling", "Haaland", pos=4, g=12, xg=9.8, penalties_order=1), el(2, "Josko", "Gvardiol", pos=2), el(3, "Phil", "Foden", xg=3, g=2),
                     *[el(10 + i, "Joueur", f"City{chr(97 + i) * 4}", xg=1) for i in range(8)],
                     el(30, "Bruno", "Borges Fernandes", team=2, xg=4.9, g=5, web_name="B.Fernandes"), el(31, "Bryan", "Mbeumo", team=2, pos=4, xg=5.5, g=4),
                     el(32, "Blessé", "Durand", team=2, pos=4, xg=5, status="i", chance_of_playing_next_round=0), el(33, "Rempla", "Cantonnier", team=2, starts=3, mins=400),
                     *[el(40 + i, "Joueur", f"United{chr(97 + i) * 4}", team=2, xg=1) for i in range(9)]]}


def test_names_as_bookmakers_write_them():
    assert {"b fernandes", "b borges"} <= set(J.aliases("Bruno", "Borges Fernandes", "", "B.Fernandes"))
    assert "raphinha" in J.aliases("", "Raphinha", "Raphinha")
    assert "g magalhaes" in J.aliases("Gabriel", "dos Santos Magalhães", "", "Gabriel")


def squads():
    return J.Squads(J.parse_fpl(json.loads(json.dumps(BOOT))))


def test_scoring_chance_follows_the_season_and_the_match():
    (city, utd) = squads().squads("Manchester City", "Manchester United", {"e haaland", "j gvardiol", "p foden", "b fernandes", "b mbeumo", "j unitedaaaa"})
    assert city and utd and city[0]["team"] == "Manchester City" and utd[0]["team"] == "Manchester United"          # noms proches, deux équipes distinctes
    H, G = J.find((city, utd), "e haaland")[0], J.find((city, utd), "j gvardiol")[0]
    c = J.chances(H, 2.0)
    assert 0.4 < c["ANYTIME_GOALSCORER"] < 0.75 and c["ANYTIME_GOALSCORER"] > 4 * J.chances(G, 2.0)["ANYTIME_GOALSCORER"]
    assert J.chances(H, 1.0)["ANYTIME_GOALSCORER"] < c["ANYTIME_GOALSCORER"] < c["PLAYER_TO_SCORE_OR_ASSIST"]
    assert c["PLAYER_TO_SCORE_2_PLUS"] < c["ANYTIME_GOALSCORER"] ** 1.5
    assert sum(p["sg"] * p["reg"] for p in city) == pytest.approx(1, abs=0.25)                                       # les parts font à peu près toute l'équipe
    assert J.find((city, utd), "x inconnu") is None and squads().squads("Real Madrid", "Getafe", {"e haaland"}) == ([], [])


class Imp:
    import numpy as np
    ft = np.outer([math.exp(-2) * 2 ** k / math.factorial(k) for k in range(9)], [math.exp(-1.2) * 1.2 ** k / math.factorial(k) for k in range(9)])


EV = {"e1": {"home": "Manchester City", "away": "Manchester United", "league": "soccer_epl", "start": datetime(2026, 12, 8, 20)}}


def quotes(**odds):
    out = []
    for name, o in odds.items():
        k = {"haaland": ("p:e haaland", "Erling Haaland"), "gvardiol": ("p:j gvardiol", "Josko Gvardiol"), "foden": ("p:p foden", "Phil Foden"),
             "durand": ("p:b durand", "Blessé Durand"), "cantonnier": ("p:r cantonnier", "Rempla Cantonnier"), "mbeumo": ("p:b mbeumo", "Bryan Mbeumo")}[name]
        out += [Quote("e1", b, "ANYTIME_GOALSCORER", "FULL_TIME", "", k[0], f"Buteur : {k[1]}", x, NOW.isoformat()) for b, x in zip(("betclic", "winamax", "unibet-fr"), o)]
    return out


# chances non recalées : la règle d'avant le 16 décembre 2026 (marge buteur de 18 %, nos statistiques telles quelles)
RAW = {m: {"keep": 0.82, "stats": 1.0} for m in J.MARKETS}


def test_ranking_and_verdicts():
    rest = dict(gvardiol=(8, 7.5, 7.5), foden=(4.4, 4.2, 4.2), durand=(3, 3, 3), cantonnier=(5, 5, 5), mbeumo=(2.3, 2.2, 2.2))
    q = quotes(haaland=(1.75, 1.7, 1.7), **rest)
    L = J.picks(q, EV, squads(), {"e1": Imp()}, {}, NOW, cal=RAW)
    assert {c["player"] for c in L} == {"Erling Haaland", "Josko Gvardiol", "Phil Foden", "Bryan Mbeumo"}              # ni blessé, ni remplaçant
    assert [c["rank"] for c in L] == list(range(1, len(L) + 1)) and all(c["verdict"] == "cher" for c in L)              # cotes normales : marge du bookmaker
    top = lambda **o: J.picks(quotes(**{**rest, **o}), EV, squads(), {"e1": Imp()}, {}, NOW, cal=RAW)[0]
    h = top(haaland=(2.45, 2.1, 2.1))
    assert (h["player"], h["verdict"], h["book"], h["odd_one"]) == ("Erling Haaland", "limite", "betclic", False)      # avantage qui ne résiste pas au doute
    h = top(haaland=(2.9, 2.0, 2.0))
    assert h["verdict"] == "rentable" and h["odd_one"]                                                                    # ses stats suffisent à elles seules
    m = next(c for c in J.picks(quotes(haaland=(1.75, 1.7, 1.7), **{**rest, "mbeumo": (3.2, 2.2, 2.2)}), EV, squads(), {"e1": Imp()}, {}, NOW, cal=RAW) if c["player"] == "Bryan Mbeumo")
    assert m["odd_one"] and m["verdict"] == "cher"                                                                        # cote isolée, stats trop faibles
    json.dumps(L)
    # recalées sur les résultats réels (a priori : un tiers de marge, nos stats −20 %) : l'avantage « limite » disparaît
    h = J.picks(quotes(**{**rest, "haaland": (2.45, 2.1, 2.1)}), EV, squads(), {"e1": Imp()}, {}, NOW)[0]
    assert h["player"] == "Erling Haaland" and h["verdict"] == "cher"
    assert h["p_stats"] == top(haaland=(2.45, 2.1, 2.1))["p_stats"]         # nos chances brutes restent gardées pour le recalage


def test_calibration_learns_from_settled_bets(tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    assert J.calibration(con, NOW)["ANYTIME_GOALSCORER"] == {"keep": J.KEEP_PRIOR, "stats": J.STATS_PRIOR, "n": 0}
    start = (NOW - timedelta(days=3)).isoformat()
    for i in range(200):            # 200 buteurs à la cote 4 (1/cote : 50 annoncés), nos stats à 30 % (60), 40 gagnés
        con.execute("INSERT INTO c_joueurs(event, market, outcome, odds, p_stats, start, result) VALUES(?,?,?,?,?,?,?)",
                    (f"e{i}", "ANYTIME_GOALSCORER", "p:x", 4.0, 0.30, start, 1.0 if i < 40 else 0.0))
    c = J.calibration(con, NOW)
    assert c["ANYTIME_GOALSCORER"]["n"] == 200 and c["PLAYER_TO_SCORE_2_PLUS"] == c["ANYTIME_GOALSCORER"]
    assert abs(c["ANYTIME_GOALSCORER"]["keep"] - (40 + 30 * 0.68) / (50 + 30)) < 1e-3
    assert abs(c["ANYTIME_GOALSCORER"]["stats"] - (40 + 30 * 0.80) / (60 + 30)) < 1e-3
    assert c["PLAYER_TO_ASSIST"]["n"] == 0


class Web:
    """Fausses réponses des sites, par morceau d'adresse."""
    def __init__(self, **r): self.r, self.seen = r, []
    def get(self, url, headers=None, timeout=0):
        self.seen.append((url, headers))
        body = next(v for k, v in self.r.items() if k.replace("_", "/") in url)
        return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: json.loads(json.dumps(body))})()


def _con(tmp_path):
    con = db.connect(str(tmp_path / "j.db"))
    con.executescript(J.SCHEMA)
    return con


def test_reads_without_key_then_with_key(tmp_path, monkeypatch):
    con, web = _con(tmp_path), Web(bootstrap=BOOT, scorers={"scorers": [{"player": {"id": 7, "name": "Kylian Mbappé", "position": "Offence"},
               "team": {"name": "Real Madrid CF"}, "goals": 15, "assists": 3, "penalties": 4, "playedMatches": 14}]})
    monkeypatch.delenv("FOOTBALL_DATA_KEY", raising=False)
    rep = J.refresh(con, NOW, web, lambda s: None)
    assert rep["PL"] == "24 joueurs" and "absente" in rep["football-data.org"] and len(web.seen) == 1
    monkeypatch.setenv("FOOTBALL_DATA_KEY", " cle \n")
    J.refresh(con, NOW, web, lambda s: None)
    assert len(web.seen) == 1 + len(J.FDO_COMPS) and web.seen[-1][1]["X-Auth-Token"] == "cle"
    p = db.kv_get(con, "joueurs:PD")[0]
    assert (p["g"], p["a"], p["pos"], p["pen"], p["keys"]) == (15, 3, "A", 1, ["k mbappe"])
    J.refresh(con, NOW + timedelta(hours=2), web, lambda s: None)
    assert len(web.seen) == 1 + len(J.FDO_COMPS)                                                                         # pas de relecture avant 6 à 11 h


def _bet(con, outcome, market, league, pid, start, src="fpl", match="Manchester City – Manchester United"):
    J.record(con, [{"event": "e", "match": match, "league": league, "start": start.isoformat(), "market": market, "outcome": outcome, "label": "x", "player": outcome,
                    "book": "betclic", "odds": 3.0, "prob": 0.3, "p_stats": 0.3, "p_cotes": 0.3, "value": -0.1, "src": src, "pid": pid}], NOW)


def test_premier_league_results(tmp_path):
    con, start = _con(tmp_path), datetime(2026, 12, 5, 15)
    for o, m, pid in (("p:e haaland", "ANYTIME_GOALSCORER", "1"), ("p:p foden", "PLAYER_TO_SCORE_OR_ASSIST", "3"), ("p:j gvardiol", "ANYTIME_GOALSCORER", "2"), ("p:b mbeumo", "ANYTIME_GOALSCORER", "31")):
        _bet(con, o, m, "soccer_epl", pid, start)
    live = lambda i, **s: {"id": i, "explain": [{"fixture": 134, "stats": [{"identifier": k, "value": v} for k, v in s.items()]}]}
    web = Web(bootstrap=BOOT, fixtures=[{"id": 134, "finished": True, "kickoff_time": "2026-12-05T15:00:00Z"}],
              live={"elements": [live(1, minutes=90, goals_scored=2), live(3, minutes=90, assists=1), live(2, minutes=80), live(31, minutes=0)]})
    assert J.settle(con, start + timedelta(hours=2), web) == 0 and J.settle(con, NOW, web) == 4
    assert {r["outcome"]: r["result"] for r in db.rows(con, "SELECT * FROM c_joueurs")} == {"p:e haaland": 1, "p:p foden": 1, "p:j gvardiol": 0, "p:b mbeumo": None}
    s = J.summary(con)["trop chers"]
    assert (s["réglés"], s["gagnés"], s["bénéfice_unités"]) == (3, 2, 3.0)                                                # le remplaçant non entré est remboursé


def test_other_leagues_from_season_totals(tmp_path):
    con, start = _con(tmp_path), NOW + timedelta(hours=6)
    row = lambda n, g, a, played: {"player": {"id": n, "name": n, "position": "Offence"}, "team": {"name": "Real Madrid CF"}, "goals": g, "assists": a, "penalties": 0, "playedMatches": played}
    put = lambda at, *rows: (db.kv_set(con, "joueurs:CL", J.parse_fdo({"scorers": list(rows)}, "CL")), db.kv_set(con, "joueurs_at:CL", at.isoformat()))
    put(NOW, row("Kylian Mbappé", 8, 1, 5), row("Jude Bellingham", 2, 1, 5), row("Vinicius Junior", 3, 2, 5))
    for o in ("p:k mbappe", "p:j bellingham", "p:v junior", "p:n nouveau"):
        _bet(con, o, "ANYTIME_GOALSCORER", "soccer_uefa_champs_league", "0", start, "fdo", "Arsenal – Real Madrid")
    assert J.settle(con, NOW) == 0                                                                                       # compteurs notés avant le match
    put(start + timedelta(hours=13), row("Kylian Mbappé", 9, 1, 6), row("Jude Bellingham", 2, 2, 6), row("Vinicius Junior", 3, 2, 5))
    assert J.settle(con, start + timedelta(hours=15)) == 4
    assert {r["outcome"]: r["result"] for r in db.rows(con, "SELECT * FROM c_joueurs")} == {"p:k mbappe": 1, "p:j bellingham": 0, "p:v junior": None, "p:n nouveau": 0}


def test_match_counter_read_too_late_is_ignored(tmp_path):
    """football-data.org compte le match du soir dès l'annonce des équipes : un perdant ne doit pas passer pour un absent."""
    con, start = _con(tmp_path), NOW + timedelta(hours=1)
    row = lambda g: {"player": {"id": 1, "name": "Erling Haaland"}, "team": {"name": "Manchester City FC"}, "goals": g, "assists": None, "playedMatches": 6}
    put = lambda at, g: (db.kv_set(con, "joueurs:CL", J.parse_fdo({"scorers": [row(g)]}, "CL")), db.kv_set(con, "joueurs_at:CL", at.isoformat()))
    put(NOW, 5)
    _bet(con, "p:e haaland", "ANYTIME_GOALSCORER", "soccer_uefa_champs_league", "0", start, "fdo", "Barcelona – Manchester City")
    J.settle(con, NOW)
    put(start + timedelta(hours=13), 5)
    assert J.settle(con, start + timedelta(hours=15)) == 1 and db.rows(con, "SELECT result FROM c_joueurs")[0]["result"] == 0


def test_match_sheet_tags_and_removes_players():
    q = quotes(haaland=(1.75, 1.7, 1.7), gvardiol=(8, 7.5, 7.5), foden=(4.4, 4.2, 4.2), durand=(3, 3, 3), cantonnier=(5, 5, 5), mbeumo=(2.3, 2.2, 2.2))
    free = J.picks(q, EV, squads(), {"e1": Imp()}, {}, NOW)
    k = {c["player"]: c["outcome"][2:] for c in free}
    assert len(k) >= 2 and not any(c["starter"] for c in free)
    a, b = list(k)[:2]
    L = J.picks(q, EV, squads(), {"e1": Imp()}, {}, NOW, sheets={"e1": {"in": [k[a]], "out": [k[b]]}})
    assert next(c for c in L if c["player"] == a)["starter"] and b not in {c["player"] for c in L}
