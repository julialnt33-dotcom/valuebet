"""Moteur « tous les paris » et passage automatique (version en ligne)."""
from datetime import datetime, timedelta

from valuebet import board_engine as be
from valuebet.boards import EventIndex, Quote, event_quotes

NOW = datetime(2026, 12, 3, 12)
T = NOW.isoformat()


def _ev(n, odds_bc, odds_wx, odds_ub, odds_ps):
    eid = f"m{n}"
    q = []
    for book, (h, d, a) in (("betclic", odds_bc), ("winamax", odds_wx), ("unibet-fr", odds_ub), ("ps3838", odds_ps)):
        for o, v in (("HOME", h), ("DRAW", d), ("AWAY", a)):
            q.append(Quote(eid, book, "MATCH_RESULT", "FULL_TIME", "", o, f"Résultat : {o}", v, T))
    return eid, q


def test_error_boost_and_stake():
    events, quotes = {}, []
    for n in range(6):
        eid, q = _ev(n, (2.0, 3.4, 3.8), (2.02, 3.3, 3.7), (1.98, 3.35, 3.9), (2.08, 3.55, 3.95))
        events[eid] = {"home": f"A{n}", "away": f"B{n}", "start": NOW + timedelta(days=1), "league": "soccer_epl"}
        quotes += q
    # erreur nette chez Winamax sur le match 0 : 2,85 au lieu de ~2,0
    quotes = [Quote(q.event, q.book, q.market, q.period, q.line, q.outcome, q.label, 2.85, T)
              if (q.event, q.book, q.outcome) == ("m0", "winamax", "HOME") else q for q in quotes]
    res = be.evaluate(quotes, events, {}, NOW, {})
    top = res["errors"][0]
    assert (top.event, top.book, top.outcome, top.boost) == ("m0", "winamax", "HOME", True)
    assert top.market_edge > 0.3
    play = [b for b in res["play"] if b.event == "m0"]
    assert play and play[0].book == "winamax" and 0 < play[0].stake_pct <= 0.025


def test_systematic_bias_is_not_an_error():
    """Un bookmaker ×2 sur TOUS les matchs : pari défini autrement, pas une erreur."""
    events, quotes = {}, []
    for n in range(6):
        eid = f"m{n}"
        events[eid] = {"home": f"A{n}", "away": f"B{n}", "start": NOW + timedelta(days=1), "league": "soccer_epl"}
        for book, v in (("betclic", 5.5), ("unibet-fr", 5.6), ("winamax", 12.0)):
            quotes.append(Quote(eid, book, "AWAY_WIN_BOTH_HALVES", "FULL_TIME", "", "YES", "x", v, T))
    res = be.evaluate(quotes, events, {}, NOW, {})
    assert not [b for b in res["errors"] if b.book == "winamax"]
    assert not res["play"]


def test_player_markets_match_across_books():
    idx = EventIndex()
    mk = lambda name, odds: {"canonicalMarket": "ANYTIME_GOALSCORER", "period": "FULL_TIME", "isActive": True,
                             "selections": [{"canonicalOutcome": "OTHER", "rawName": name, "odds": odds, "isActive": True,
                                             "context": {"player": name}}]}
    a = {"eventId": "1", "betradarId": "99", "home": "Paris SG", "away": "Lens", "startTime": "2026-12-05T20:00:00Z",
         "markets": [mk("Kylian Mbappé", 1.9)]}
    b = {"eventId": "x7", "home": "Paris Saint-Germain", "away": "RC Lens", "startTime": "2026-12-05T20:00:00Z",
         "markets": [mk("K. Mbappe", 2.0)]}
    qa = event_quotes("betclic", a, idx.resolve(a, "soccer_france_ligue_one"), T)
    qb = event_quotes("ps3838", b, idx.resolve(b, "soccer_france_ligue_one"), T)
    assert qa[0].sel == qb[0].sel
