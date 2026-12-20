"""Tableaux de cotes complets (tous les types de paris) des bookmakers, au format commun.

Chaque cote devient une ligne « sélection » indépendante du bookmaker, pour comparer Betclic, Winamax,
Unibet et Pinnacle (PS3838) sur le MÊME pari :
  marché = canonicalMarket + période (ex. ANYTIME_GOALSCORER|FULL_TIME)
  ligne  = handicap / seuil de buts quand il y en a un
  issue  = canonicalOutcome (HOME, OVER, YES…) ou, quand il vaut OTHER, le contexte structuré fourni :
           joueur (buteur, passeur…), score (score exact), résultat + total, etc.
Les marchés « OTHER » (libellés libres propres à chaque bookmaker) ne sont pas comparables : ignorés.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

from .teams import same_team

LABELS = {
    "MATCH_RESULT": "Résultat", "OVER_UNDER": "Nombre de buts", "BOTH_TEAMS_TO_SCORE": "Les 2 équipes marquent",
    "DRAW_NO_BET": "Remboursé si nul", "DOUBLE_CHANCE": "Double chance", "ASIAN_HANDICAP": "Handicap asiatique",
    "EUROPEAN_HANDICAP": "Handicap", "HOME_OVER_UNDER": "Buts de l'équipe à domicile",
    "AWAY_OVER_UNDER": "Buts de l'équipe à l'extérieur", "CORRECT_SCORE": "Score exact",
    "EXACT_TOTAL_GOALS": "Nombre exact de buts", "HOME_EXACT_GOALS": "Buts exacts domicile",
    "AWAY_EXACT_GOALS": "Buts exacts extérieur", "HOME_WIN_TO_NIL": "Domicile gagne sans encaisser",
    "AWAY_WIN_TO_NIL": "Extérieur gagne sans encaisser", "HOME_CLEAN_SHEET": "Domicile n'encaisse pas",
    "AWAY_CLEAN_SHEET": "Extérieur n'encaisse pas", "RESULT_BOTH_TEAMS_TO_SCORE": "Résultat & les 2 marquent",
    "RESULT_OVER_UNDER": "Résultat & nombre de buts", "WINNING_MARGIN": "Écart de buts",
    "HALF_TIME_RESULT": "Résultat à la mi-temps", "HALF_TIME_FULL_TIME": "Mi-temps / fin de match",
    "HALF_TIME_OVER_UNDER": "Buts en 1re mi-temps", "FIRST_TEAM_TO_SCORE": "1re équipe à marquer",
    "LAST_TEAM_TO_SCORE": "Dernière équipe à marquer", "HALF_WITH_MOST_GOALS": "Mi-temps la plus prolifique",
    "ANYTIME_GOALSCORER": "Buteur", "FIRST_GOALSCORER": "Premier buteur", "LAST_GOALSCORER": "Dernier buteur",
    "PLAYER_TO_SCORE_2_PLUS": "Joueur marque 2 buts ou +", "PLAYER_HATTRICK": "Joueur marque un triplé",
    "PLAYER_TO_ASSIST": "Joueur fait une passe décisive", "PLAYER_ASSISTS": "Passes décisives du joueur",
    "PLAYER_TO_SCORE_OR_ASSIST": "Joueur marque ou passe", "HOME_WIN_BOTH_HALVES": "Domicile gagne les 2 mi-temps",
    "AWAY_WIN_BOTH_HALVES": "Extérieur gagne les 2 mi-temps", "HOME_WIN_EITHER_HALF": "Domicile gagne une mi-temps",
    "AWAY_WIN_EITHER_HALF": "Extérieur gagne une mi-temps",
}
PERIODS = {"FULL_TIME": "", "FIRST_HALF": " (1re mi-temps)", "SECOND_HALF": " (2e mi-temps)"}
# Marchés dont les issues s'excluent et couvrent tous les cas : la marge du bookmaker peut y être retirée
EXCLUSIVE = {"MATCH_RESULT", "OVER_UNDER", "BOTH_TEAMS_TO_SCORE", "DRAW_NO_BET", "ASIAN_HANDICAP", "HALF_TIME_RESULT",
             "HOME_OVER_UNDER", "AWAY_OVER_UNDER", "HALF_TIME_OVER_UNDER", "HOME_CLEAN_SHEET", "AWAY_CLEAN_SHEET",
             "HOME_WIN_TO_NIL", "AWAY_WIN_TO_NIL", "HALF_WITH_MOST_GOALS", "FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE",
             "HALF_TIME_FULL_TIME", "EUROPEAN_HANDICAP", "HOME_WIN_BOTH_HALVES", "AWAY_WIN_BOTH_HALVES",
             "HOME_WIN_EITHER_HALF", "AWAY_WIN_EITHER_HALF"}
PLAYER_MARKETS = {"ANYTIME_GOALSCORER", "FIRST_GOALSCORER", "LAST_GOALSCORER", "PLAYER_TO_SCORE_2_PLUS",
                  "PLAYER_HATTRICK", "PLAYER_TO_ASSIST", "PLAYER_ASSISTS", "PLAYER_TO_SCORE_OR_ASSIST"}
OUTCOME_FR = {"HOME": "1 (domicile)", "DRAW": "Nul", "AWAY": "2 (extérieur)", "OVER": "Plus de", "UNDER": "Moins de",
              "YES": "Oui", "NO": "Non", "HOME_DRAW": "1N", "DRAW_AWAY": "N2", "HOME_AWAY": "12"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def player_key(name: str) -> str:
    """Clé de joueur tolérante aux écritures (« K. Mbappé » = « Kylian Mbappe ») : initiale + nom de famille."""
    parts = norm(name).split()
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0][0]} {parts[-1]}"


def _num(v) -> str:
    if v is None or v == "":
        return ""
    f = float(v)
    return str(int(f)) if f.is_integer() else str(f)


@dataclass
class Quote:
    event: str          # identifiant commun du match
    book: str
    market: str         # canonicalMarket
    period: str
    line: str
    outcome: str
    label: str          # libellé lisible du pari
    odds: float
    fetched_at: str
    err: float = 0.0    # prix de référence (`bourse.blend`) : son imprécision, en points de chance
    still: bool = False # cote française : le marché n'a pas bougé depuis sa lecture (`bourse.fresh`)

    @property
    def sel(self) -> tuple:
        return (self.event, self.market, self.period, self.line, self.outcome)

    @property
    def group(self) -> tuple:
        """Issues complémentaires d'un même pari (pour retirer la marge). En handicap asiatique, la ligne est celle
        de l'équipe choisie : « domicile −0,5 » s'oppose à « extérieur +0,5 », pas à « extérieur −0,5 »."""
        if self.market == "ASIAN_HANDICAP" and self.outcome == "AWAY" and self.line not in ("", None):
            try:
                return (self.event, self.book, self.market, self.period, _num(-float(self.line)))
            except ValueError:
                pass
        return (self.event, self.book, self.market, self.period, self.line)


def outcome_of(m: dict, s: dict) -> tuple[str, str] | None:
    """(clé d'issue, libellé) d'une sélection, ou None si elle n'est pas comparable entre bookmakers."""
    o = s.get("canonicalOutcome") or "OTHER"
    ctx = s.get("context") or {}
    line = s.get("line", m.get("line"))
    if o != "OTHER":
        lab = OUTCOME_FR.get(o, o.title())
        if o in ("OVER", "UNDER") and line is not None:
            lab = f"{lab} {_num(line).replace('.', ',')}"
        elif o in ("HOME", "AWAY") and m.get("canonicalMarket") == "ASIAN_HANDICAP" and line is not None:
            lab = f"{lab} {float(line):+g}".replace(".", ",")
        elif m.get("canonicalMarket") == "EUROPEAN_HANDICAP" and line is not None:
            # handicap européen : la ligne est celle de l'équipe à domicile pour les trois issues
            h = float(line)
            lab = {"HOME": f"{lab} {h:+g}", "AWAY": f"{lab} {-h:+g}"}.get(o, f"Nul (handicap domicile {h:+g})").replace(".", ",")
        return o, lab
    if "player" in ctx:
        return f"p:{player_key(ctx['player'])}", str(ctx["player"]).strip()
    if "scoreHome" in ctx and "scoreAway" in ctx:
        return f"s:{ctx['scoreHome']}-{ctx['scoreAway']}", f"{ctx['scoreHome']}-{ctx['scoreAway']}"
    if "result" in ctx and "totalSide" in ctx:
        return (f"rt:{ctx['result']}|{ctx['totalSide']}|{_num(ctx.get('totalLine'))}",
                f"{OUTCOME_FR.get(ctx['result'], ctx['result'])} & {OUTCOME_FR.get(ctx['totalSide'], ctx['totalSide'])} "
                f"{_num(ctx.get('totalLine')).replace('.', ',')}")
    if "result" in ctx and "btts" in ctx:
        return f"rb:{ctx['result']}|{ctx['btts']}", f"{OUTCOME_FR.get(ctx['result'], ctx['result'])} & 2 marquent : {'oui' if ctx['btts'] in (True, 'YES', 'yes') else 'non'}"
    if "halfTime" in ctx and "fullTime" in ctx:
        return f"hf:{ctx['halfTime']}|{ctx['fullTime']}", f"{OUTCOME_FR.get(ctx['halfTime'], ctx['halfTime'])} / {OUTCOME_FR.get(ctx['fullTime'], ctx['fullTime'])}"
    if "rangeFrom" in ctx:
        return f"r:{ctx['rangeFrom']}|{ctx.get('rangeTo', '')}", str(s.get("rawName") or "").strip()
    if m.get("canonicalMarket") in ("EXACT_TOTAL_GOALS", "HOME_EXACT_GOALS", "AWAY_EXACT_GOALS", "WINNING_MARGIN"):
        return f"n:{norm(s.get('rawName'))}", str(s.get("rawName") or "").strip()
    return None


def event_quotes(book: str, ev: dict, event_id: str, fetched_at: str) -> list[Quote]:
    out, seen = [], set()
    for m in ev.get("markets") or []:
        cm = m.get("canonicalMarket")
        if not cm or cm == "OTHER" or not m.get("isActive", True):
            continue
        period = m.get("period") or "FULL_TIME"
        for s in m.get("selections") or []:
            try:
                odds = float(s.get("odds") or 0)
            except (TypeError, ValueError):
                continue
            if odds <= 1.0 or not s.get("isActive", True):
                continue
            oc = outcome_of(m, s)
            if oc is None:
                continue
            line = s.get("line", m.get("line"))
            line = "" if (cm in PLAYER_MARKETS or line is None) else _num(line)
            q = Quote(event_id, book, cm, period, line, oc[0],
                      f"{LABELS.get(cm, cm.replace('_', ' ').title())}{PERIODS.get(period, '')} : {oc[1]}",
                      odds, fetched_at)
            if q.sel + (book,) in seen:
                continue
            seen.add(q.sel + (book,))
            out.append(q)
    return out


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


class EventIndex:
    """Rapproche les matchs des différents bookmakers : identifiant Sportradar s'il existe, sinon équipes + heure."""

    def __init__(self):
        self.events: dict[str, dict] = {}      # id commun → {home, away, start, league}
        self.by_radar: dict[str, str] = {}

    def resolve(self, ev: dict, league: str, create: bool = True) -> str | None:
        """Identifiant commun du match ; s'il est inconnu, le crée, ou renvoie None avec `create=False`."""
        start = _utc(ev["startTime"])
        radar = str(ev.get("betradarId") or "")
        if radar and radar in self.by_radar:
            return self.by_radar[radar]
        for eid, e in self.events.items():
            if e["league"] == league and abs((e["start"] - start).total_seconds()) <= 3 * 3600 \
                    and same_team(ev.get("home", ""), e["home"]) and same_team(ev.get("away", ""), e["away"]):
                if radar:
                    self.by_radar[radar] = eid
                return eid
        if not create:
            return None
        eid = f"m:{radar}" if radar else f"m:{league}:{norm(ev.get('home'))}:{norm(ev.get('away'))}:{start:%Y%m%d}"
        self.events[eid] = {"home": ev.get("home", ""), "away": ev.get("away", ""), "start": start, "league": league}
        if radar:
            self.by_radar[radar] = eid
        return eid
