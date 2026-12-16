"""Résultats ESPN : score à 90 minutes et mi-temps, prolongation et tirs au but exclus (16 décembre 2026)."""
from datetime import datetime

from valuebet.config import LEAGUES
from valuebet.sources import espn


def _ev(home, away, score, goals, status="STATUS_FULL_TIME", period=2, date="2026-12-15T20:00Z"):
    return {"date": date, "competitions": [{"status": {"period": period, "type": {"name": status, "completed": True}},
            "competitors": [{"homeAway": "home", "score": str(score[0]), "team": {"id": "1", "displayName": home}},
                            {"homeAway": "away", "score": str(score[1]), "team": {"id": "2", "displayName": away}}],
            "details": [{"scoringPlay": True, "shootout": so, "team": {"id": t}, "clock": {"displayValue": m}} for t, m, so in goals]}]}


def test_regulation_and_half_time_scores():
    g = {x["h"]: x for x in espn.parse({"events": [
        # 1-1 après prolongation, tirs au but : score à 90 minutes 1-1, mi-temps 1-0
        _ev("Antequera CF", "Villarreal", (1, 1), [("2", "20'", False), ("1", "61'", False), ("1", "120'", True), ("2", "120'", True)],
            "STATUS_FINAL_PEN", 5),
        # but de la prolongation : 90 minutes 1-1, pas 2-1
        _ev("Cartagena", "Sevilla", (2, 1), [("1", "45'+2'", False), ("2", "90'+4'", False), ("1", "105'", False)], "STATUS_FINAL_AET", 4),
        # liste des buts incomplète, match fini en 90 minutes : score final seul
        _ev("Zaragoza", "Barcelona", (0, 3), [("2", "10'", False)]),
        # même chose après prolongation : rien de sûr
        _ev("Europa", "Malaga", (1, 0), [], "STATUS_FINAL_AET", 4),
        {"date": "2026-12-15T18:00Z", "competitions": [{"status": {"type": {"name": "STATUS_POSTPONED", "completed": False}},
            "competitors": [{"homeAway": "home", "score": "0", "team": {"id": "1", "displayName": "A"}},
                            {"homeAway": "away", "score": "0", "team": {"id": "2", "displayName": "B"}}]}]}]})}
    assert g["Antequera CF"]["s"] == (1, 1, 0, 1)
    assert g["Cartagena"]["s"] == (1, 1, 1, 0)
    assert g["Zaragoza"]["s"] == (0, 3, None, None)
    assert g["Europa"]["s"] is None and g["Europa"]["done"]
    assert g["A"]["void"] and not g["A"]["done"] and g["A"]["s"] is None


def test_every_competition_has_a_result_source():
    """Une compétition ajoutée sans source de résultats laisserait ses paris « en attente » : interdit."""
    from valuebet.config import PREFERRED_EXTENDED
    from valuebet.learning import has_results, verifiable
    real = {lg for lg in [*LEAGUES, *PREFERRED_EXTENDED] if lg.startswith("soccer_")}    # pas la ligue fictive des tests
    assert real - set(espn.SLUGS) == {"soccer_poland_ekstraklasa"}
    assert not has_results("soccer_poland_ekstraklasa") and not verifiable("MATCH_RESULT", "FULL_TIME", "soccer_poland_ekstraklasa")
    assert verifiable("MATCH_RESULT", "FULL_TIME", "soccer_spain_copa_del_rey")


def test_day_is_new_york_day():
    assert espn.day_param(datetime(2026, 12, 16, 2, 30)) == "20261215" and espn.day_param(datetime(2026, 12, 15, 20)) == "20261215"


def test_progres_shows_no_pending_bets(tmp_path):
    """Progrès (16 décembre 2026) : un pari sans résultat n'apparaît pas tant que son match date de moins de 24 h ; au-delà,
    c'est une panne, montrée et comptée dans l'état du site."""
    from datetime import timedelta
    from valuebet import cloud, db
    con = db.connect(str(tmp_path / "p.db"))
    con.executescript(cloud.SCHEMA)
    now = datetime(2026, 12, 16, 13, 0)
    for i, (h, res) in enumerate(((5, None), (6, "gagné"), (30, None))):
        con.execute("INSERT INTO c_picks(created_at, event, match, league, start, market, label, book, odds, prob, kind, result)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (now.isoformat(), f"e{i}", "A – B", "soccer_epl", (now - timedelta(hours=h)).isoformat(),
                                                         "MATCH_RESULT", f"p{i}", "betclic", 2.0, 0.5, "tenter", res))
    L = cloud.past_bets(con, now)
    assert sorted(x["l"] for x in L) == ["p1", "p2"] and next(x for x in L if x["l"] == "p1")["r"] == 1
    assert cloud.stuck(con, now) == {"tenter": 1}
