"""Résultats ESPN (site.api.espn.com, public, sans clé) : score à 90 minutes et score à la mi-temps de tous nos championnats
et de toutes nos coupes, quelques minutes après le match.

Ajouté le 16 décembre 2026 : des paris restaient « en attente » dans Progrès pendant des jours. Les coupes (Coupe du Roi,
EFL Cup…) n'avaient que The Odds API, dont le score peut compter la prolongation (pari laissé en attente faute de score
sûr à 90 minutes), et les paris de mi-temps attendaient le fichier football-data.co.uk (mis à jour deux fois par semaine).

ESPN donne chaque but avec sa minute (« 61' », « 90'+3' », « 105' ») et l'équipe à qui il compte (contre son camp
compris : vérifié sur 106 matchs, la somme des buts égale toujours le score). D'où :
  - score à 90 minutes : buts jusqu'à « 90'+x' » ; une prolongation commence à « 91' » ; tirs au but exclus ;
  - score à la mi-temps : buts jusqu'à « 45'+x' ».
Si la liste des buts ne retombe pas sur le score affiché, elle n'est pas utilisée : score final seul pour un match fini
en 90 minutes, rien pour un match prolongé (aucun score deviné)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"

# chacune de nos compétitions → sa page ESPN (toutes vérifiées le 16 décembre 2026)
SLUGS = {
    "soccer_france_ligue_one": "fra.1", "soccer_epl": "eng.1", "soccer_spain_la_liga": "esp.1", "soccer_italy_serie_a": "ita.1",
    "soccer_uefa_champs_league": "uefa.champions", "soccer_uefa_europa_league": "uefa.europa",
    "soccer_uefa_europa_conference_league": "uefa.europa.conf", "soccer_spain_copa_del_rey": "esp.copa_del_rey",
    "soccer_france_ligue_two": "fra.2", "soccer_germany_bundesliga": "ger.1", "soccer_netherlands_eredivisie": "ned.1",
    "soccer_portugal_primeira_liga": "por.1", "soccer_efl_champ": "eng.2", "soccer_belgium_first_div": "bel.1",
    "soccer_turkey_super_league": "tur.1", "soccer_spl": "sco.1", "soccer_greece_super_league": "gre.1",
    "soccer_spain_segunda_division": "esp.2", "soccer_italy_serie_b": "ita.2", "soccer_germany_bundesliga2": "ger.2",
    "soccer_italy_coppa_italia": "ita.coppa_italia", "soccer_england_efl_cup": "eng.league_cup", "soccer_fa_cup": "eng.fa",
    "soccer_france_coupe_de_france": "fra.coupe_de_france", "soccer_germany_dfb_pokal": "ger.dfb_pokal",
    # petites compétitions explorées quand le calendrier est léger (config.PREFERRED_EXTENDED) ; la Pologne n'est pas sur ESPN
    "soccer_switzerland_superleague": "sui.1", "soccer_austria_bundesliga": "aut.1", "soccer_denmark_superliga": "den.1",
    "soccer_sweden_allsvenskan": "swe.1", "soccer_norway_eliteserien": "nor.1", "soccer_brazil_campeonato": "bra.1",
    "soccer_argentina_primera_division": "arg.1", "soccer_efl_league_one": "eng.3",
}
VOID = {"STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_ABANDONED", "STATUS_SUSPENDED", "STATUS_FORFEIT"}


def day_param(start_utc: datetime) -> str:
    """Jour du match pour ESPN, qui range les matchs à l'heure de New York (UTC −5 en hiver)."""
    return (start_utc - timedelta(hours=5)).strftime("%Y%m%d")


def _minute(clock: dict) -> int | None:
    m = re.match(r"\s*(\d+)", str((clock or {}).get("displayValue") or ""))
    return int(m[1]) if m else None


def parse(payload: dict) -> list[dict]:
    """Matchs d'une page : [{h, a, t, done, void, s: (buts dom. à 90 min, buts ext. à 90 min, mi-temps dom., mi-temps ext.)}].
    `s` vaut None si le score à 90 minutes n'est pas sûr ; la mi-temps vaut None si elle n'est pas sûre."""
    out = []
    for ev in payload.get("events") or []:
        try:
            c = ev["competitions"][0]
            st = c["status"]["type"]
            side = {x["team"]["id"]: x["homeAway"] for x in c["competitors"]}
            team = {x["homeAway"]: x["team"].get("displayName") or x["team"].get("name") or "" for x in c["competitors"]}
            score = {x["homeAway"]: int(x["score"]) for x in c["competitors"] if str(x.get("score", "")).strip() != ""}
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        g = {"id": str(ev.get("id") or ""), "h": team.get("home", ""), "a": team.get("away", ""), "t": ev.get("date") or c.get("date"),
             "done": bool(st.get("completed")) and st.get("name") not in VOID, "void": st.get("name") in VOID, "s": None}
        if g["done"] and len(score) == 2:
            goals = [(side.get((x.get("team") or {}).get("id")), _minute(x.get("clock")))
                     for x in c.get("details") or [] if x.get("scoringPlay") and not x.get("shootout")]
            listed = (all(s in ("home", "away") and m is not None for s, m in goals)
                      and sum(s == "home" for s, _ in goals) == score["home"] and sum(s == "away" for s, _ in goals) == score["away"])
            extra = (c["status"].get("period") or 2) > 2 or st.get("name") in ("STATUS_FINAL_AET", "STATUS_FINAL_PEN")
            if listed:
                n = lambda who, upto: sum(s == who and m <= upto for s, m in goals)
                g["s"] = (n("home", 90), n("away", 90), n("home", 45), n("away", 45))
            elif not extra:
                g["s"] = (score["home"], score["away"], None, None)
        out.append(g)
    return out


SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary"


def _names(x: dict) -> list[str]:
    out = []
    for a in x.get("participants") or x.get("athletesInvolved") or []:
        if isinstance(a, dict):
            n = (a.get("athlete") or {}).get("displayName") or a.get("displayName")
            if n:
                out.append(n)
    return out


def players(payload: dict) -> dict:
    """Feuille d'un match fini (page « summary ») : {nom: {"team", "played", "g", "a"}}, buts et passes décisives des
    90 minutes (prolongation, tirs au but et contre son camp exclus), d'après la liste des buts (buteur, puis passeur).
    Joueur absent de la feuille ou resté sur le banc : played False (pari remboursé chez les bookmakers)."""
    out = {}
    for r in payload.get("rosters") or []:
        tname = (r.get("team") or {}).get("displayName") or ""
        for p in r.get("roster") or []:
            name = (p.get("athlete") or {}).get("displayName")
            if name:
                st = {x.get("name"): x.get("value") for x in p.get("stats") or []}
                played = bool(p.get("starter")) or bool(p.get("subbedIn")) or (st.get("appearances") or 0) > 0
                out[name] = {"team": tname, "played": played, "g": 0, "a": 0}
    for x in payload.get("keyEvents") or []:
        if not x.get("scoringPlay") or x.get("shootout") or "own" in str((x.get("type") or {}).get("text") or "").lower():
            continue
        m, who = _minute(x.get("clock")), _names(x)
        if m is None or m > 90:
            continue
        if who and who[0] in out:
            out[who[0]]["g"] += 1
        if len(who) > 1 and who[1] in out:
            out[who[1]]["a"] += 1
    return out
