"""Winamax lu dans les données reçues par la page d'un match (format des tables matches / bets / outcomes / odds)."""
import json
from datetime import datetime, timedelta

from valuebet import cloud, db
from valuebet.boards import EventIndex
from valuebet.sources import winamax_full as wx

NOW = datetime(2026, 12, 15, 13, 0)
START = int((NOW + timedelta(hours=7) - datetime(1970, 1, 1)).total_seconds())


def _msg(d):
    return '42["m",' + json.dumps(d) + "]"


def _match_state():
    bets = {"10": ("Résultat", ["101", "102", "103"]), "11": ("Nombre de buts", ["111", "112"]),
            "12": ("Les 2 équipes marquent", ["121", "122"]), "13": ("Score exact", ["131", "132"]),
            "14": ("Double chance", ["141", "142", "143"]), "15": ("Nombre de corners", ["151", "152"]),
            "16": ("Mi-temps / Fin de match", ["161"]), "17": ("Buteur", ["171", "172"]),
            "18": ("Résultat à la mi-temps", ["181", "182", "183"]), "19": ("Pari bizarre inconnu", ["191"])}
    labels = {"101": "Saragosse", "102": "Match nul", "103": "Barcelone", "111": "Plus de 2,5", "112": "Moins de 2,5",
              "121": "Oui", "122": "Non", "131": "0 - 2", "132": "Autre score", "141": "Saragosse ou Match nul",
              "142": "Saragosse ou Barcelone", "143": "Match nul ou Barcelone", "151": "Plus de 9,5", "152": "Moins de 9,5",
              "161": "Match nul / Barcelone", "171": "Raphinha", "172": "Pas de buteur",
              "181": "Saragosse", "182": "Match nul", "183": "Barcelone", "191": "Truc"}
    odds = {"101": 17, "102": 10, "103": 1.08, "111": 1.15, "112": 4.75, "121": 1.73, "122": 2.0, "131": 9.5, "132": 3.0,
            "141": 6.9, "142": 1.04, "143": 1.02, "151": 1.9, "152": 1.8, "161": 4.2, "171": 1.46, "172": 30,
            "181": 11, "182": 3.83, "183": 1.3, "191": 2.0}
    return {"matches": {"777": {"matchId": 777, "competitor1Name": "Real Saragosse", "competitor2Name": "FC Barcelone",
                                "matchStart": START, "sportId": 1, "tournamentId": 9, "bets": [int(b) for b in bets]}},
            "bets": {b: {"betId": int(b), "betTitle": t, "outcomes": [int(o) for o in os_], "matchId": 777} for b, (t, os_) in bets.items()},
            "outcomes": {o: {"label": l, "betId": 0} for o, l in labels.items()},
            "odds": odds, "tournaments": {"9": {"tournamentName": "Coupe du Roi"}}}


def test_parse_match_from_socket_messages():
    objs = wx.payloads("0{}40" + _msg(_match_state()))
    st = wx.merge(objs)
    assert wx.matches(st)[0]["home"] == "Real Saragosse"
    from collections import Counter
    unk = Counter()
    rows = wx.parse_match(st, "777", "Saragosse", "Barcelone", unknown=unk)
    d = {r[:4]: r[5] for r in rows}
    assert d[("MATCH_RESULT", "FULL_TIME", "", "AWAY")] == 1.08 and d[("MATCH_RESULT", "FIRST_HALF", "", "DRAW")] == 3.83
    assert d[("OVER_UNDER", "FULL_TIME", "2.5", "OVER")] == 1.15 and d[("BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "NO")] == 2.0
    assert d[("CORRECT_SCORE", "FULL_TIME", "", "s:0-2")] == 9.5 and d[("DOUBLE_CHANCE", "FULL_TIME", "", "DRAW_AWAY")] == 1.02
    assert d[("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:DRAW|AWAY")] == 4.2
    assert d[("ANYTIME_GOALSCORER", "FULL_TIME", "", "p:raphinha")] == 1.46
    assert not any("corner" in r[4].lower() for r in rows)          # non vérifiable : jamais lu
    assert unk == {"Pari bizarre inconnu": 1}                         # compté pour être corrigé


class FakeBrowser:
    def __init__(self):
        self.urls = []

    def frames(self, url, wait_s=6.0, enough=None):
        self.urls.append(url)
        if url == wx.SPORT_PAGE:
            st = _match_state()
            return [{"matches": st["matches"], "tournaments": st["tournaments"]}]
        return wx.payloads(_msg(_match_state()))


def test_fetch_winamax_full_matches_our_event_and_stores(monkeypatch, tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    idx = EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    eid = idx.resolve({"home": "Saragosse", "away": "Barcelone", "startTime": (NOW + timedelta(hours=7)).isoformat() + "+00:00"},
                      "soccer_spain_copa_del_rey")
    br = FakeBrowser()
    monkeypatch.setattr(cloud, "BROWSER", br)
    rep = cloud.fetch_winamax_full(con, idx, NOW)
    assert rep["matchs Winamax vus"] == 1 and rep["rapprochés des nôtres"] == 1 and rep["matchs lus"] == 1
    assert rep["matchs cotés (page football)"] == 0          # la page football du faux navigateur n'a pas de cotes
    assert br.urls == [wx.SPORT_PAGE, wx.match_url("777")]
    n = con.execute("SELECT COUNT(*) FROM c_quotes WHERE event=? AND book='winamax'", (eid,)).fetchone()[0]
    assert n >= 15 and rep["paris non compris"] == {"Pari bizarre inconnu": 1}
    # page football relue toutes les 30 min seulement, match relu après l'intervalle prévu
    rep = cloud.fetch_winamax_full(con, idx, NOW + timedelta(minutes=20))
    assert br.urls == [wx.SPORT_PAGE, wx.match_url("777")] and rep["matchs lus"] == 0


def test_no_browser_is_reported(monkeypatch, tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    monkeypatch.setattr(cloud, "BROWSER", None)
    assert cloud.fetch_winamax_full(con, EventIndex(), NOW) == {"état": "navigateur indisponible"}


def test_unknown_structure_is_described():
    d = wx.describe([{"foo": {"1": {"a": 1}}, "matches": {"5": {"title": "A - B", "x": [1, 2]}}}])
    assert d["messages"] == 1 and d["forme"]["matches"] == {"title": "A - B", "x": "list"}


class RefusingBrowser(FakeBrowser):
    """Page football acceptée (avec le pari principal de chaque match), pages de match refusées (403)."""
    def frames(self, url, wait_s=6.0, enough=None):
        self.urls.append(url)
        if url == wx.SPORT_PAGE:
            st = _match_state()
            st["bets"] = {"10": st["bets"]["10"]}
            st["matches"]["777"]["bets"] = [10]
            return [st]
        from valuebet.sources import direct
        raise direct.Refused("refus 403")


def test_match_pages_refused_but_sport_page_still_gives_1x2(monkeypatch, tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    con.executescript(cloud.SCHEMA)
    idx = EventIndex()
    monkeypatch.setattr(cloud, "utcnow", lambda: NOW)
    eid = idx.resolve({"home": "Saragosse", "away": "Barcelone", "startTime": (NOW + timedelta(hours=7)).isoformat() + "+00:00"},
                      "soccer_spain_copa_del_rey")
    br = RefusingBrowser()
    monkeypatch.setattr(cloud, "BROWSER", br)
    rep = cloud.fetch_winamax_full(con, idx, NOW)
    assert rep["matchs cotés (page football)"] == 1 and "refus (pages de match)" in rep
    odds = {r[0]: r[1] for r in con.execute("SELECT outcome, odds FROM c_quotes WHERE event=? AND book='winamax'", (eid,))}
    assert odds == {"HOME": 17, "DRAW": 10, "AWAY": 1.08}
    # 40 min plus tard : page football relue (cotes à jour), pages de match toujours en pause, sans nouvel essai
    rep = cloud.fetch_winamax_full(con, idx, NOW + timedelta(minutes=40))
    assert br.urls.count(wx.SPORT_PAGE) == 2 and br.urls.count(wx.match_url("777")) == 1
    assert "en pause" in rep["pages de match"] and rep["matchs cotés (page football)"] == 1
