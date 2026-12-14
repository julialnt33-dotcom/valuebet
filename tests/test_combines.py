"""Combinés du jour : sélections sûres chez un même bookmaker, une par match, classées sur la croissance de la bankroll."""
import json
from datetime import datetime, timedelta

from valuebet import cloud, combines, db, implied

NOW = datetime(2026, 12, 14, 10)


def leg(ev, book="betclic", odds=2.0, p=0.56, low=0.54, solid=True, label="Résultat : 1", pin=None, h=18):
    return {"event": ev, "match": f"{ev} – X", "league": "soccer_france_ligue_one", "start": (NOW + timedelta(hours=h)).isoformat(),
            "label": label, "market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME", "odds": odds, "prob": p,
            "prob_low": low, "pinnacle": pin, "type": "résultat", "model": "OddsMaker", "book": book, "solid": solid, "wild": False,
            "score": combines.growth(low, odds)[0]}


def test_combos_use_only_sure_bets_one_per_match_at_one_bookmaker():
    cands = [leg("A"), leg("B", odds=2.1), leg("C", odds=1.9, p=0.6, low=0.57), leg("D", solid=False, p=0.7, low=0.6),
             leg("A", label="Plus de 2,5 buts"), leg("E", book="winamax", odds=2.0), leg("F", book="unibet-fr", odds=1.2, p=0.7, low=0.6)]
    out = combines.build(cands, NOW)
    assert out and all(len(c["legs"]) >= 2 for c in out)
    for c in out:
        evs = [l["event"] for l in c["legs"]]
        assert len(set(evs)) == len(evs) and "D" not in evs and c["book"] == "betclic"     # une seule sélection par match, chez un bookmaker
        assert abs(c["odds"] - __import__("math").prod(l["odds"] for l in c["legs"])) < 0.02 and 0 < c["stake_pct"] <= 0.01
        assert c["value_low"] > 0
    assert out[0]["growth"] == max(c["growth"] for c in out)
    json.dumps(out)


def test_no_combo_without_two_sure_bets_at_the_same_bookmaker():
    assert combines.build([leg("A"), leg("B", book="winamax")], NOW) == []
    assert combines.build([leg("A", p=0.45, low=0.40), leg("B", p=0.45, low=0.40)], NOW) == []          # sans avantage prudent


def test_mymatch_prices_linked_bets_on_the_score_grid():
    imp = implied.build((0.75, 0.45, 0.85, 0.55, 0.0))
    ev = {"m1": {"home": "Lens", "away": "Nice", "league": "soccer_france_ligue_one", "start": NOW + timedelta(hours=8)}}
    out = combines.mymatch(ev, {"m1": imp}, {}, [], NOW)
    assert out and all(x["lift"] > 1.02 and 0.2 <= x["prob"] <= 0.7 and x["min_odds"] > x["fair"] for x in out)
    win_over = next((x for x in out if x["label"] == "Lens gagne et plus de 2,5 buts dans le match"), None)
    if win_over:
        ft = imp.ft
        p = sum(ft[i, j] for i in range(ft.shape[0]) for j in range(ft.shape[1]) if i > j and i + j > 2.5)
        assert abs(win_over["prob"] - p) < 0.02


def test_combos_are_recorded_and_settled(tmp_path):
    con = db.connect(str(tmp_path / "c.db"))
    out = combines.build([leg("A", h=-5), leg("B", odds=2.1, h=-5)], NOW - timedelta(hours=8))
    assert combines.record(con, out, NOW - timedelta(hours=8)) == len(out) == 1
    assert combines.pending(con, NOW) == {"A", "B"}
    assert combines.settle(con, {"A": (2, 0, 1, 0), "B": (1, 1, 0, 0)}, NOW) == 1
    r = db.rows(con, "SELECT result, payout FROM c_combos")[0]
    assert r["result"] == 0.0 and r["payout"] == 0.0
