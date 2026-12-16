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


# ------------------------------------------------------------------ version 2 (14 décembre, soir)
def _mp(lh=1.6, la=1.0, share=0.45):
    from valuebet.oddsmaker.markets import MatchProbs
    from valuebet.oddsmaker.model import half_matrix
    r1, r2 = (lh * share, la * share), (lh * (1 - share), la * (1 - share))
    return MatchProbs(half_matrix(*r1, 0.0), half_matrix(*r2, 0.0), r1, r2)


def test_horizon_takes_the_next_three_match_days_within_a_week():
    ev = {k: {"home": k, "away": "X", "league": "soccer_epl", "start": NOW + timedelta(days=d, hours=8)} for k, d in
          (("lun", 0), ("ven", 4), ("sam", 5), ("dim", 6), ("loin", 9))}
    ev["fini"] = {"home": "f", "away": "X", "league": "soccer_epl", "start": NOW - timedelta(hours=1)}
    assert set(combines.horizon(ev, NOW)) == {"lun", "ven", "sam"}


def test_joint_chance_of_bets_on_one_match_matches_the_score_grid():
    mp = _mp()
    home = {"market": "MATCH_RESULT", "period": "FULL_TIME", "line": "", "outcome": "HOME"}
    over = {"market": "OVER_UNDER", "period": "FULL_TIME", "line": "2.5", "outcome": "OVER"}
    ht = {"market": "MATCH_RESULT", "period": "FIRST_HALF", "line": "", "outcome": "HOME"}
    ft = mp.ft
    direct = sum(ft[i, j] for i in range(ft.shape[0]) for j in range(ft.shape[1]) if i > j and i + j >= 3)
    assert abs(combines.joint(mp, [home, over]) - direct) < 1e-6
    assert abs(combines.joint(mp, [home]) - mp.prob("MATCH_RESULT", "FULL_TIME", "", "HOME")) < 1e-6
    both = combines.joint(mp, [home, ht])            # gagne la 1re mi-temps et le match : bien plus que le produit
    assert both > mp.prob("MATCH_RESULT", "FULL_TIME", "", "HOME") * mp.prob("MATCH_RESULT", "FIRST_HALF", "", "HOME") * 1.2


def _sl(ev, label, market, outcome, line="", odds=2.2, p=0.5, low=0.48, book="betclic", period="FULL_TIME"):
    c = leg(ev, book=book, odds=odds, p=p, low=low, label=label)
    c.update(market=market, outcome=outcome, line=line, period=period)
    return c


def test_mymatch_from_sure_stats_bets_uses_the_true_joint_chance():
    mp = _mp()
    ev = {"m1": {"home": "Lens", "away": "Nice", "league": "soccer_france_ligue_one", "start": NOW + timedelta(hours=8)}}
    ph, po = mp.prob("MATCH_RESULT", "FULL_TIME", "", "HOME"), mp.prob("OVER_UNDER", "FULL_TIME", "2.5", "OVER")
    p15 = mp.prob("OVER_UNDER", "FULL_TIME", "1.5", "OVER")
    cands = [_sl("m1", "Lens", "MATCH_RESULT", "HOME", odds=round(1.12 / ph, 2), p=ph, low=ph - 0.02),
             _sl("m1", "Plus de 2,5 buts", "OVER_UNDER", "OVER", "2.5", odds=round(1.12 / po, 2), p=po, low=po - 0.02),
             _sl("m1", "Plus de 1,5 buts", "OVER_UNDER", "OVER", "1.5", odds=round(1.1 / p15, 2), p=p15, low=p15 - 0.02),   # même type que +2,5
             _sl("m1", "Handicap", "ASIAN_HANDICAP", "HOME", "-1.0", odds=3.0, p=0.4, low=0.38)]           # pas dans les My Match
    out = combines.stats_mymatch(cands, ev, {"m1": mp}, NOW)
    assert out and out[0]["from_stats"] and out[0]["book"] == "betclic"
    x = next(x for x in out if "Lens" in {l["label"] for l in x["legs"]})
    legs = [c for c in cands if c["label"] in {l["label"] for l in x["legs"]}]
    assert abs(x["prob"] - combines.joint(mp, legs)) < 1e-3 and x["lift"] > 1.0 and x["min_odds"] > x["fair"]
    assert len([y for y in out if {l["market"] for l in y["legs"]} == {"MATCH_RESULT", "OVER_UNDER"}]) == 1     # +1,5 ou +2,5 : une seule fois
    assert all("Handicap" not in x["label"] and not {"Plus de 1,5 buts", "Plus de 2,5 buts"} <= {l["label"] for l in x["legs"]} for x in out)
    json.dumps(out)


def test_combos_stay_varied_and_show_leg_checks_and_other_books():
    cands = [leg(e, label=l, odds=2.0 + i / 50, p=0.56, low=0.54) for e in "AB" for i, l in enumerate(("Résultat : 1", "Plus de 2,5", "Les deux marquent", "Double chance"))]
    cands += [leg("A", book="winamax", odds=1.95, label="Double chance"), leg("B", book="winamax", odds=1.98, label="Double chance")]
    out = combines.build(cands, NOW)
    assert 0 < len(out) <= combines.SAME_SET              # toujours les 2 mêmes matchs : 2 combinés au plus
    for c in out:
        assert all(l["min_odds"] > 1.0 and l["min_odds"] <= l["odds"] for l in c["legs"])
    first = next(c for c in out if {l["label"] for l in c["legs"]} == {"Double chance"})      # la meilleure cote de chaque match
    assert first["also"] and first["also"][0]["book"] == "winamax" and abs(first["also"][0]["odds"] - 1.95 * 1.98) < 0.01


def test_progres_keeps_combos_as_displayed(tmp_path):
    """Progrès, onglet Combinés (16 décembre 2026) : un combiné retiré avant son premier match n'est pas compté ; au coup
    d'envoi, il reste tel qu'il était affiché ; son résultat et celui de chaque sélection sont gardés."""
    from datetime import datetime, timedelta
    from valuebet import combines, db
    con = db.connect(str(tmp_path / "c.db"))
    now = datetime(2026, 12, 16, 12, 0)
    t1, t2 = (now + timedelta(hours=6)).isoformat(), (now + timedelta(hours=8)).isoformat()

    def combo(cid, odds, starts):
        legs = [{"event": f"m{i}", "match": f"A{i} – B{i}", "start": s, "label": "Résultat : 1 (domicile)", "market": "MATCH_RESULT",
                 "period": "FULL_TIME", "line": "", "outcome": "HOME", "odds": 1.5} for i, s in enumerate(starts)]
        return {"id": cid, "book": "betclic", "odds": odds, "prob": 0.5, "prob_low": 0.45, "stake_pct": 0.01,
                "first_start": min(starts), "legs": legs}

    combines.record(con, [combo("a", 2.25, [t1, t2]), combo("b", 2.4, [t2, t2])], now)
    combines.record(con, [combo("a", 2.30, [t1, t2])], now + timedelta(hours=1))            # b retiré avant son match
    assert [r["id"] for r in db.rows(con, "SELECT id FROM c_combos")] == ["a"]
    combines.record(con, [], now + timedelta(hours=7))                                        # a commencé : figé
    assert db.rows(con, "SELECT odds FROM c_combos")[0]["odds"] == 2.30
    assert combines.past(con, now) == [] and combines.past(con, now + timedelta(hours=7)) == []    # pas encore réglé : rien
    L = combines.past(con, now + timedelta(hours=33))                                         # 24 h après, encore rien : une panne, montrée
    assert len(L) == 1 and L[0]["r"] is None and L[0]["b"] == "Betclic" and "a" not in L[0]
    con.execute("INSERT INTO c_combos(id, day, book, odds, prob, legs, last_start) VALUES('old', '2026-12-15', 'winamax', 3.0, 0.3, '[]', ?)",
                ((now - timedelta(days=1)).isoformat(),))
    late = now + timedelta(hours=12)
    assert combines.settle(con, {"m0": (2, 0, 1, 0), "m1": (1, 1, 0, 0)}, late) >= 1
    a = next(x for x in combines.past(con, late) if x["id"] == "a")
    assert a["r"] == 0.0 and a["g"] == -1 and [l["r"] for l in a["legs"]] == [1, 0]
    assert next(x for x in combines.past(con, late) if x["id"] == "old")["a"] == 1            # jour reconstitué
