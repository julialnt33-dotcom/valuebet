"""Betclic, pages publiques : liste des matchs d'une compétition (1N2, date, heure) et page de chaque match (tous les
types de paris affichés d'emblée), traduites au format interne de ValueBet.

Les pages de Betclic sont rendues côté serveur : sans compte ni JavaScript, la page d'un match contient la quinzaine de
marchés de l'onglet « Le Top » (résultat, double chance, nombre de buts du match et de chaque équipe, les 2 équipes
marquent, écart de buts, résultat de chaque mi-temps, score exact, buteurs…). Le robots.txt de Betclic n'exclut que
les adresses avec « ? » : elles ne sont jamais utilisées.

Chaque bloc est lu de façon générique (titre, en-têtes de colonnes, lignes avec libellé et cotes), puis traduit par
type de pari. Un bloc dont un libellé n'est pas compris est ignoré en entier, et un marché complet dont la marge est
impossible (somme des 1/cote hors de 1,00–1,30) aussi : rien n'est deviné.
"""
from __future__ import annotations

import html as _html
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..boards import player_key
from ..teams import same_team

BOOK = "betclic"
BASE = "https://www.betclic.fr"
PARIS = ZoneInfo("Europe/Paris")
# Numéro de chaque compétition chez Betclic (vérifiés le 15 décembre 2026 : Betclic redirige « …-c<numéro> » vers la page)
PAGES = {
    "soccer_france_ligue_one": "ligue-1-mcdonald-s-c4", "soccer_france_ligue_two": "ligue-2-bkt-c19",
    "soccer_epl": "angl-premier-league-c3", "soccer_spain_la_liga": "espagne-laliga-c7",
    "soccer_italy_serie_a": "italie-serie-a-c6", "soccer_germany_bundesliga": "allemagne-bundesliga-c5",
    "soccer_uefa_champs_league": "ligue-des-champions-c8", "soccer_uefa_europa_league": "ligue-europa-c3453",
    "soccer_uefa_europa_conference_league": "ligue-conference-c28946",
    "soccer_spain_copa_del_rey": "espagne-coupe-du-roi-c47", "soccer_france_coupe_de_france": "coupe-de-france-c36",
    "soccer_england_efl_cup": "angleterre-efl-cup-c41", "soccer_italy_coppa_italia": "italie-coupe-c50",
    "soccer_netherlands_eredivisie": "pays-bas-eredivisie-c21", "soccer_portugal_primeira_liga": "liga-betclic-c32",
    "soccer_efl_champ": "angl-championship-c28",
}
# Autres compétitions : reconnues par motif dans les liens des pages lues (accueil football, Top européen…)
PATTERNS = {
    "soccer_spl": r"^ecosse-premiership",
    "soccer_greece_super_league": r"^grece-super-league",
    "soccer_spain_segunda_division": r"^espagne-laliga-2|^espagne-laliga-hypermotion|^espagne-liga-2",
    "soccer_italy_serie_b": r"^italie-serie-b",
    "soccer_germany_bundesliga2": r"^allemagne-bundesliga-2|^allemagne-2-bundesliga",
    "soccer_fa_cup": r"^angl[a-z.]*-fa-cup|^angleterre-fa-cup|^angl[a-z.]*-cup-fa",
    "soccer_germany_dfb_pokal": r"^allemagne-coupe|^allemagne-dfb",
    "soccer_belgium_first_div": r"^belgique-(?:pro-league|jupiler|first|division-1)",
    "soccer_turkey_super_league": r"^turquie-super-lig",
}
HUB = [f"{BASE}/football-sfootball", f"{BASE}/football-sfootball/top-football-europeen-p0"]
COMP_LINK = re.compile(r'href="(?:https://www\.betclic\.fr)?/football-sfootball/([a-z0-9\-]+-c\d+)(?:["/#])')
MATCH_LINK = re.compile(r'href="((?:https://www\.betclic\.fr)?/football-sfootball/[a-z0-9\-]+-c\d+/[a-z0-9\-]+-m\d+)"')
MONTHS = {"janv": 1, "fevr": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6, "juil": 7, "aout": 8, "sept": 9, "oct": 10,
          "nov": 11, "dec": 12}


def url(path: str) -> str:
    return f"{BASE}/football-sfootball/{path}"


def _odds(s: str) -> float | None:
    try:
        v = float(s.replace("\xa0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None
    return v if 1.0 < v < 1000 else None


def _txt(s: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _line(s: str) -> str:
    return f"{float(s.replace(',', '.').replace('+', '')):g}"


def _clean(page: str) -> str:
    """Nom long coupé en deux (partie visible + partie masquée) : recollé."""
    page = page.replace("<!---->", "")
    return re.sub(r'(<span class="ellipsis"[^>]*>)([^<]*)</span><span class="clip"[^>]*>([^<]*)</span>', r"\1\2\3</span>", page)


def competitions(page: str) -> dict[str, str]:
    """{compétition: chemin Betclic} reconnus par motif dans les liens d'une page (numéros déjà connus exceptés)."""
    out = {}
    for slug in {m[1] for m in COMP_LINK.finditer(page)}:
        for lg, pat in PATTERNS.items():
            if re.search(pat, slug):
                out.setdefault(lg, slug)
    return out


# ---------------------------------------------------------------- page d'une compétition (liste des matchs)

def _day(title: str, today: date) -> date | None:
    t = _plain(title)
    if t.startswith("aujourd"):
        return today
    if t.startswith("demain"):
        return today + timedelta(days=1)
    m = re.search(r"(\d{1,2})\s*/\s*(\d{1,2})", title) or None
    if m:
        d, mo = int(m[1]), int(m[2])
    else:
        m = re.search(r"(\d{1,2})\s+([a-z]+)", t)
        mo = next((v for k, v in MONTHS.items() if m and m[2].startswith(k)), None)
        if not m or not mo:
            return None
        d = int(m[1])
    for y in (today.year, today.year + 1, today.year - 1):
        try:
            c = date(y, mo, d)
        except ValueError:
            return None
        if -2 <= (c - today).days <= 200:
            return c
    return None


def parse_competition(page: str, now: datetime | None = None) -> list[dict]:
    """Matchs à venir d'une page de compétition : [{home, away, startTime (UTC), url, odds (1, N, 2) ou None}]."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    today = now.replace(tzinfo=timezone.utc).astimezone(PARIS).date()
    page = _clean(page)
    marks = [(m.start(), "day", _txt(m[1])) for m in re.finditer(r'class="groupEvents_headTitle[^"]*"[^>]*>(.*?)</', page, re.S)]
    marks += [(m.start(), "card", m[1]) for m in re.finditer(r'<a[^>]*class="cardEvent"[^>]*href="([^"]+)"', page)]
    marks += [(m.start(), "card", m[1]) for m in re.finditer(r'<a[^>]*href="([^"]+)"[^>]*class="cardEvent"', page)]
    marks.sort()
    out, day, seen = [], None, set()
    for i, (pos, kind, val) in enumerate(marks):
        if kind == "day":
            day = _day(val, today)
            continue
        if day is None or val in seen:
            continue
        seen.add(val)
        end = next((p for p, k, _ in marks[i + 1:] if p > pos), len(page))
        c = page[pos:end]
        h = re.search(r'contestant-1-label"[^>]*>(.*?)</', c, re.S)
        a = re.search(r'contestant-2-label"[^>]*>(.*?)</', c, re.S)
        hr = re.search(r'scoreboard-hour"[^>]*>\s*(\d{1,2}):(\d{2})\s*<', c)
        if not h or not a or not hr:
            continue                    # match en cours (score affiché) ou présentation inconnue
        start = datetime(day.year, day.month, day.day, int(hr[1]), int(hr[2]), tzinfo=PARIS)
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
        labels = [_txt(x) for x in re.findall(r'data-qa="odds-label"[^>]*>(.*?)</bc-button-label>', c, re.S)]
        vals = [_odds(_txt(x)) for x in re.findall(r'data-qa="odds-value"[^>]*>(.*?)</', c, re.S)]
        odds = tuple(vals) if len(vals) == 3 and all(vals) and len(labels) == 3 and _plain(labels[1]) == "nul" else None
        if odds and not 1.0 <= sum(1 / o for o in odds) <= 1.3:
            odds = None
        link = val if val.startswith("http") else BASE + val
        aria = re.search(r'aria-label="([^"]+)"', page[max(0, pos - 400):pos + 600])
        full = [x.strip() for x in _html.unescape(aria[1]).split(" - ")] if aria else []
        names = tuple(full) if len(full) == 2 else (labels[0], labels[2]) if odds else ()
        out.append({"home": _txt(h[1]), "away": _txt(a[1]), "startTime": start.isoformat() + "+00:00", "url": link, "odds": odds,
                    "names": names})
    return out


# ---------------------------------------------------------------- page d'un match (tous les marchés affichés)

TOKEN = re.compile(r'class="(marketBox_label|marketBox_bodyTitle|marketBox_itemValue|ellipsis|btn_label)"[^>]*>(.*?)</', re.S)


def boxes(page: str) -> list[dict]:
    """Blocs de la page : [{title, cols: [en-têtes], rows: [{group, label, odds: [cotes]}]}]."""
    page = _clean(page)
    parts = re.split(r'class="marketBox(?: is-[A-Za-z]+)*"', page)
    out = []
    for s in parts[1:]:
        s = s.split("sports-markets-single-market")[0]
        t = re.search(r'class="marketBox_headTitle"[^>]*>(.*?)</h2>', s, re.S)
        if not t:
            continue
        cols, rows, group = [], [], ""
        for kind, raw in TOKEN.findall(s):
            v = _txt(raw)
            if not v:
                continue
            if kind == "marketBox_itemValue":
                cols.append(v)
            elif kind == "marketBox_bodyTitle":
                group = v
            elif kind in ("marketBox_label", "ellipsis"):
                rows.append({"group": group, "label": v, "odds": []})
            elif rows and _odds(v):
                rows[-1]["odds"].append(_odds(v))
        out.append({"title": _txt(t[1]), "cols": cols, "rows": [r for r in rows if r["odds"]]})
    return out


class Unknown(Exception):
    """Libellé non compris : le bloc entier est ignoré."""


def _side(name: str, names: dict[str, tuple]) -> str | None:
    n = _plain(name)
    if n in ("nul", "match nul", "n"):
        return "DRAW"
    hit = [s for s, al in names.items() if any(n == _plain(x) for x in al if x)]
    if len(hit) == 1:
        return hit[0]
    hit = [s for s, al in names.items() if any(x and same_team(name, x) for x in al)]
    return hit[0] if len(hit) == 1 else None


SKIP = re.compile(r"(?i)qualification|early ?win|avance ou gagne|extra gains|double chance buteur|ou son rempla|"
                  r"buts? dans le match|corner|carton|tir|passe|minute|1er but|dernier but|prochain|mycombi|"
                  r"choisis|bons plans|remplaçant|combin")


def _one(box: dict, names: dict[str, tuple]) -> list[tuple]:
    title = re.sub(r"\s*\((?:t\. ?rég|tps rég)\.?\)", "", box["title"]).strip()
    base = re.split(r"\s+-\s+", title)[0].strip().lower()
    tail = re.split(r"\s+-\s+", title, maxsplit=1)[1] if " - " in title else ""
    out = []

    def add(market, period, line, outcome, label, odds):
        out.append((market, period, line, outcome, label, odds))

    for r in box["rows"]:
        lab, odds = r["label"], r["odds"]
        if base == "résultat du match":
            s = _side(lab, names)
            if s is None:
                raise Unknown(lab)
            add("MATCH_RESULT", "FULL_TIME", "", s, f"Résultat : {lab}", odds[0])
        elif base == "résultat" and box["cols"]:
            s = _side(lab, names)
            if s is None or len(odds) != len(box["cols"]):
                raise Unknown(lab)
            for col, o in zip(box["cols"], odds):
                per = "FIRST_HALF" if col.startswith("1") else "SECOND_HALF" if col.startswith("2") else None
                if per is None:
                    raise Unknown(col)
                add("MATCH_RESULT", per, "", s, f"Résultat {col} : {lab}", o)
        elif base == "double chance":
            p = [x.strip() for x in re.split(r"\s+ou\s+", lab)]
            sides = tuple(_side(x, names) for x in p)
            key = {("HOME", "DRAW"): "HOME_DRAW", ("DRAW", "AWAY"): "DRAW_AWAY", ("HOME", "AWAY"): "HOME_AWAY"}.get(sides)
            if len(p) != 2 or key is None:
                raise Unknown(lab)
            add("DOUBLE_CHANCE", "FULL_TIME", "", key, f"Double chance : {lab}", odds[0])
        elif base in ("nombre total de buts", "total de buts"):
            m = re.fullmatch(r"([+-]) de (\d+[.,]5)", lab)
            if not m:
                raise Unknown(lab)
            market = "OVER_UNDER"
            if tail:
                s = _side(tail, names)
                if s not in ("HOME", "AWAY"):
                    raise Unknown(tail)
                market = f"{s}_OVER_UNDER"
            ou = "OVER" if m[1] == "+" else "UNDER"
            add(market, "FULL_TIME", _line(m[2]), ou,
                f"{'Buts ' + tail + ' : ' if tail else 'Nombre de buts : '}{'Plus' if ou == 'OVER' else 'Moins'} de {m[2]}", odds[0])
        elif base == "les 2 équipes marquent":
            k = {"oui": "YES", "non": "NO"}.get(lab.lower())
            if k is None:
                raise Unknown(lab)
            add("BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", k, f"Les 2 équipes marquent : {lab}", odds[0])
        elif base == "score exact":
            m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", lab)
            if not m:
                raise Unknown(lab)
            add("CORRECT_SCORE", "FULL_TIME", "", f"s:{m[1]}-{m[2]}", f"Score exact : {m[1]}-{m[2]}", odds[0])
        elif base == "écart de buts":
            m = re.fullmatch(r"(.+?) ne perd pas(?: ou perd de (\d+) buts? (exactement|ou -))?", lab)
            if m:
                s = _side(m[1], names)
                if s not in ("HOME", "AWAY"):
                    raise Unknown(lab)
                if not m[2]:
                    add("DOUBLE_CHANCE", "FULL_TIME", "", "HOME_DRAW" if s == "HOME" else "DRAW_AWAY",
                        f"Double chance : {m[1]} ou Nul", odds[0])
                else:               # ne perd pas, ou perd de k buts au plus : handicap +k,5
                    k = int(m[2])
                    if m[3] == "exactement" and k != 1:
                        raise Unknown(lab)
                    add("ASIAN_HANDICAP", "FULL_TIME", f"{k + 0.5:g}", s, f"Handicap : {m[1]} +{k},5", odds[0])
                continue
            m = re.fullmatch(r"(.+?) gagne de (\d+) buts? (exactement|ou \+)", lab)
            s = _side(m[1], names) if m else None
            if s not in ("HOME", "AWAY"):
                raise Unknown(lab)
            plus = m[3] != "exactement"
            add("WINNING_MARGIN", "FULL_TIME", "", f"n:{_plain(m[1])} gagne de {m[2]} buts {'ou plus' if plus else 'exactement'}",
                f"Écart de buts : {lab}", odds[0])
        elif base == "buteur":
            if not player_key(lab):
                raise Unknown(lab)
            add("ANYTIME_GOALSCORER", "FULL_TIME", "", f"p:{player_key(lab)}", f"Buteur : {lab}", odds[0])
        else:
            return []
    return out


COMPLETE = {"MATCH_RESULT": 3, "DOUBLE_CHANCE": None, "BOTH_TEAMS_TO_SCORE": 2}


def _sane(rows: list[tuple]) -> list[tuple]:
    """Écarte un marché complet dont la marge est impossible (lecture faussée) : 1N2, oui/non, plus/moins d'une ligne."""
    groups: dict[tuple, list] = {}
    for r in rows:
        if r[0] in ("MATCH_RESULT", "BOTH_TEAMS_TO_SCORE") or r[0].endswith("OVER_UNDER"):
            groups.setdefault((r[0], r[1], r[2]), []).append(r)
    bad = set()
    for k, g in groups.items():
        need = 3 if k[0] == "MATCH_RESULT" else 2
        if len(g) == need and not 1.0 <= sum(1 / r[5] for r in g) <= 1.3:
            bad.add(k)
    return [r for r in rows if (r[0], r[1], r[2]) not in bad]


def parse_event(page: str, home: str, away: str, names: tuple = ()) -> list[tuple]:
    """Tous les paris compris d'une page de match : [(market, period, line, outcome, libellé, cote)], sans doublon.
    `names` : noms longs du domicile et de l'extérieur (boutons du 1N2), s'ils diffèrent de ceux de la carte."""
    al = {"HOME": (home, *(names[:1] or ())), "AWAY": (away, *(names[1:2] or ()))}
    bx = boxes(page)
    main = next((b for b in bx if b["title"].lower().startswith("résultat du match")), None)
    if main and len(main["rows"]) == 3 and _plain(main["rows"][1]["label"]) == "nul":       # noms exacts de la page
        al = {"HOME": (*al["HOME"], main["rows"][0]["label"]), "AWAY": (*al["AWAY"], main["rows"][2]["label"])}
    seen, out = set(), []
    for b in bx:
        if SKIP.search(b["title"]):
            continue
        try:
            rows = _one(b, al)
        except (Unknown, ValueError, TypeError, IndexError):
            continue
        for r in rows:
            if r[:4] not in seen:
                seen.add(r[:4])
                out.append(r)
    return _sane(out)
