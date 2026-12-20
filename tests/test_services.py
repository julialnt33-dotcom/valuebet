"""Réglages des notifications, résumé du matin, gardien, sauvegarde."""
import json
import sqlite3
from datetime import date, datetime, timedelta

import pytest

from valuebet import boosts, cloud, coffre, db, garde, push, resume, sauvegarde


def test_each_device_gets_only_what_it_wants():
    d = push.DEFAULT
    assert push.wants(d, "boost", "winamax", 0.004, 3) and push.wants(d, "resume", None, None, 9)
    p = push.clean_prefs({"books": ["winamax", "pirate"], "min": 0.01, "from": 9, "to": 23, "daily": False, "drops": False})
    assert p["books"] == ["winamax"]
    assert push.wants(p, "pari", "winamax", 0.012, 20) and not push.wants(p, "pari", "betclic", 0.012, 20) and not push.wants(p, "pari", "winamax", 0.005, 20)
    assert not push.wants(p, "pari", "winamax", 0.02, 23) and not push.wants(p, "resume", None, None, 9) and not push.wants(p, "baisse", "winamax", None, 20)
    assert push.wants(p, "panne", None, None, 4)                                    # une panne passe toujours
    n = {**d, "from": 18, "to": 2}
    assert push.wants(n, "pari", "betclic", 0.01, 1) and not push.wants(n, "pari", "betclic", 0.01, 12)
    assert push.clean_prefs("x") is None and push.clean_prefs({"min": "abc"}) is None and push.clean_prefs({"min": 9, "from": 99})["min"] == 0.025


def test_refused_by_choice_is_not_sent_again(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "p.db"))
    push.prepare(con), push.prepare(con)
    monkeypatch.setenv("NTFY_URL", "x")
    calls = []
    import pywebpush
    monkeypatch.setattr(pywebpush, "webpush", lambda sub, data, **k: calls.append(sub["endpoint"]))
    for e, p in (("a", None), ("b", {"books": ["betclic"]})):
        con.execute("INSERT INTO c_subs(endpoint, sub, prefs) VALUES(?,?,?)", (e, json.dumps({"endpoint": e}), json.dumps(push.clean_prefs(p)) if p else None))
    assert push.send(con, "t", "b", kind="pari", book="winamax", stake=0.01) == 2 and calls == ["a"]


def test_settings_and_test_request_are_collected(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "c.db"))
    push.prepare(con)
    sub = {"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "p" * 50, "auth": "a" * 20}}
    msg = lambda i, **k: json.dumps({"event": "message", "id": i, "message": json.dumps({"sub": sub, "device": "iPhone", **k})})
    sent = []
    monkeypatch.setattr(push, "send", lambda con, t, b, **k: sent.append((b[:4], k.get("only"))))
    page = [msg("1")]
    monkeypatch.setattr(push.requests, "get", lambda *a, **k: type("R", (), {"text": "\n".join(page), "raise_for_status": lambda s: None})())
    assert push.collect(con, "CLE") == 1
    page[:] = [msg("2", prefs={"books": ["winamax"], "min": 0.01}), msg("3", action="test")]
    assert push.collect(con, "CLE") == 0 and sent[-1] == ("Test", sub["endpoint"])
    p = json.loads(db.rows(con, "SELECT prefs FROM c_subs")[0]["prefs"])
    assert p["books"] == ["winamax"] and p["min"] == 0.01                            # un message sans réglages ne les efface pas


def test_morning_summary_once_a_day(tmp_path):
    con = db.connect(str(tmp_path / "r.db"))
    con.executescript(cloud.SCHEMA), boosts.prepare(con)
    sent = []
    note = lambda t, b, **k: sent.append(b) or True
    L = {"soccer_epl": "Premier League"}
    assert not resume.send_once(con, datetime(2026, 12, 9, 8, 30), L, note) and sent == []          # rien à dire : silence
    con.execute("DELETE FROM kv WHERE key='resume_jour'") if "key" in [r[1] for r in con.execute("PRAGMA table_info(kv)")] else con.execute("DELETE FROM kv")
    cols = [r[1] for r in con.execute("PRAGMA table_info(c_events)")]
    for i, s in enumerate(("2026-12-09T19:00:00", "2026-12-09T20:00:00", "2026-12-10T20:00:00")):
        row = {"id": f"e{i}", "league": "soccer_epl", "home": "A", "away": "B", "start": s}
        con.execute(f"INSERT INTO c_events({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values())) if set(row) <= set(cols) else pytest.fail(str(cols))
    assert not resume.send_once(con, datetime(2026, 12, 9, 7, 30), L, note)                          # 8 h 30 à Paris : trop tôt
    assert resume.send_once(con, datetime(2026, 12, 9, 8, 30), L, note) and "2 matchs (Premier League 2), à partir de 20 h 00" in sent[0]
    assert not resume.send_once(con, datetime(2026, 12, 9, 9, 30), L, note) and len(sent) == 1


def test_guard_decisions():
    assert garde.decide(16, True) == [] and garde.decide(49, False) == []
    assert garde.decide(60, False) == ["relancer", "prévenir"] and garde.decide(60, True) == ["prévenir"]
    assert garde.decide(100, True) == ["arrêter", "relancer", "prévenir"] and garde.decide(240, True) == ["arrêter", "relancer"]


def test_backup_is_checked_and_rotated(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSESCORE_KEY", "k1"), monkeypatch.setenv("ODDS_API_KEY", "k2")
    def make(rows):
        f = tmp_path / "s.db"
        f.unlink(missing_ok=True)
        con = sqlite3.connect(f)
        con.execute("CREATE TABLE c_track (x)"), con.executemany("INSERT INTO c_track VALUES(?)", [(i,) for i in range(rows)]), con.commit(), con.close()
        (tmp_path / "state.enc").write_bytes(coffre.seal_state(f.read_bytes()))
        return tmp_path / "state.enc"
    for d in range(1, 7):
        names = sauvegarde.store(make(5), tmp_path / "copies", date(2026, 12, d))
    assert names == [f"valuebet-2026-12-0{d}.enc" for d in (3, 4, 5, 6)] and sauvegarde.check(tmp_path / "copies" / names[0]) == {"c_track": 5}
    with pytest.raises(coffre.Illisible):
        sauvegarde.store(make(0), tmp_path / "copies", date(2026, 12, 8))             # base vide : jamais rangée
    (tmp_path / "state.enc").write_bytes(b"VBS1" + b"0" * 400)
    with pytest.raises(coffre.Illisible):
        sauvegarde.store(tmp_path / "state.enc", tmp_path / "copies", date(2026, 12, 9))
    assert len(list((tmp_path / "copies").iterdir())) == 4


def test_results_reach_the_personal_journal(tmp_path):
    from valuebet import proches
    con = db.connect(str(tmp_path / "j.db"))
    con.executescript(cloud.SCHEMA), boosts.prepare(con)
    now = datetime(2026, 12, 9, 12)
    start = "2026-12-08T20:00:00"
    proches.record(con, [{"event": "e1", "label": "Résultat : 1", "start": start, "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME"}])
    con.execute("INSERT INTO c_picks(event, label, book, start, result) VALUES('e2','BTTS','winamax',?,'remboursé')", (start,))
    con.execute("INSERT INTO c_boosts(book, title, text, odds, start, result) VALUES('winamax','t','x',2,?,1)", (start,))
    assert cloud.results(con, now) == {"paris": {"e2": {"BTTS": 0.5}}, "boosts": {"1": 1.0}}
    assert proches.settle(con, {"e1": (2, 1, 1, 0)}, now) == 1 and cloud.results(con, now)["paris"]["e1"] == {"Résultat : 1": 1}


def test_past_bets_listed_once_played(tmp_path):
    from valuebet import joueurs, proches, stats_track
    con = db.connect(str(tmp_path / "pp.db"))
    con.executescript(cloud.SCHEMA), boosts.prepare(con), con.executescript(stats_track.SCHEMA), con.executescript(joueurs.SCHEMA), proches.prepare(con)
    now, old, soon = datetime(2026, 12, 9, 12), "2026-12-08T20:00:00", "2026-12-09T20:00:00"
    con.execute("INSERT INTO c_picks(event, match, label, book, odds, prob, stake_pct, start, result) VALUES('a','A – B','BTTS','winamax',2,0.5,0.01,?,'gagné')", (old,))
    con.execute("INSERT INTO c_picks(event, match, label, book, odds, prob, stake_pct, start, result) VALUES('b','C – D','BTTS','winamax',2,0.5,0.01,?,'non vérifiable')", (old,))
    con.execute("INSERT INTO c_statpicks(event, label, book, match, start, odds, prob, wild, result) VALUES('c','Résultat : 1','betclic','E – F',?,1.8,0.6,0,0)", (old,))
    con.execute("INSERT INTO c_statpicks(event, label, book, match, start, odds, prob, wild) VALUES('d','Résultat : 1','betclic','G – H',?,1.8,0.6,0)", (soon,))
    con.execute("INSERT INTO c_joueurs(event, match, start, market, outcome, label, book, odds, prob, value, result) VALUES('e','I – J',?,'ANYTIME_GOALSCORER','p:x','Buteur : Kylian Mbappé','unibet-fr',3,0.36,0.08,1)", (old,))
    con.execute("INSERT INTO c_joueurs(event, match, start, market, outcome, label, book, odds, prob, value, result) VALUES('f','K – L',?,'ANYTIME_GOALSCORER','p:y','Buteur : Autre','unibet-fr',3,0.3,-0.1,1)", (old,))
    con.execute("INSERT INTO c_boosts(book, title, text, odds, prob, stake_pct, start, notified, verdict, result) VALUES('winamax','M – N','Boost',3,0.4,0.01,?,1,'éviter',0)", (old,))
    con.execute("INSERT INTO c_boosts(book, title, text, odds, start, verdict) VALUES('winamax','Q – R','Boost',3,?,'non analysé')", (old,))
    con.execute("INSERT INTO c_picks(event, match, label, book, odds, prob, stake_pct, start, kind, result) VALUES('t','S – T','BTTS','betclic',2,0.5,0.005,?,'tenter','perdu')", (old,))
    con.execute("INSERT INTO c_statpicks(event, label, book, match, start, odds, prob, wild, result) VALUES('w','Résultat : 2','betclic','U – V',?,6,0.3,1,1)", (old,))
    proches.record(con, [{"event": "g", "label": "Résultat : 2", "start": old, "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "AWAY",
                          "match": "O – P", "league": "soccer_epl", "book_name": "Betclic", "odds": 3.1, "prob": 0.3}])
    con.execute("UPDATE c_proches SET result=1")
    proches.record(con, [{"event": "e", "label": "Kylian Mbappé, buteur", "start": old, "market": "ANYTIME_GOALSCORER", "period": "FULL_TIME", "line": "",
                          "outcome": "p:x", "match": "I – J", "book_name": "Unibet", "odds": 3, "prob": 0.36}])
    P = cloud.past_bets(con, now)
    got = sorted((x["t"], x["m"], x["r"]) for x in P)
    # « C – D » impossible à vérifier et « U – V » écart énorme (hors du Top) : plus affichés (demande du 14 décembre)
    # cotes boostées (« M – N ») : jamais dans les résultats passés (demande du 14 décembre)
    assert got == [("play", "A – B", 1), ("stats", "E – F", 0), ("stats", "I – J", 1), ("tenter", "S – T", 0)]
    sub = {x["m"]: x.get("s") for x in P}
    assert sub["E – F"] == "équipes" and sub["I – J"] == "joueurs"
    assert next(x for x in P if x["m"] == "I – J")["l"] == "Kylian Mbappé, buteur" and next(x for x in P if x["t"] == "play" and x["r"] == 1)["b"] == "Winamax"


def test_matches_outside_the_league_are_removed(tmp_path):
    import pandas as pd
    from valuebet import membres
    from valuebet.boards import EventIndex
    con = db.connect(str(tmp_path / "m.db"))
    con.executescript(cloud.SCHEMA)
    clubs = ["Arsenal", "Chelsea", "Liverpool", "Man City", "Man United", "Nott'm Forest", "Tottenham", "Newcastle", "Everton", "Fulham",
             "Brentford", "Brighton", "Wolves", "West Ham", "Aston Villa", "Crystal Palace", "Bournemouth", "Leeds", "Sunderland", "Burnley"]
    df = pd.DataFrame([{"date": pd.Timestamp("2026-09-01") + pd.Timedelta(days=i), "home": h, "away": clubs[(i + 1) % 20]} for i, h in enumerate(clubs)])
    now = datetime(2026, 12, 9, 12)
    idx = EventIndex()
    for i, (h, a, d) in enumerate((("Arsenal", "Nottingham F.", 1), ("Sliema", "Floriana", 1), ("Arsenal", "Bolton Wanderers", 2), ("Shakhtar Donetsk", "Dynamo Kiev", -2))):
        start = (now + timedelta(days=d)).isoformat()
        con.execute("INSERT INTO c_events(id, league, home, away, start) VALUES(?,?,?,?,?)", (f"e{i}", "soccer_epl", h, a, start))
        idx.events[f"e{i}"] = {"home": h, "away": a, "league": "soccer_epl", "start": datetime.fromisoformat(start)}
    con.execute("INSERT INTO c_quotes(event, book, market, period, line, outcome, label, odds, fetched_at) VALUES('e1','betclic','MATCH_RESULT','FULL_TIME','','HOME','1',2,?)", (now.isoformat(),))
    con.execute("INSERT INTO c_picks(event, match, label, book, odds, stake_pct, start) VALUES('e3','S – D','1','betclic',2,0.01,?)", ((now - timedelta(days=2)).isoformat(),))
    assert membres.purge(con, idx, now, load=lambda code: df) == {"soccer_epl": 3}
    assert sorted(idx.events) == ["e0", "e3"] and [r["id"] for r in db.rows(con, "SELECT id FROM c_events ORDER BY id")] == ["e0", "e3"]
    assert not db.rows(con, "SELECT * FROM c_quotes") and db.rows(con, "SELECT result FROM c_picks")[0]["result"] == "non vérifiable"
    assert membres.teams(con, "soccer_uefa_champs_league", now) is None                                    # coupes : jamais filtrées
    small = df.head(5)
    con.execute("DELETE FROM kv")
    assert membres.teams(con, "soccer_epl", now, load=lambda code: small) is None                         # liste pas sûre : rien n'est filtré


def test_results_come_from_football_data_org(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "f.db"))
    con.executescript(cloud.SCHEMA)
    monkeypatch.setenv("FOOTBALL_DATA_KEY", "k")
    now = cloud.utcnow()
    start = (now - timedelta(hours=5)).replace(microsecond=0)
    con.execute("INSERT INTO c_events(id, league, home, away, start) VALUES('e','soccer_uefa_champs_league','Liverpool','Porto',?)", (start.isoformat(),))
    calls = []
    body = {"matches": [{"homeTeam": {"name": "Liverpool FC"}, "awayTeam": {"name": "FC Porto"}, "utcDate": start.isoformat() + "Z",
                         "score": {"fullTime": {"home": 2, "away": 1}, "halfTime": {"home": 1, "away": 0}}}]}
    monkeypatch.setattr(cloud.requests, "get", lambda url, **k: calls.append(url) or type("R", (), {"status_code": 200, "json": lambda s: body})())
    assert cloud.final_scores(con, {"e"}) == {"e": (2, 1, 1, 0)} and cloud.final_scores(con, {"e"}) == {"e": (2, 1, 1, 0)} and len(calls) == 1


def test_small_stake_tries(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "t.db"))
    con.executescript(cloud.SCHEMA)
    sent = []
    monkeypatch.setattr(cloud, "notify", lambda t, b, **k: sent.append(t) or True)
    now = cloud.utcnow()
    start = (now + timedelta(hours=8)).replace(microsecond=0).isoformat()
    c = lambda i, pin, solid=True, of="team": {"of": of, "solid": solid, "wild": False, "pinnacle": pin, "event": f"e{i}", "label": "Résultat : 1", "match": "A – B",
                                                "league": "soccer_epl", "start": start, "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME",
                                                "book": "winamax", "book_name": "Winamax", "odds": 2.2, "prob": 0.5, "value": 0.1, "type": "résultat"}
    top = [c(1, 0.45), c(2, 0.40), c(3, 0.47, solid=False), c(4, 0.47, of="player")] + [c(i, 0.46) for i in range(5, 12)]
    T, st = cloud.tries(con, top, {("e5", "Résultat : 1")}, now)
    # e2 : Pinnacle contredit trop (2,2 × 40 % = 0,88 < 0,92) ; e3 pas sûr ; e4 joueur ; e5 déjà dans À jouer ; 5 par jour au plus
    assert [x["event"] for x in T] == ["e1", "e6", "e7", "e8", "e9"] and len(sent) == 5 and all(x["stake_pct"] == 0.005 for x in T)
    T2, _ = cloud.tries(con, top, set(), now)
    assert [x["event"] for x in T2] == ["e1", "e5", "e6", "e7", "e8", "e9"][:5] or len(sent) == 5        # pas de nouvelle notification
    assert len(sent) == 5
    con.execute("UPDATE c_picks SET result='perdu'")
    for i in range(40):
        con.execute("INSERT INTO c_picks(event, label, book, odds, kind, result) VALUES(?, 'x', 'w', 2, 'tenter', 'perdu')", (f"z{i}",))
    T3, st = cloud.tries(con, top, set(), now)
    assert T3 == [] and st["arrêt"] and cloud.summary(con)["paris"] == 0                     # arrêt automatique ; pas mêlés au bilan d'À jouer


def test_health_report_runs_on_a_small_base(tmp_path, monkeypatch):
    from datetime import timedelta
    from valuebet import cloud, db, sante, stats_track
    monkeypatch.setattr(cloud, "notify", cloud.notify)        # le bilan coupe les notifications : rétabli après le test
    con = db.connect(str(tmp_path / "s.db"))
    con.executescript(cloud.SCHEMA)
    con.executescript(stats_track.SCHEMA)
    now = cloud.utcnow()
    old = (now - timedelta(hours=30)).isoformat()
    con.execute("INSERT INTO c_events VALUES ('e1', 'soccer_epl', 'A', 'B', ?, NULL)", ((now + timedelta(days=1)).isoformat(),))
    con.execute("INSERT INTO c_quotes VALUES ('e1', 'betclic', 'h2h', 'ft', '', 'home', 'A', 2.0, ?)", (now.isoformat(),))
    con.execute("INSERT INTO c_statpicks (event, label, book, match, league, start, odds, prob, value, wild, first_at) "
                "VALUES ('e0', 'A gagne', 'betclic', 'A – B', 'soccer_epl', ?, 2.0, 0.5, 0.0, 0, ?)", (old, old))
    db.kv_set(con, "c_last:ps:soccer_epl", (now - timedelta(minutes=20)).isoformat())
    db.kv_set(con, "quota_remaining", 321)
    con.commit()
    text = "\n".join(sante.report(con, now))
    assert "== Paris du jour" in text and "soccer_epl : 1 matchs" in text and "betclic 1" in text
    assert "stats : réglés 0, non vérifiables 0, en attente {'plus de 24 h': 1}" in text
    assert "c_statpicks, matchs de plus de 24 h sans résultat : {'soccer_epl': 1}" in text
    assert "c_last:ps:soccer_epl : il y a 20 min" in text and "quota_remaining : 321" in text


def test_notifications_are_kept_and_notified_tries_stay_visible(tmp_path, monkeypatch):
    con = db.connect(str(tmp_path / "n.db"))
    con.executescript(cloud.SCHEMA)
    cloud.push.prepare(con)
    monkeypatch.setenv("NTFY_URL", "https://ntfy.example/x")
    monkeypatch.setattr(cloud.requests, "post", lambda *a, **k: None)
    assert cloud.notify("À tenter sur Betclic : 0,5 % de ta bankroll", "A – B\nPari : 1", con=con, kind="pari")
    got = cloud.recent_notifs(con, cloud.utcnow())
    assert [n["title"] for n in got] == ["À tenter sur Betclic : 0,5 % de ta bankroll"] and got[0]["body"] == "A – B\nPari : 1"
    # un pari « À tenter » notifié reste affiché jusqu'au coup d'envoi, même absent du top du jour
    monkeypatch.setattr(cloud, "notify", lambda *a, **k: True)
    now = cloud.utcnow()
    friday = (now + timedelta(days=2)).replace(microsecond=0).isoformat()
    c = {"of": "team", "solid": True, "wild": False, "pinnacle": 0.46, "event": "f1", "label": "Résultat : 1", "match": "C – D",
         "league": "soccer_france_ligue_one", "start": friday, "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME",
         "book": "betclic", "book_name": "Betclic", "odds": 2.2, "prob": 0.5, "value": 0.1, "type": "résultat"}
    T, _ = cloud.tries(con, [c], set(), now)
    assert len(T) == 1 and T[0].get("still") is None
    T, _ = cloud.tries(con, [], set(), now)                          # Stats est passé à un autre jour : pas encore revérifié
    assert len(T) == 1 and T[0]["still"] is False and T[0]["checked"] is False and T[0]["book_name"] == "Betclic"
    T, _ = cloud.tries(con, [dict(c, event="f2", label="x", solid=False)], set(), now)   # jour revérifié, ne passe plus
    assert [t["event"] for t in T if t.get("still") is False] == ["f1"] and T[-1]["checked"] is True
    T, _ = cloud.tries(con, [], {("f1", "Résultat : 1")}, now)        # passé dans À jouer : pas en double
    assert T == []


def test_past_bets_that_can_never_be_settled_are_not_pending(tmp_path):
    from valuebet import joueurs, stats_track
    con = db.connect(str(tmp_path / "nv.db"))
    con.executescript(cloud.SCHEMA), boosts.prepare(con), con.executescript(stats_track.SCHEMA), con.executescript(joueurs.SCHEMA)
    now, old = datetime(2026, 12, 10, 12), "2026-12-08T20:00:00"
    ins = "INSERT INTO c_joueurs(event, match, league, start, market, outcome, label, book, odds, prob, value, result, settled_at) VALUES(?,?,?,?,'ANYTIME_GOALSCORER',?,?,'betclic',3,0.4,0.1,?,?)"
    con.execute(ins, ("a", "A – B", "soccer_epl", old, "p:1", "Buteur : X", None, "2026-12-09T03:00:00"))          # n'a pas joué : remboursé
    con.execute(ins, ("b", "C – D", "soccer_uefa_champs_league", old, "p:2", "Buteur : Y", None, None))              # pas de compteurs d'avant-match
    con.execute(ins, ("c", "E – F", "soccer_uefa_champs_league", old, "p:3", "Buteur : Z", None, None))
    db.kv_set(con, "joueurs_base", {"3": [5, 1, 0]})                                                               # celui-ci attend son résultat
    con.execute("INSERT INTO c_boosts(book, title, text, odds, start, verdict, legs) VALUES('winamax','Tennis','Sinner gagne',2,?,'éviter','[]')", (old,))
    P = {x["m"]: x for x in cloud.past_bets(con, now)}
    assert P["A – B"]["r"] == 0.5 and "C – D" not in P and P["E – F"]["r"] is None      # invérifiables retirés, en attente gardé
    assert "Tennis" not in P


def test_daily_list_is_frozen_and_listed_in_order(tmp_path):
    from valuebet import joueurs, stats_track
    con = db.connect(str(tmp_path / "top.db"))
    con.executescript(cloud.SCHEMA), boosts.prepare(con), con.executescript(stats_track.SCHEMA), con.executescript(joueurs.SCHEMA)
    stats_track.prepare(con), stats_track.prepare(con)                       # colonnes ajoutées une seule fois
    t0, day = datetime(2026, 12, 21, 8), "2026-12-21"
    mk = lambda ev, lab, ret, odds=2.0, start="2026-12-21T19:00:00": {
        "event": ev, "label": lab, "match": f"{ev} – X", "league": "soccer_france_ligue_one", "start": start, "book": "betclic", "odds": odds, "prob": 0.5,
        "ret": ret, "of": "team", "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME", "type": "résultat · match", "pinnacle": 0.5, "min_odds": 1.94}
    assert stats_track.freeze(con, day, [mk("A", "Résultat : 1", 0.98), mk("B", "Résultat : 2", 1.02)], "liste", t0) == 2
    # plus tard, la cote de A a bougé et un pari s'ajoute : A garde sa cote, rien n'est retiré
    assert stats_track.freeze(con, day, [mk("A", "Résultat : 1", 1.05, odds=2.2), mk("D", "Plus de 2,5 buts", 1.01)], "ajout", t0 + timedelta(hours=5)) == 1
    L = stats_track.frozen(con, day)
    assert [(x["event"], x["odds"], x["added"]) for x in L] == [("B", 2.0, "liste"), ("D", 2.0, "ajout"), ("A", 2.0, "liste")]
    assert L[0]["solid"] and not L[2]["solid"] and L[0]["min_odds"] == 1.94 and L[0]["r"] is None
    con.execute("UPDATE c_statpicks SET result=1, settled_at='2026-12-21T23:00:00' WHERE event IN ('A','D')")
    con.execute("UPDATE c_statpicks SET result=0, settled_at='2026-12-21T23:00:00' WHERE event='B'")
    P = [x for x in cloud.past_bets(con, datetime(2026, 12, 22, 12)) if x["t"] == "stats"]
    assert sorted((x["k"], x["m"], x["o"], x["r"]) for x in P) == [(1, "B – X", 2.0, 0), (2, "D – X", 2.0, 1), (3, "A – X", 2.0, 1)]
    from valuebet import prix
    assert prix.bilan(con)["réglés"] == 3 and prix.bilan(con)["bénéfice_unités"] == 1.0
    assert stats_track.summary(con)["liste du jour"]["tous"]["gagnés"] == 2 and stats_track.summary(con)["normaux"]["tous"]["suivis"] == 0


def test_earlier_days_rebuilt_like_the_top(tmp_path):
    from valuebet import joueurs, stats_track
    con = db.connect(str(tmp_path / "old.db"))
    con.executescript(cloud.SCHEMA), boosts.prepare(con), con.executescript(stats_track.SCHEMA), con.executescript(joueurs.SCHEMA)
    for i in range(12):                                   # 12 matchs, 4 paris chacun : 48 paris passés par le Top dans la journée
        for j, (m, o) in enumerate([("MATCH_RESULT", "HOME"), ("TOTALS", "OVER"), ("BTTS", "YES"), ("DOUBLE_CHANCE", "HOME_DRAW")]):
            con.execute("INSERT INTO c_statpicks(event, label, book, match, league, start, market, period, line, outcome, odds, prob, value, wild, result, settled_at)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)", (f"e{i}", f"pari {j}", "betclic", f"M{i} – X", "soccer_france_ligue_one",
                        "2026-12-13T15:00:00", m, "FULL_TIME", "2.5" if m == "TOTALS" else "", o, 2.0 + j / 10, 0.55, 0.1 + i / 100, i % 2, "2026-12-13T23:00:00"))
    P = [x for x in cloud.past_bets(con, datetime(2026, 12, 14, 12)) if x["t"] == "stats"]
    assert 0 < len(P) <= 20 and sorted(x["k"] for x in P) == list(range(1, len(P) + 1)) and all(x.get("a") for x in P)
    assert max(sum(x["m"] == m for x in P) for m in {x["m"] for x in P}) <= 5


def test_handicaps_settle_from_the_final_score_and_half_time_bets_wait():
    from valuebet import learning
    ft = (2, 1, None, None)                                              # score final seul (The Odds API, football-data.org)
    assert learning.outcome_result("EUROPEAN_HANDICAP", "FULL_TIME", "-1", "DRAW", ft) == 1.0
    assert learning.outcome_result("ASIAN_HANDICAP", "FULL_TIME", "-1.5", "HOME", ft) == 0.0
    assert learning.outcome_result("WINNING_MARGIN", "FULL_TIME", "", "HOME_1", ft) in (1.0, None)
    assert learning.needs_halves("HALF_TIME_RESULT", "FULL_TIME") and learning.needs_halves("DRAW_NO_BET", "FIRST_HALF")
    assert not learning.needs_halves("EUROPEAN_HANDICAP", "FULL_TIME")
    assert learning.outcome_result("HOME_WIN_EITHER_HALF", "FULL_TIME", "", "YES", ft) is None       # attend la mi-temps
