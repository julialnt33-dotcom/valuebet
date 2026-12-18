"""Garde-fou de couverture (18 décembre 2026) : un match important annoncé par ESPN et absent de ValueBet est signalé."""
from datetime import datetime, timedelta

from valuebet import cloud, couverture, db


def _ev(h, a, t):
    return {"id": h, "date": t, "competitions": [{"status": {"type": {"name": "STATUS_SCHEDULED", "completed": False}},
            "competitors": [{"homeAway": "home", "score": "0", "team": {"id": "1", "displayName": h}},
                            {"homeAway": "away", "score": "0", "team": {"id": "2", "displayName": a}}]}]}


class Web:
    def __init__(self, by_slug):
        self.by, self.calls = by_slug, 0

    def get(self, url, params=None, timeout=0, headers=None):
        self.calls += 1
        slug = url.split("/soccer/")[1].split("/")[0]
        day = (params or {}).get("dates")
        evs = [e for e in self.by.get(slug, []) if (datetime.fromisoformat(e["date"].rstrip("Z")) - timedelta(hours=5)).strftime("%Y%m%d") == day]
        return type("R", (), {"status_code": 200, "json": lambda s: {"events": evs}})()


def test_missing_cup_is_reported_once_a_day(tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    now = datetime(2026, 12, 18, 13, 0)
    cdf = [_ev("Reims", "Rouen", "2026-12-18T17:00Z"), _ev("Nice", "Toulouse", "2026-12-18T17:00Z"), _ev("Lens", "Reipertswiller", "2026-12-20T20:00Z")]
    epl = [_ev("Arsenal", "Chelsea", "2026-12-19T15:00Z")]
    con.execute("INSERT INTO c_events(id, league, home, away, start) VALUES('x', 'soccer_epl', 'Arsenal', 'Chelsea', '2026-12-19T15:00:00')")
    web = Web({"fra.coupe_de_france": cdf, "eng.1": epl})
    gaps = couverture.check(con, now, web)
    assert list(gaps) == ["soccer_france_coupe_de_france"] and gaps["soccer_france_coupe_de_france"]["espn"] == 2
    assert db.kv_get(con, "espn_kick:soccer_france_coupe_de_france") == ["2026-12-18T17:00:00", "2026-12-20T20:00:00"]
    calls = web.calls
    assert couverture.check(con, now + timedelta(hours=1), web) == gaps and web.calls == calls      # relu toutes les 6 h
    sent = []
    import valuebet.push as push
    old, push.send = push.send, lambda con, title, body, **k: sent.append(title) or 1
    try:
        assert couverture.alert(con, gaps, now) == 1 and couverture.alert(con, gaps, now + timedelta(hours=2)) == 0
    finally:
        push.send = old
    assert sent == ["ValueBet : Coupe de France pas couverte"]
    # matchs créés : plus de trou
    for h, a in (("Reims", "Rouen"), ("Nice", "Toulouse")):
        con.execute("INSERT INTO c_events(id, league, home, away, start) VALUES(?, 'soccer_france_coupe_de_france', ?, ?, '2026-12-18T17:00:00')", (h, h, a))
    assert couverture.check(con, now, web, force=True) == {}
