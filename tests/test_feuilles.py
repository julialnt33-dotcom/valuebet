"""Feuilles de match déduites des compteurs de matchs joués."""
from datetime import datetime, timedelta

from valuebet import cloud, db, feuilles, joueurs

T0 = datetime(2026, 12, 12, 12)
KO = T0 + timedelta(hours=8)


def scorers(up=()):
    team = lambda n, base: [{"player": {"id": base + i, "name": f"Prenom{base + i} Nomdefamille{chr(97 + i)}x{base}", "section": "Attack"}, "team": {"name": n},
                             "playedMatches": 10 + (base + i in up), "goals": 2, "assists": 1} for i in range(9)]
    return {"scorers": team("Olympique Lyonnais", 100) + team("RC Lens", 200)}


class Net:
    def __init__(self):
        self.n, self.up = 0, ()

    def get(self, url, headers=None, timeout=0):
        self.n += 1
        d = scorers(self.up)
        return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: d})()


def base(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTBALL_DATA_KEY", "k")
    con = db.connect(str(tmp_path / "f.db"))
    con.executescript(cloud.SCHEMA)
    con.execute("INSERT INTO c_events(id, league, home, away, start) VALUES('e','soccer_france_ligue_one','Lyon','Lens',?)", (KO.isoformat(),))
    return con


def test_sheet_found_only_when_both_teams_are_out(tmp_path, monkeypatch):
    con, net, no = base(tmp_path, monkeypatch), Net(), lambda s: None
    go = lambda t: feuilles.update(con, t, net, no)
    assert go(T0) == {} and net.n == 1                                       # compteurs de départ
    assert go(T0 + timedelta(hours=1)) == {} and net.n == 1                  # déjà lus, rien à faire
    assert go(KO - timedelta(minutes=90)) == {} and net.n == 1               # trop tôt pour la feuille, trop tard pour la base
    assert go(KO - timedelta(minutes=70)) == {} and net.n == 2               # pas encore sortie
    net.up = {100, 101, 102, 103, 104}
    assert go(KO - timedelta(minutes=55)) == {}                              # une seule équipe : on attend
    net.up |= {200, 201, 202, 203}
    s = go(KO - timedelta(minutes=40))["e"]
    keys = {str(p["id"]): p["keys"][0] for p in joueurs.parse_fdo(scorers(), "FL1")}
    assert keys["100"] in s["in"] and keys["203"] in s["in"] and keys["108"] in s["out"] and keys["204"] in s["out"]
    n = net.n
    assert go(KO - timedelta(minutes=25))["e"] == s and net.n == n           # connue : plus de lecture
    assert go(KO + timedelta(hours=4)) == {}


def test_no_key_no_request(tmp_path, monkeypatch):
    con, net = base(tmp_path, monkeypatch), Net()
    monkeypatch.delenv("FOOTBALL_DATA_KEY")
    assert feuilles.update(con, T0, net, lambda s: None) == {} and net.n == 0


def test_europa_league_is_read_on_match_day_only(tmp_path):
    con = db.connect(str(tmp_path / "d.db"))
    assert cloud.due(con, {"soccer_uefa_europa_league": 30 * 60, "soccer_epl": 30 * 60}, "ps") == ["soccer_epl"]
    assert cloud.due(con, {"soccer_uefa_europa_league": 6 * 60}, "ps") == ["soccer_uefa_europa_league"]
