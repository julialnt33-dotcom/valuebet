"""Liste « Les plus proches » : comparaison directe à Pinnacle, pour information."""
import json
from datetime import datetime, timedelta

from valuebet import proches
from valuebet.boards import Quote

NOW = datetime(2026, 12, 8, 16)
EV = {e: {"home": f"H{e}", "away": f"A{e}", "league": "soccer_epl", "start": NOW + timedelta(hours=h)} for e, h in (("m1", 4), ("m2", 5), ("m3", 6), ("fini", -1))}


def q(ev, book, odds, at=NOW):
    return [Quote(ev, book, "MATCH_RESULT", "FULL_TIME", "", k, f"Résultat : {k}", o, at.isoformat()) for k, o in zip(("HOME", "DRAW", "AWAY"), odds)]


def test_best_price_against_pinnacle():
    Q = q("m1", "ps3838", (2.0, 3.6, 4.0)) + q("m1", "betclic", (2.05, 3.3, 3.6)) + q("m1", "winamax", (1.9, 3.5, 3.5)) \
        + q("m2", "ps3838", (1.5, 4.5, 7.0)) + q("m2", "unibet-fr", (1.42, 4.2, 6.0)) \
        + q("m3", "ps3838", (2.0, 3.6, 4.0)) + q("m3", "betclic", (2.4, 3.3, 3.6), NOW - timedelta(hours=2)) + q("fini", "ps3838", (2, 3.6, 4)) + q("fini", "betclic", (9, 9, 9))
    r = proches.nearest(Q, EV, NOW)
    assert [c["event"] for c in r["liste"]] == ["m1", "m2"]                  # un pari par match ; m3 : relevés trop éloignés ; match commencé exclu
    top = r["liste"][0]
    assert (top["label"], top["odds"], top["book_name"], top["others"]) == ("Résultat : HOME", 2.05, "Betclic", {"Winamax": 1.9})
    assert abs(top["value"] - (2.05 * top["prob"] - 1)) < 2e-3 and r["comparés"] == 6 and r["positifs"] == sum(c["value"] > 0 for c in r["liste"])
    assert [c["value"] for c in r["liste"]] == sorted((c["value"] for c in r["liste"]), reverse=True)
    assert proches.nearest(Q, EV, NOW, {("m1", "Résultat : HOME")})["liste"][0]["label"] != "Résultat : HOME"      # déjà dans « À jouer »
    json.dumps(r)


def test_suspicious_gap_is_left_out():
    Q = q("m1", "ps3838", (2.0, 3.6, 4.0)) + q("m1", "betclic", (3.5, 3.3, 3.6))
    assert all(c["label"] != "Résultat : HOME" for c in proches.nearest(Q, EV, NOW)["liste"])
    assert proches.nearest([], EV, NOW) == {"liste": [], "comparés": 0, "positifs": 0, "joueurs": 0, "écartés": 0}


def player(ev, value, verdict, odds=3.2, name="Kylian Mbappé", low=None):
    return {"event": ev, "match": f"H{ev} – A{ev}", "league": "soccer_epl", "start": EV[ev]["start"].isoformat(), "market": "ANYTIME_GOALSCORER",
            "outcome": "p:mbappe", "label": "Buteur", "player": name, "book_name": "Winamax", "odds": odds, "fair": round(odds / (1 + value), 2),
            "prob": round((1 + value) / odds, 4), "value": value, "p_stats": 0.4, "p_cotes": 0.3, "verdict": verdict, "others": {}, "value_low": value - 0.11 if low is None else low}


def test_good_player_bets_join_the_list(tmp_path):
    Q = q("m1", "ps3838", (2.0, 3.6, 4.0)) + q("m1", "betclic", (2.05, 3.3, 3.6)) + q("m2", "ps3838", (1.5, 4.5, 7.0)) + q("m2", "unibet-fr", (1.42, 4.2, 6.0))
    P = [player("m3", 0.06, "limite"), player("m2", 0.09, "rentable", name="Erling Haaland", low=0.02), player("m1", 0.20, "cher"), player("m1", -0.02, "cher")]
    r = proches.nearest(Q, EV, NOW, players=P)
    # classés sur l'avantage prudent : Haaland (+2 % même si ses stats se trompent) passe devant, le « limite » (+6 %, mais −5 % au pire) derrière Pinnacle
    assert [(c["event"], c.get("kind")) for c in r["liste"]] == [("m2", "joueur"), ("m1", None), ("m3", "joueur")]
    assert r["liste"][0]["label"] == "Erling Haaland, buteur" and r["joueurs"] == 2 and r["comparés"] == 6
    from valuebet import db
    con = db.connect(str(tmp_path / "p.db"))
    proches.record(con, r["liste"])
    assert sorted(x["event"] for x in db.rows(con, "SELECT event FROM c_proches")) == ["m1", "m2", "m3"]     # paris joueurs gardés pour Progrès
    assert proches.settle(con, {e: (1, 0, 0, 0) for e in ("m1", "m2", "m3")}, NOW + timedelta(days=1)) == 1         # eux se règlent avec Joueurs
    json.dumps(r)


def test_five_never_contradict_the_stats_tab():
    Q = q("m1", "ps3838", (2.0, 3.6, 4.0)) + q("m1", "betclic", (2.05, 3.3, 3.6)) + q("m2", "ps3838", (1.5, 4.5, 7.0)) + q("m2", "unibet-fr", (1.46, 4.3, 6.5))
    base = [(c["event"], c["outcome"]) for c in proches.nearest(Q, EV, NOW)["liste"]]
    assert ("m1", "HOME") in base
    stats = [{"event": "m1", "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "AWAY"}]      # Stats : l'extérieur gagne
    r = proches.nearest(Q, EV, NOW, stats=stats)
    assert all(c["event"] != "m1" or c["outcome"] == "AWAY" for c in r["liste"]) and r["écartés"] >= 1
    low = lambda c: 0.30 if (c["event"], c["outcome"]) == ("m1", "HOME") else None                             # nos stats : 30 % pour une cote de 2,05
    r = proches.nearest(Q, EV, NOW, model=low)
    assert ("m1", "HOME") not in [(c["event"], c["outcome"]) for c in r["liste"]]
    ok = lambda c: 0.50 if (c["event"], c["outcome"]) == ("m1", "HOME") else None
    c = next(c for c in proches.nearest(Q, EV, NOW, model=ok)["liste"] if (c["event"], c["outcome"]) == ("m1", "HOME"))
    assert c["p_model"] == 0.5
