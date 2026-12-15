"""Lecture complète d'une vraie page de match Unibet (FC Barcelone – Real Sociedad, relevée le 15 décembre 2026)."""
import gzip
from collections import Counter
from pathlib import Path

from valuebet.sources import unibet_full as u

PAGE = gzip.decompress((Path(__file__).parent / "data" / "unibet_event.html.gz").read_bytes()).decode()


def _q():
    return u.parse_event(PAGE, "FC Barcelone", "Real Sociedad")


def test_all_understood_markets_are_read():
    q = _q()
    kinds = Counter((r[0], r[1]) for r in q)
    assert len(q) >= 200 and len(kinds) >= 35
    for k in [("MATCH_RESULT", "FULL_TIME"), ("MATCH_RESULT", "FIRST_HALF"), ("MATCH_RESULT", "SECOND_HALF"),
              ("OVER_UNDER", "FULL_TIME"), ("HOME_OVER_UNDER", "FULL_TIME"), ("AWAY_OVER_UNDER", "FIRST_HALF"),
              ("ASIAN_HANDICAP", "FULL_TIME"), ("EUROPEAN_HANDICAP", "SECOND_HALF"), ("CORRECT_SCORE", "FULL_TIME"),
              ("RESULT_OVER_UNDER", "FULL_TIME"), ("RESULT_BOTH_TEAMS_TO_SCORE", "FULL_TIME"),
              ("HALF_TIME_FULL_TIME", "FULL_TIME"), ("WINNING_MARGIN", "FULL_TIME"), ("ANYTIME_GOALSCORER", "FULL_TIME")]:
        assert kinds[k] > 0, k


def test_values_match_the_page():
    q = {r[:4]: r[5] for r in _q()}
    assert q[("MATCH_RESULT", "FULL_TIME", "", "HOME")] == 1.10 and q[("MATCH_RESULT", "FULL_TIME", "", "AWAY")] == 13
    assert q[("OVER_UNDER", "FULL_TIME", "2.5", "OVER")] == 1.12 and q[("OVER_UNDER", "FULL_TIME", "2.5", "UNDER")] == 4.0
    assert q[("HOME_OVER_UNDER", "FULL_TIME", "1.5", "OVER")] == 1.07
    assert q[("AWAY_OVER_UNDER", "FULL_TIME", "0.5", "OVER")] == 1.48      # 2e groupe de colonnes : Real Sociedad
    # handicap européen : ligne = handicap du domicile ; asiatique : ligne propre à l'équipe jouée
    assert q[("EUROPEAN_HANDICAP", "FULL_TIME", "-6", "AWAY")] == 1.06
    assert q[("ASIAN_HANDICAP", "FULL_TIME", "-1.5", "HOME")] == 1.28 and q[("ASIAN_HANDICAP", "FULL_TIME", "1.5", "AWAY")] == 2.8
    assert q[("RESULT_OVER_UNDER", "FULL_TIME", "1.5", "rt:HOME|OVER|1.5")] == 1.09
    assert q[("RESULT_BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", "rb:HOME|YES")] == 1.70
    assert q[("HALF_TIME_FULL_TIME", "FULL_TIME", "", "hf:DRAW|HOME")] == 4.15
    assert q[("CORRECT_SCORE", "FIRST_HALF", "", "s:1-0")] == 3.30
    assert q[("ANYTIME_GOALSCORER", "FULL_TIME", "", "p:raphinha")] == 1.42


def test_unverifiable_or_ambiguous_tables_are_skipped():
    markets = {r[0] for r in _q()}
    assert not markets & {"FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE"}
    titles = [c["title"] for c in u.cards(PAGE)]
    assert any("Moment du 1er But" in t for t in titles) and any("Périodes" in t for t in titles)


def test_probabilities_exist_for_read_markets():
    """Chaque pari lu doit pouvoir être chiffré par le modèle (sinon il ne servirait à rien)."""
    from valuebet.oddsmaker.markets import MatchProbs
    from valuebet.oddsmaker.model import half_matrix
    mp = MatchProbs(half_matrix(1.3, 0.4, 0), half_matrix(1.6, 0.5, 0), (1.3, 0.4), (1.6, 0.5))
    q = [r for r in _q() if r[0] not in ("ANYTIME_GOALSCORER", "FIRST_GOALSCORER", "LAST_GOALSCORER")]
    priced = [r for r in q if mp.prob(r[0], r[1], r[2], r[3], "FC Barcelone", "Real Sociedad") is not None]
    assert len(priced) / len(q) > 0.95


def test_competition_links():
    assert {"espagne/laliga", "allemagne/bundesliga-1"} <= u.competitions(
        '<a href="/paris-football/espagne/laliga">x</a> <a href="https://www.unibet.fr/paris-football/allemagne/bundesliga-1#">')
