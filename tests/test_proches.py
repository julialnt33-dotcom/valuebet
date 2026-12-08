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
    assert proches.nearest([], EV, NOW) == {"liste": [], "comparés": 0, "positifs": 0}
