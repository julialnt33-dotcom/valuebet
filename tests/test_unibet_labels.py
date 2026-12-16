"""Libellés Unibet : la mi-temps est toujours écrite (Atromitos – AEK Athènes, 16 décembre 2026).

« Nombre de buts : Moins de 1.5 » à 1,45 était le pari de la 1re mi-temps, affiché comme un pari sur le match entier."""
from valuebet.sources import unibet_full as u


def _cell(lab, odds):
    return (f'<td><psel-outcome><button><span class="psel-outcome__label">{lab}</span>'
            f'<span class="psel-outcome__data">{odds}</span></button></psel-outcome></td>')


def _card(title, rows, head=""):
    body = "".join("<tr>" + "".join(_cell(*c) for c in r) + "</tr>" for r in rows)
    return (f'<div class="psel-market-card"><span class="psel-title-market__label">{title}</span>'
            f'<div class="psel-market-content"><table>{head}<tbody>{body}</tbody></table></div></div>')


TEAM_HEAD = ('<thead><tr><th colspan="2" scope="col"> Atromitos </th>'
             '<th colspan="2" scope="col"> AEK Athènes </th></tr></thead>')
PAGE = (_card("Plus / Moins Buts - 90 Mins", [[("Plus 1.5", "1,18"), ("Moins 1.5", "3,40")]])
        + _card("Plus / Moins Buts - 1ère Mi-Temps", [[("Plus 1.5", "2,25"), ("Moins 1.5", "1,45")]])
        + _card("Plus / Moins Buts Equipe - 2ème Mi-temps",
                [[("Plus 0,5", "2,20"), ("Moins 0,5", "1,40"), ("Plus 0,5", "1,33"), ("Moins 0,5", "2,35")]], TEAM_HEAD))


def test_half_time_is_written_in_the_label():
    q = {r[:4]: (r[4], r[5]) for r in u.parse_event(PAGE, "Atromitos", "AEK Athènes")}
    assert q[("OVER_UNDER", "FULL_TIME", "1.5", "UNDER")] == ("Nombre de buts : Moins de 1,5", 3.40)
    assert q[("OVER_UNDER", "FIRST_HALF", "1.5", "UNDER")] == ("Nombre de buts : Moins de 1,5 (1re mi-temps)", 1.45)
    assert q[("AWAY_OVER_UNDER", "SECOND_HALF", "0.5", "UNDER")] == ("Buts AEK Athènes : Moins de 0,5 (2e mi-temps)", 2.35)
