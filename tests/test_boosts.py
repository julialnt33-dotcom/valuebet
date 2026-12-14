"""Cotes boostées : lecture des pages, traduction du texte, vraie chance, verdict, suivi."""
import json
from datetime import datetime, timedelta

import numpy as np
import pytest

from valuebet import boosts, cloud, db
from valuebet.boards import Quote
from valuebet.sources import boost_pages, direct

NOW = datetime(2026, 12, 8, 14, 0)
UCL = "soccer_uefa_champs_league"
EV = {"e1": {"home": "Barcelona", "away": "Manchester City", "league": UCL, "start": datetime(2026, 12, 8, 20)},
      "e2": {"home": "Aston Villa", "away": "Paris Saint Germain", "league": UCL, "start": datetime(2026, 12, 8, 20)},
      "e3": {"home": "Viking FK", "away": "Feyenoord", "league": UCL, "start": datetime(2026, 12, 8, 17, 45)},
      "e4": {"home": "Paris FC", "away": "Lyon", "league": "soccer_france_ligue_one", "start": datetime(2026, 12, 11, 19)}}
PL = [{"k": "p:r lewandowski", "name": "Robert Lewandowski", "p": 0.45}, {"k": "p:l yamal", "name": "Lamine Yamal", "p": 0.35},
      {"k": "p:e haaland", "name": "Erling Haaland", "p": 0.5}]


class Imp:
    """Buts de chaque mi-temps indépendants (loi de Poisson)."""
    def __init__(self, h=1.8, a=1.2, n=8):
        from scipy.stats import poisson
        k = np.arange(n)
        g = lambda x, y: np.outer(poisson.pmf(k, x), poisson.pmf(k, y))
        self.fh, self.sh, self.ft = g(h * .45, a * .45), g(h * .55, a * .55), g(h, a)


def read(text, title="FC Barcelone - Man. City", start="2026-12-08T20:00:00"):
    return boosts.parse({"title": title, "text": text, "start": start}, boosts.Matches(EV, NOW, EV), lambda e: PL if e == "e1" else [])


@pytest.mark.parametrize("text, kinds", [
    ("FC Barcelone gagne et les deux équipes marquent", ["res", "btts"]),
    ("FC Barcelone ou Man. City gagne et Plus de 4.5 Buts", ["nodraw", "tot"]),
    ("FC Barcelone gagne et plus 2,5 Buts", ["res", "tot"]),
    ("FC Barcelone gagne avec plus de 3,5 buts dans le match", ["res", "tot"]),
    ("FC Barcelone gagne sans prendre de but", ["nil"]),
    ("FC Barcelone gagne le match 1-0, 2-0 ou 3-0", ["scores"]),
    ("Man. City gagne par au moins 2 buts d'écart", ["mrg"]),
    ("Man. City gagne à la mi-temps et à la fin du match", ["htft"]),
    ("Man. City gagne une des deux mi-temps", ["weh"]),
    ("Man. City marque dans les 2 Mi-temps", ["sbh"]),
    ("Man. City marque le 1er but", ["first"]),
    ("Man. City marque 1 but en 1ère mi-temps", ["team"]),
    ("Les deux équipes marquent en première mi-temps", ["btts"]),
    ("Plus de 1,5 buts lors de la première mi-temps du match", ["tot"]),
    ("FC Barcelone gagne et marque au moins 3 buts", ["res", "team"]),
    ("Robert Lewandowski marque 2 buts ou plus", ["pl"]),
    ("Lamine Yamal marque et FC Barcelone gagne", ["pl", "res"]),
    ("Haaland marque et son équipe gagne", ["pl", "mine"]),
    ("Lewandowski ou Yamal (ou leur remplaçant) marque", ["kpl"]),
    ("Lamine Yamal marque ou fait une passe décisive", ["pq"]),
    ("Match nul et les deux équipes marquent", ["res", "btts"])])
def test_text_is_translated(text, kinds):
    legs, why = read(text)
    assert legs and legs[0]["event"] == "e1" and [c["t"] for c in legs[0]["conds"]] == kinds, why


@pytest.mark.parametrize("text", [
    "FC Barcelone ou Man. City marque sur penalty", "FC Barcelone gagne et obtient plus de 5 corners", "FC Barcelone gagne en prolongation",
    "Lamine Yamal marque de la tête", "FC Barcelone marque 2 buts", "FC Barcelone gagne et Pedri marque", "FC Barcelone gagne et",
    "FC Barcelone marque 1 but entre la pause fraîcheur et la mi-temps", "Les deux équipes marquent et carton rouge",
    "FC Barcelone gagne par 2 buts d'écart exactement", "Man. City marque le 2ème but", "Lamine Yamal tire 3 fois ou plus"])
def test_unclear_text_is_refused_not_guessed(text):
    assert read(text)[0] is None


def test_details_of_the_translation():
    c = lambda t: read(t)[0][0]["conds"][0]
    assert c("Man. City gagne par au moins 2 buts d'écart") == {"t": "mrg", "team": "A", "by": 2}
    assert c("Plus de 1,5 buts lors de la première mi-temps du match") == {"t": "tot", "side": "OVER", "line": 1.5, "half": 1}
    assert c("Man. City gagne le match 1-0, 2-0 ou 2-1")["v"] == [[1, 0], [2, 0], [2, 1]]
    assert c("Robert Lewandowski marque 2 buts ou plus") == {"t": "pl", "p": "p:r lewandowski", "n": 2}


def test_several_matches_and_unknown_ones():
    legs, _ = read("Paris SG et FC Barcelone marquent chacun le 1er but de leurs matchs respectifs", "CB Champions League (08/12)", None)
    assert [(x["event"], x["conds"][0]) for x in legs] == [("e2", {"t": "first", "team": "A"}), ("e1", {"t": "first", "team": "H"})]
    legs, _ = read("Chaque équipe marque lors des matchs suivants : Aston Villa - Paris SG et Viking - Feyenoord", "Ligue des Champions", None)
    assert [x["event"] for x in legs] == ["e2", "e3"]
    assert read("Benevento gagne le match 1-0", "Benevento - Padoue", None) == (None, "match d'une compétition non suivie")
    assert "autre sport" in read("FC Barcelone gagne par au moins 20 points d'écart", "FC Barcelone - Lleida", None)[1]


def test_probabilities_match_exact_sums():
    g = Imp()
    G = {"ft": g.ft, "fh": g.fh, "sh": g.sh}
    n = np.arange(8)
    i, j = np.meshgrid(n, n, indexing="ij")
    tot = g.ft.sum()
    p = lambda *c: boosts.leg_prob(list(c), G, lambda m, k: 0.45 if m == "ANYTIME_GOALSCORER" else None)
    H, B, O = {"t": "res", "v": "HOME"}, {"t": "btts", "half": 0}, {"t": "tot", "side": "OVER", "line": 2.5, "half": 0}
    assert abs(p(H, B) - g.ft[(i > j) & (j > 0)].sum() / tot) < 1e-9
    assert p(H, O) > p(H) * p(O)                                              # conditions liées : pas un simple produit
    assert abs(p({"t": "first", "team": "H"}) - (1 - g.ft[0, 0]) * 1.8 / 3.0) < 2e-3      # 1er but : part des buts attendus
    assert abs(p({"t": "pl", "p": "x", "n": 1}) - 0.45) < 1e-3                # cohérent avec la cote du buteur
    assert p({"t": "pl", "p": "x", "n": 2}) < 0.2 and p({"t": "pl", "p": "x", "n": 1}, H) > 0.45 * p({"t": "res", "v": "AWAY"})
    assert p({"t": "pq", "p": "x", "m": "FIRST_GOALSCORER"}, H) is None


def test_verdicts_and_stakes():
    pr = lambda p, low: {"p": p, "low": low}
    good = boosts.judge(2.50, 2.20, pr(0.44, 0.42))
    assert good["verdict"] == "jouer" and abs(good["stake_pct"] - 0.25 * (0.42 * 2.5 - 1) / 1.5) < 1e-3
    assert boosts.judge(2.50, 2.20, pr(0.41, 0.38))["verdict"] == "juste"
    bad = boosts.judge(2.50, 2.20, pr(0.36, 0.34))
    assert bad["verdict"] == "éviter" and bad["stake_pct"] == 0
    # chance supérieure à ce que dit la cote d'avant boost : ramenée à 1/cote, jamais d'avantage inventé
    capped = boosts.judge(2.50, 2.20, pr(0.60, 0.57))
    assert capped["prob"] == round(1 / 2.2, 4) and capped["value"] < 0.14
    assert boosts.judge(5.0, None, pr(0.40, 0.37))["verdict"] == "vérifier" and boosts.judge(5.0, None, pr(0.40, 0.37))["stake_pct"] == 0
    assert boosts.judge(3.0, 2.0, pr(0.46, 0.43))["verdict"] == "jouer"                # gros boost confirmé par l'ancienne cote
    assert boosts.judge(5.0, 4.8, pr(0.46, 0.43))["verdict"] == "juste" and boosts.judge(4.0, 2.0, pr(0.36, 0.34))["verdict"] == "vérifier"
    assert boosts.judge(9.0, None, pr(0.145, 0.14))["stake_pct"] <= boosts.CAP


def _con(tmp_path):
    con = db.connect(str(tmp_path / "b.db"))
    con.executescript(cloud.SCHEMA)
    boosts.prepare(con)
    return con


def test_full_cycle_judged_notified_once_and_settled(tmp_path, monkeypatch):
    con, t = _con(tmp_path), NOW.isoformat()
    b = [{"book": "unibet-fr", "title": "FC Barcelone - Man. City", "text": "FC Barcelone gagne et plus 2,5 Buts", "odds": 3.5, "old": 2.6,
          "max": 25, "start": "2026-12-08T20:00:00"},
         {"book": "winamax", "title": "FC Barcelone - Manchester City", "text": "FC Barcelone gagne et les deux équipes marquent", "odds": 2.6,
          "old": None, "max": 20, "start": None},
         {"book": "winamax", "title": "Benevento - Padoue", "text": "Benevento gagne", "odds": 2.0, "old": None, "max": 20, "start": None}]
    q = [Quote("e1", bk, "RESULT_BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "rb:HOME|YES", "x", o, t) for bk, o in (("betclic", 2.68), ("winamax", 2.5))]
    n = boosts.update(con, b, EV, q, {}, {"e1": Imp()}, NOW)
    assert n == {"lus": 3, "analysés": 2, "à jouer": 1}
    out = boosts.export(con, NOW)
    assert [x["verdict"] for x in out] == ["jouer", "éviter"]                       # « Benevento gagne » : match inconnu, invérifiable
    assert out[0]["stake_pct"] > 0.01 and out[0]["max"] == 25
    assert out[1]["others"] == {"Betclic": 2.68} and out[1]["old"] == 2.5          # une cote normale ailleurs bat le boost
    json.dumps(out)
    sent = []
    monkeypatch.setattr(cloud, "notify", lambda title, body, **k: sent.append((title, body)) or True)
    con.execute("UPDATE c_boosts SET stake_pct=0.004 WHERE verdict='jouer'")        # petite mise : notifiée aussi
    play = cloud.playable_boosts(con, NOW)
    assert cloud.notify_boosts(con, play) == 1 and cloud.notify_boosts(con, cloud.playable_boosts(con, NOW)) == 0
    assert len(cloud.playable_boosts(con, NOW)) == 1                                  # reste dans « À jouer » après la notification
    assert [x["play"] for x in boosts.export(con, NOW, {r["id"] for r in play})] == [True, False]
    con.execute("UPDATE c_boosts SET notified=0, stake_pct=0.11 WHERE verdict='jouer'")
    assert cloud.playable_boosts(con, NOW) == []                                      # plafond de 10 % par jour
    assert "Unibet" in sent[0][0] and "25 € au plus" in sent[0][1]
    after = datetime(2026, 12, 9, 0)
    assert boosts.active(con, after) == [] and boosts.pending(con, after) == {"e1"}
    assert boosts.settle(con, {"e1": (3, 1, None, None)}, after) == 2
    s = boosts.summary(con)
    assert s["jouer"]["gagnés"] == 1 and s["jouer"]["bénéfice_unités"] == 2.5 and s["éviter"]["gagnés"] == 1


def test_settlement_says_unknown_when_the_score_is_not_enough():
    leg = lambda *c: [{"event": "e1", "conds": list(c)}]
    H, P = {"t": "res", "v": "HOME"}, {"t": "pl", "p": "x", "n": 1}
    assert boosts.outcome(leg(H, P), {"e1": (2, 0, 1, 0)}) is None and boosts.outcome(leg(H, P), {"e1": (0, 1, 0, 0)}) == 0
    assert boosts.outcome(leg({"t": "sbh", "team": "H"}), {"e1": (2, 0, None, None)}) is None
    assert boosts.outcome(leg({"t": "sbh", "team": "H"}), {"e1": (2, 0, 1, 0)}) == 1


def test_pages_are_read():
    ld = [{"url": "https://www.unibet.fr/paris-football/cotes-boostees/x/77/as-rome-vs-sporting", "startDate": "2026-12-08T21:00:00"}]
    page = ('<script id="sport-main-jsonLd" type="application/ld+json">' + json.dumps(ld) + "</script>"
            '<a class="psel-event__link" href="/paris-football/cotes-boostees/x/77/as-rome-vs-sporting"><span class="psel-opponent__name">AS Rome</span>'
            '<span class="psel-opponent__name">Sporting</span><p class="psel-bet-option"> CB - AS Rome gagne sans prendre de but (2.50 -&gt; 2.90 / Mise max 25 €) - 90 Mins </p></a>'
            '<table><span class="psel-outcome__data">2,90</span></table></psel-event-main>'
            '<a class="psel-event__link" href="/paris-football/italie/serie-a/5/a-vs-b"><span class="psel-outcome__data">2,00</span></psel-event-main>')
    assert boost_pages.parse_unibet(page) == [{"book": "unibet-fr", "title": "AS Rome - Sporting", "text": "AS Rome gagne sans prendre de but",
                                               "odds": 2.9, "old": 2.5, "max": 25, "start": "2026-12-08T20:00:00"}]
    card = ('<div class="custom-card p-0"><img src="/build/images/logo/bookid/{}.webp"><span class="badge bg-light text">\n Cote Boostée : AS Rome - Sporting Portugal </span>'
            '<h5 class="card-title h6">\n Donyell Malen marque 2 buts ou plus </h5><span class="display-6 fw-bold">\n 3.85 </span><span>Max: 20€</span></div>')
    got = boost_pages.parse_coteur(card.format(33) + card.format(99))
    assert got == [{"book": "winamax", "title": "AS Rome - Sporting Portugal", "text": "Donyell Malen marque 2 buts ou plus", "odds": 3.85,
                    "old": None, "max": 20, "start": None}]


def test_refusal_pauses_and_unibet_is_not_listed_twice(tmp_path, monkeypatch):
    con = _con(tmp_path)
    b = lambda book: {"book": book, "title": "A - B", "text": "A gagne", "odds": 2.0, "old": None, "max": None, "start": None}
    monkeypatch.setattr(boost_pages, "unibet", lambda: [b("unibet-fr")])
    monkeypatch.setattr(boost_pages, "coteur", lambda: [b("unibet-fr"), b("winamax")])
    out, _ = cloud.fetch_boosts(con)
    assert [x["book"] for x in out] == ["unibet-fr", "winamax"]
    assert cloud.fetch_boosts(con) == ([], {})                                # pas de nouvelle lecture avant 28 min

    def no():
        raise direct.Refused("refus 403")
    con2 = _con(tmp_path / "2") if (tmp_path / "2").mkdir() is None else None
    monkeypatch.setattr(boost_pages, "unibet", no)
    out, rep = cloud.fetch_boosts(con2)
    assert "pause" in rep["unibet"] and [x["book"] for x in out] == ["unibet-fr", "winamax"]      # Coteur prend le relais


P2 = {"e1": PL + [{"k": "p:raphinha", "name": "Raphinha", "p": 0.4}],
      "e2": [{"k": "p:o dembele", "name": "Ousmane Dembélé", "p": 0.4}, {"k": "p:e martinez", "name": "Emi Martinez", "p": 0.1},
             {"k": "p:l martinez", "name": "Lautaro Martinez", "p": 0.4}]}


def many(text, title="CB Champions League (08/12)"):
    return boosts.parse({"title": title, "text": text, "start": "2026-12-08T20:00:00"}, boosts.Matches(EV, NOW, EV), lambda e: P2.get(e, []))[0]


@pytest.mark.parametrize("text, k, n, matchs", [
    ("Au moins 2 joueurs marquent dans le trio : Dembele/Yamal/Raphinha (Remboursé si non titulaire(s))", 2, 3, 2),
    ("Dembélé, Haaland et Raphinha marquent", 3, 3, 2), ("O. Dembélé et E. Haaland marquent chacun au moins un but", 2, 2, 2),
    ("Dembélé ou Haaland marque", 1, 2, 2)])
def test_several_scorers(text, k, n, matchs):
    legs = many(text)
    c = legs[0]["conds"][0]
    assert (c["t"], c["k"], len(c["p"]), len(legs)) == ("kpl", k, n, matchs) and all(x["conds"] == [] for x in legs[1:])


def test_several_scorers_same_match_unknown_and_teams():
    assert len(many("Lewandowski et Yamal marquent", "FC Barcelone - Man. City")) == 1
    assert many("Dembélé et Pedri marquent") is None and many("Dembélé et Martinez marquent") is None       # inconnu, ou deux Martinez
    assert many("Dembélé et Haaland marquent de la tête") is None
    assert [x["conds"][0]["t"] for x in many("Paris SG et FC Barcelone marquent")] == ["team", "team"]


def test_several_scorers_probability_and_settlement():
    legs, imps = many("Au moins 2 joueurs marquent dans le trio : Dembele/Yamal/Raphinha"), {"e1": Imp(), "e2": Imp()}
    a, b, c = 0.4, 0.35, 0.3
    q = {("e2", "ANYTIME_GOALSCORER", "p:o dembele"): a, ("e1", "ANYTIME_GOALSCORER", "p:l yamal"): b, ("e1", "ANYTIME_GOALSCORER", "p:raphinha"): c}
    pr = boosts.price(legs, imps, {}, q)
    assert abs(pr["p"] - (a * b + a * c + b * c - 2 * a * b * c)) < 1e-9 and pr["low"] < pr["p"]
    q.popitem()
    assert boosts.price(legs, imps, {}, q) is None
    assert boosts.outcome(legs, {"e1": (2, 1, 1, 0), "e2": (0, 3, 0, 1)}) is None


def test_scorers_in_one_half():
    for text, n in (("Raphinha et Dembélé marquent en 1ère mi-temps", 2), ("Dembélé et Raphinha buteurs en première mi-temps", 2),
                    ("Au moins 2 joueurs marquent en 1ère mi-temps parmi le trio : Dembele/Yamal/Raphinha", 3), ("Raphinha marque en 1ère mi-temps", 1)):
        c = many(text)[0]["conds"][0]
        assert (c["t"], c["half"], len(c["p"])) == ("kpl", 1, n)
    assert many("Dembélé et Raphinha marquent dans les deux mi-temps") is None
    t, at = [], NOW.isoformat()
    for per, o in (("FULL_TIME", 1.75), ("FIRST_HALF", 2.75), ("SECOND_HALF", 2.32)):
        t.append(Quote("e1", "betclic", "ANYTIME_GOALSCORER", per, "", "p:raphinha", "Buteur : Raphinha", o, at))
    q = boosts.player_quotes(t)
    full, h1, h2 = (q[("e1", m, "p:raphinha")] for m in ("ANYTIME_GOALSCORER", "ANYTIME_GOALSCORER@1", "ANYTIME_GOALSCORER@2"))
    assert abs(1 - (1 - h1) * (1 - h2) - full) < 1e-9 and 0.23 < h1 < h2 < full
    from valuebet.boost_tool import scorers
    assert scorers(t, "e1")[0]["p"] == round(full, 4)          # l'outil manuel lit bien la cote du match entier
