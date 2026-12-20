"""Onglet « Cotes boostées » : chaque boost publié est traduit, chiffré et jugé.

1. Lecture (`parse`) : le texte du bookmaker devient une liste de conditions exactes, match par match. Tout le texte doit
   être compris ; sinon le boost est affiché comme non analysé, jamais deviné.
2. Vraie chance (`price`) : somme des scores possibles (1re × 2e mi-temps) qui remplissent toutes les conditions. Les
   conditions liées sont calculées ensemble (« gagne » et « plus de 2,5 buts »), jamais multipliées. Référence : scores
   reconstitués à partir de Pinnacle ; nos statistiques (OddsMaker, ou Elo sur le résultat en coupe d'Europe) donnent
   un deuxième avis et pèsent dans la chance retenue. Buteurs : cotes des bookmakers français, marge retirée.
3. Verdict (`judge`) : à jouer seulement si la cote boostée garde au moins 2 % d'avantage avec une chance prudente.
   Mise : Kelly/4 sur cette chance prudente, 2,5 % de la bankroll au plus.
4. Suivi : chaque boost est enregistré puis vérifié après le match quand le score suffit à le régler.
"""
from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from datetime import datetime, timedelta
from statistics import median

import numpy as np

from . import db
from .boost_tool import SCORER_KEEP, scorers
from .teams import same_team

log = logging.getLogger("valuebet.boosts")
NAMES = {"betclic": "Betclic", "winamax": "Winamax", "unibet-fr": "Unibet"}
HORIZON_D = 4
CAP, KELLY, MIN_EDGE, MAX_EDGE, MAX_EDGE_OLD, MIN_STAKE = 0.025, 0.25, 0.02, 0.35, 1.0, 0.002
# incertitude selon la référence, comme dans l'outil manuel de l'onglet. « marché » : bourse Smarkets et Pinnacle en temps réel. Le
# 20 décembre 2026, la grille des scores y reproduisait les prix cotés à un demi-point près.
SIGMA = {"marché": 0.06, "Pinnacle": 0.10, "OddsMaker": 0.20, "Elo": 0.25, "modèle de buts": 0.25}
MARKET = ("marché", "Pinnacle")
# poids de nos statistiques face au marché (qui compte pour 1). Ramené de 0,25 à 0,05 le 20 décembre 2026 : sur 12 442 matchs, les
# ajouter au marché n'améliore rien de mesurable
W_STATS = {"OddsMaker": 0.05, "Elo": 0.03}
RESULT = {"res", "nodraw", "dc", "mrg"}            # seules conditions où le modèle Elo a été validé
LEAGUE_WORDS = {
    # les noms les plus précis d'abord : « 2. bundesliga » avant « bundesliga », « bundesliga » et « laliga 2 » avant « liga »
    "ligue des champions": "soccer_uefa_champs_league", "champions league": "soccer_uefa_champs_league",
    "ligue europa conférence": "soccer_uefa_europa_conference_league", "ligue conférence": "soccer_uefa_europa_conference_league",
    "conference league": "soccer_uefa_europa_conference_league",
    "ligue europa": "soccer_uefa_europa_league", "europa league": "soccer_uefa_europa_league",
    "coupe du roi": "soccer_spain_copa_del_rey", "copa del rey": "soccer_spain_copa_del_rey",
    "coupe d'italie": "soccer_italy_coppa_italia", "coppa italia": "soccer_italy_coppa_italia",
    "efl cup": "soccer_england_efl_cup", "carabao": "soccer_england_efl_cup", "fa cup": "soccer_fa_cup",
    "coupe de france": "soccer_france_coupe_de_france", "coupe d'allemagne": "soccer_germany_dfb_pokal",
    "dfb pokal": "soccer_germany_dfb_pokal", "2. bundesliga": "soccer_germany_bundesliga2",
    "bundesliga": "soccer_germany_bundesliga", "championship": "soccer_efl_champ", "eredivisie": "soccer_netherlands_eredivisie",
    "liga portugal": "soccer_portugal_primeira_liga", "laliga 2": "soccer_spain_segunda_division",
    "serie b": "soccer_italy_serie_b", "süper lig": "soccer_turkey_super_league", "super lig": "soccer_turkey_super_league",
    "ligue 1": "soccer_france_ligue_one", "ligue 2": "soccer_france_ligue_two", "premier league": "soccer_epl",
    "liga": "soccer_spain_la_liga", "serie a": "soccer_italy_serie_a"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_boosts (id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT, title TEXT, text TEXT, odds REAL,
  old REAL, max_stake INTEGER, start TEXT, legs TEXT, why TEXT, prob REAL, prob_low REAL, value REAL, value_low REAL,
  stake_pct REAL, verdict TEXT, details TEXT, first_at TEXT, seen_at TEXT, notified INTEGER DEFAULT 0, result REAL,
  settled_at TEXT, UNIQUE(book, title, text));
"""




def prepare(con) -> None:
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(c_boosts)")}
    for col in ("gone_at TEXT", "sent_at TEXT", "sent_odds REAL", "sent_stake REAL", "dropped INTEGER DEFAULT 0"):
        if col.split()[0] not in have:
            con.execute(f"ALTER TABLE c_boosts ADD COLUMN {col}")


# ------------------------------------------------------------------ lecture du texte
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("’", "'")
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    s = re.sub(r"\.(?!\d)", " ", s)
    s = re.sub(r"mi[- ]?temps|\bmt\b", "mitemps", s)
    s = re.sub(r"\b(premiere|1ere|1re)\b|\b(?:premier|1er)\b(?= mitemps)", "1ere", s)
    s = re.sub(r"\b(seconde|deuxieme|2eme|2nde|2de)\b", "2eme", s)
    s = re.sub(r"\bperiode\b", "mitemps", s)
    for w, d in (("deux", "2"), ("trois", "3"), ("quatre", "4"), ("premier", "1er")):
        s = re.sub(rf"\b{w}\b", d, s)
    s = re.sub(r"\bun but\b", "1 but", s)
    s = re.sub(r"\+ de\b", "plus de", s)
    s = re.sub(r"\(ou (?:son|leur) remplacants?\)|\bou (?:son|leur) remplacants?\b", "", s)      # ignoré : chance un peu sous-estimée
    return re.sub(r"\s+", " ", s).strip(" .")


PER = r"(?: (?:en|lors de|a|dans|durant|pendant)(?: la)? (1ere|2eme) mitemps(?: du match)?)?"
END = r"(?: (?:dans|lors de|lors du|sur) (?:le |ce )?match)?"
SEP = re.compile(r"^(?:\s*,?\s*(?:et|avec|\+|&)\s+(?:que |il y a )?|\s*,\s*)")


def _rules():
    T, P = r"@([ha])", r"@p(\d+)"
    per = {"1ere": 1, "2eme": 2, None: 0}
    side = lambda x: "H" if x == "h" else "A"
    return [(re.compile("^" + a), b) for a, b in (
        (r"@[ha] ou @[ha] gagne(?: le match)?", lambda m: {"t": "nodraw"}),
        (T + r" gagne(?: le match)?(?: sur le score(?: de)?)? (\d ?- ?\d(?:(?:,| ou|, ou) \d ?- ?\d)*)",
         lambda m: {"t": "scores", "team": side(m[1]), "v": [sorted(map(int, re.findall(r"\d", x)), reverse=True)
                                                             for x in re.findall(r"\d ?- ?\d", m[2])]}),
        (T + r" gagne(?: le match)? (?:par|avec|de) (?:au moins (\d) buts? d'ecart|(\d) buts? d'ecart ou plus|(\d) buts? ou plus d'ecart|plus de (\d)\.5 buts? d'ecart)",
         lambda m: {"t": "mrg", "team": side(m[1]), "by": int(m[2] or m[3] or m[4] or int(m[5]) + 1)}),
        (T + r" gagne(?: le match)? (?:sans (?:prendre|encaisser)(?: de| le moindre| aucun)? buts?|a zero|en clean sheet)",
         lambda m: {"t": "nil", "team": side(m[1])}),
        (T + r" gagne (?:a la mitemps et (?:a la fin du match|en fin de match|le match)|la 1ere mitemps et le match|mitemps ?(?:et|/) ?fin de match)",
         lambda m: {"t": "htft", "team": side(m[1])}),
        (T + r" (?:gagne|mene) a la mitemps", lambda m: {"t": "wh", "team": side(m[1]), "half": 1}),
        (T + r" gagne (?:au moins )?(?:une|l'une) des 2 mitemps|^" + T + r" gagne au moins une mitemps",
         lambda m: {"t": "weh", "team": side(m[1] or m[2])}),
        (T + r" gagne (?:les|chacune des) 2 mitemps", lambda m: {"t": "wbh", "team": side(m[1])}),
        (T + r" gagne la (1ere|2eme) mitemps", lambda m: {"t": "wh", "team": side(m[1]), "half": per[m[2]]}),
        (T + r" gagne(?: le match)?" + END, lambda m: {"t": "res", "v": "HOME" if m[1] == "h" else "AWAY"}),
        (T + r" (?:ne perd pas|ou (?:match )?nul)", lambda m: {"t": "dc", "v": "HOME_DRAW" if m[1] == "h" else "DRAW_AWAY"}),
        (r"(?:match nul|le match se termine sur un (?:match )?nul)", lambda m: {"t": "res", "v": "DRAW"}),
        (T + r" marque dans (?:les|chacune des) 2 mitemps", lambda m: {"t": "sbh", "team": side(m[1])}),
        (T + r" marque le 1er but(?: du match)?", lambda m: {"t": "first", "team": side(m[1])}),
        (T + r" marque (?:au moins (\d) buts?|(\d) buts? ou (?:plus|\+)|plus de (\d)\.5 buts?|(1) but)" + PER,
         lambda m: {"t": "team", "team": side(m[1]), "side": "OVER",
                    "line": (int(m[4]) + 0.5) if m[4] else int(m[2] or m[3] or m[5]) - 0.5, "half": per[m[6]]}),
        (T + r" marque" + PER + r"(?= et |,|$)", lambda m: {"t": "team", "team": side(m[1]), "side": "OVER", "line": 0.5, "half": per[m[2]]}),
        (T + r" (?:n'encaisse pas(?: de but)?|garde sa cage inviolee)",
         lambda m: {"t": "team", "team": "A" if m[1] == "h" else "H", "side": "UNDER", "line": 0.5, "half": 0}),
        (r"(?:les 2 equipes marquent|chaque equipe marque) (?:au moins 1 but )?dans (?:les|chacune des) 2 mitemps", lambda m: {"t": "bbh"}),
        (r"(?:les 2 equipes marquent|chaque equipe marque)(?: au moins 1 but)?" + PER, lambda m: {"t": "btts", "half": per[m[1]]}),
        (r"(?:il y a )?(plus|moins) (?:de |d')?(\d\.5) buts?" + END + PER,
         lambda m: {"t": "tot", "side": "OVER" if m[1] == "plus" else "UNDER", "line": float(m[2]), "half": per[m[3]]}),
        (r"(?:il y a )?(?:au moins (\d) buts?|(\d) buts? ou (?:plus|\+))" + END + PER,
         lambda m: {"t": "tot", "side": "OVER", "line": int(m[1] or m[2]) - 0.5, "half": per[m[3]]}),
        (r"(?:il y a )?\+ ?(\d\.5) buts?" + END + PER, lambda m: {"t": "tot", "side": "OVER", "line": float(m[1]), "half": per[m[2]]}),
        (P + r" marque le 1er but(?: du match)?|^" + P + r" (?:est )?1er buteur", lambda m: {"t": "pq", "p": int(m[1] or m[2]), "m": "FIRST_GOALSCORER"}),
        (P + r" (?:marque ou (?:fait|delivre|donne) une passe decisive|est decisif|decisif|marque ou passe)(?: \(but ou passe(?: decisive)?\))?",
         lambda m: {"t": "pq", "p": int(m[1]), "m": "PLAYER_TO_SCORE_OR_ASSIST"}),
        (P + r" (?:fait|delivre|donne) (?:au moins )?une passe decisive", lambda m: {"t": "pq", "p": int(m[1]), "m": "PLAYER_TO_ASSIST"}),
        (P + r" marque (?:au moins (\d) buts?|(\d) buts? ou (?:plus|\+)|(?:un )?(double)|(?:un )?(triple)|(1) but)" + END,
         lambda m: {"t": "pl", "p": int(m[1]), "n": 2 if m[4] else 3 if m[5] else int(m[2] or m[3] or m[6])}),
        (P + r" ou " + P + r" marque" + END + r"(?= et |,|$)", lambda m: {"t": "por", "p": [int(m[1]), int(m[2])]}),
        (P + r" (?:marque|buteur)" + END + r"(?= et |,|$)", lambda m: {"t": "pl", "p": int(m[1]), "n": 1}),
        (r"(?:son equipe|@mine) gagne(?: le match)?", lambda m: {"t": "mine"}),
    )]


RULES = _rules()


def clauses(s: str) -> list[dict] | None:
    """Découpe un texte déjà balisé (@h, @a, @p0…) en conditions. None si une partie n'est pas comprise."""
    out, subject = [], None
    s = s.strip()
    while s:
        hit = None
        for cand in ([s] + ([f"{subject} {s}"] if subject and not s.startswith("@") else [])):
            for rx, build in RULES:
                m = rx.match(cand)
                if m and (m.end() == len(cand) or SEP.match(cand[m.end():])) and (hit is None or m.end() > hit[0].end()):
                    hit = (m, build, cand)
            if hit:
                break
        if not hit:
            return None
        m, build, cand = hit
        out.append(build(m))
        sub = re.match(r"@(?:[ha]|p\d+)(?= )", cand)
        subject = sub[0] if sub else subject
        rest = cand[m.end():]
        sep = SEP.match(rest)
        s = rest[sep.end():].strip() if sep else ""
        if sep and not s:
            return None
    return out or None


def _tag(text: str, pairs: list[tuple[str, str]]) -> str:
    """Remplace les noms (les plus longs d'abord) par leur balise."""
    for name, tag in sorted(pairs, key=lambda x: -len(x[0])):
        if len(name) >= 3:
            text = re.sub(rf"(?<![a-z0-9@]){re.escape(name)}(?![a-z0-9])", tag, text)
    return text


def split_title(title: str) -> tuple[str, str] | None:
    parts = re.split(r"\s+(?:-|–|vs\.?)\s+", title.strip())
    return (parts[0], parts[1]) if len(parts) == 2 and all(parts) else None


class Matches:
    """Matchs à venir des compétitions suivies, retrouvés par leurs équipes."""

    def __init__(self, events: dict, now: datetime, prefer=()):
        end = now + timedelta(days=HORIZON_D)
        self.ev = {k: e for k, e in events.items() if now < e["start"] < end}
        self.prefer = set(prefer)           # matchs dont on connaît les chances : choisis en premier s'il y a un doublon

    def _pick(self, ids: list[str]) -> str | None:
        ids = [i for i in ids if i in self.prefer] or ids
        return min(ids, key=lambda i: self.ev[i]["start"]) if ids else None

    def pair(self, home: str, away: str, start: str | None = None) -> str | None:
        ids = [i for i, e in self.ev.items() if same_team(home, e["home"]) and same_team(away, e["away"])
               and (not start or abs((e["start"] - datetime.fromisoformat(start)).total_seconds()) <= 3 * 3600)]
        return self._pick(ids)

    def team(self, name: str, league: str | None, start: str | None) -> tuple[str, str] | None:
        """(match, "H"/"A") d'une équipe citée seule ; None si plusieurs matchs différents conviennent."""
        hits = []
        for i, e in self.ev.items():
            if (league and e["league"] != league) or (start and abs((e["start"] - datetime.fromisoformat(start)).total_seconds()) > 12 * 3600):
                continue
            s = "H" if same_team(name, e["home"]) else "A" if same_team(name, e["away"]) else None
            if s:
                hits.append((i, s))
        known = [h for h in hits if h[0] in self.prefer] or hits
        if len({self.ev[i]["start"] for i, _ in known}) != 1 or len({s for _, s in known}) != 1 \
                or len({norm(self.ev[i]["home" if s == "H" else "away"]) for i, s in known}) != 1:
            return None
        return known[0]


GROUP = r"(?:(?:le|la|les|ce|cette|ces) )?(?:trio|duo|quatuor|liste|\d joueurs|joueurs)(?: suivante?s?)? ?:? ?"
SCORERS = [(re.compile(rx), k) for rx, k in (
    (r"^au moins (?P<k>\d) (?:joueurs?|buteurs?) marquent? (?:dans|parmi) " + GROUP + r"(?P<names>.+)$", None),
    (r"^au moins (?P<k>\d) (?:des|parmi les) joueurs suivants marquent? ?:? ?(?P<names>.+)$", None),
    (r"^(?P<names>.+?) (?:marquent|(?:sont )?buteurs)(?: chacun)?(?: (?:au moins )?1 but)?(?: (?:dans|lors de) (?:le match|leurs? matchs?(?: respectifs?)?))?$", "tous"),
    (r"^(?P<names>.+?) (?:marque|(?:est )?buteur)(?: (?:au moins )?1 but)?$", "un"))]
IN_HALF = re.compile(r" (?:en|lors de|dans|durant|pendant)(?: la)? (1ere|2eme) mitemps\b")


def _player(name: str, ids: list[str], players) -> tuple[str, str] | None:
    """(match, joueur) d'un buteur coté, par son nom complet, « K. Mbappé » ou son nom seul. None au moindre doute."""
    w, full, part = name.split(), set(), set()
    for e in ids:
        for p in players(e):
            n = norm(p["name"]).split()
            if n == w:
                full.add((e, p["k"]))
            elif w and n[-1] == w[-1] and len(w[-1]) >= 4 and (len(w) == 1 or (len(w) == 2 and len(w[0]) == 1 and n[0][0] == w[0])):
                part.add((e, p["k"]))
    hit = full or part
    return next(iter(hit)) if len(hit) == 1 else None


def parse_scorers(text: str, ids: list[str], players) -> list[dict] | None:
    """Plusieurs buteurs, d'un même match ou non : « au moins 2 joueurs marquent dans le trio A/B/C », « A et B marquent »…"""
    text = re.sub(r"[\s(,-]*rembourse.*$", "", text).strip()
    h = IN_HALF.search(text)
    half, text = ({"1ere": 1, "2eme": 2}[h[1]], IN_HALF.sub("", text, count=1)) if h else (0, text)
    for rx, kind in SCORERS:
        m = rx.match(text)
        if not m:
            continue
        names = [x.strip() for x in re.split(r" ?/ ?|, ?(?:et |ou )?| ou " if kind == "un" else r" ?/ ?|, ?(?:et |ou )?| et ", m["names"]) if x.strip()]
        found = [_player(x, ids, players) for x in names]
        k = {"tous": len(names), "un": 1}.get(kind) or int(m["k"])
        if len(names) < (1 if half else 2) or None in found or len(set(found)) != len(found) or not 1 <= k <= len(names):
            continue
        events = list(dict.fromkeys(e for e, _ in found))       # le calcul est porté par le premier match, les autres servent aux dates
        return [{"event": e, "conds": [{"t": "kpl", "k": k, "p": [list(f) for f in found], "half": half}] if not i else []} for i, e in enumerate(events)]
    return None


def parse(b: dict, matches: Matches, players) -> tuple[list[dict] | None, str]:
    """([{event, conds}], "") ou (None, raison). `players(event)` : buteurs cotés [{k, name, p}]."""
    text, pair = norm(b["text"]), split_title(b["title"])
    if re.search(r"\b(pts|points|rebonds|sets?|aces|essais?|paniers?|jeux|prol|tab)\b", text):
        return None, "autre sport que le football"
    # plusieurs matchs cités : « … lors des matchs suivants : A - B et C - D »
    m = re.match(r"^(.*?)(?: lors| dans)? (?:des|de chacun des|chacun des) matchs suivants ?: ?(.+)$", text)
    if m:
        games = [g for g in re.split(r", | et (?=[^,]* - )", m[2]) if g.strip()]
        legs = []
        for g in games:
            t = split_title(g)
            eid = matches.pair(*t) if t else None
            if eid is None:
                return None, "match d'une compétition non suivie"
            c = clauses(m[1].strip())
            if c is None:
                return None, "type de pari pas encore couvert"
            legs.append({"event": eid, "conds": c})
        return legs, ""
    if pair:
        eid = matches.pair(*pair, b.get("start"))
        if eid is None:
            return None, "match d'une compétition non suivie"
        e = matches.ev[eid]
        tags = [(norm(pair[0]), "@h"), (norm(pair[1]), "@a"), (norm(e["home"]), "@h"), (norm(e["away"]), "@a")]
        P = players(eid)
        group = parse_scorers(text, [eid], players)
        if group:
            return group, ""
        last = {}
        for i, p in enumerate(P):
            n = norm(p["name"])
            tags.append((n, f"@p{i}"))
            last.setdefault(n.split()[-1], set()).add(i)
        tags += [(n, f"@p{min(i)}") for n, i in last.items() if len(i) == 1 and len(n) >= 4]
        c = clauses(_tag(text, tags))
        if c is None:
            return None, "type de pari pas encore couvert"
        for x in c:                          # l'indice du joueur devient son identifiant, stable d'un relevé à l'autre
            if "p" in x:
                x["p"] = [P[i]["k"] for i in x["p"]] if isinstance(x["p"], list) else P[x["p"]]["k"]
        return [{"event": eid, "conds": c}], ""
    day = [i for i, e in matches.ev.items() if (not matches.prefer or i in matches.prefer)
           and (not b.get("start") or abs((e["start"] - datetime.fromisoformat(b["start"])).total_seconds()) <= 12 * 3600)]
    group = parse_scorers(text, day, players)
    if group:
        return group, ""
    # plusieurs équipes de matchs différents : « A, B et C gagnent »
    m = re.match(r"^(.+?) (gagnent|marquent)(?: chacune?s?)?\b(.*)$", re.sub(r"\s*\(.*?\)", "", text))
    if not m:
        return None, "type de pari pas encore couvert"
    league = next((v for k, v in LEAGUE_WORDS.items() if norm(k) in norm(b["title"])), None)
    names = [n for n in re.split(r", | et ", m[1]) if n.strip()]
    rest = re.sub(r" (?:de|dans|lors de) leurs? (?:propres? )?matchs?(?: respectifs?)?", "", m[3])
    legs = []
    for n in names:
        hit = matches.team(n, league, b.get("start"))
        if hit is None:
            return None, "match d'une compétition non suivie" if league is None else "équipe non reconnue"
        c = clauses(f"@{hit[1].lower()} {m[2][:-2]}{rest}".strip())
        if c is None:
            return None, "type de pari pas encore couvert"
        legs.append({"event": hit[0], "conds": c})
    return (legs, "") if len(legs) >= 2 else (None, "type de pari pas encore couvert")


# ------------------------------------------------------------------ vraie chance
HALVES = {"htft", "wh", "weh", "wbh", "sbh", "bbh", "first"}


def needs_halves(conds: list[dict]) -> bool:
    return any(c["t"] in HALVES or c.get("half") for c in conds)


def test(c: dict, a, b, c2, d) -> np.ndarray:
    """Poids (0 à 1) de la condition pour chaque score : a-b en 1re mi-temps, c2-d en 2e."""
    i, j, t = a + c2, b + d, c["t"]
    per = {0: (i, j), 1: (a, b), 2: (c2, d)}[c.get("half") or 0]
    home = c.get("team") == "H"
    win = lambda x, y: (x > y) if home else (y > x)
    if t == "res":
        return {"HOME": i > j, "DRAW": i == j, "AWAY": i < j}[c["v"]]
    if t == "nodraw":
        return i != j
    if t == "dc":
        return (i >= j) if c["v"] == "HOME_DRAW" else (i <= j)
    if t == "scores":
        x, y = (i, j) if home else (j, i)
        return np.logical_or.reduce([(x == p) & (y == q) for p, q in c["v"]])
    if t == "mrg":
        return ((i - j) if home else (j - i)) >= c["by"]
    if t == "nil":
        return win(i, j) & ((j if home else i) == 0)
    if t == "htft":
        return win(a, b) & win(i, j)
    if t == "wh":
        return win(*per)
    if t == "weh":
        return win(a, b) | win(c2, d)
    if t == "wbh":
        return win(a, b) & win(c2, d)
    if t == "sbh":
        return (a > 0) & (c2 > 0) if home else (b > 0) & (d > 0)
    if t == "bbh":
        return (a > 0) & (b > 0) & (c2 > 0) & (d > 0)
    if t == "btts":
        return (per[0] > 0) & (per[1] > 0)
    if t == "tot":
        g = per[0] + per[1]
        return g > c["line"] if c["side"] == "OVER" else g < c["line"]
    if t == "team":
        g = per[0] if home else per[1]
        return g > c["line"] if c["side"] == "OVER" else g < c["line"]
    if t == "first":          # l'ordre des buts d'une même mi-temps est équiprobable
        x1, x2 = (a, c2) if home else (b, d)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(a + b > 0, x1 / np.maximum(a + b, 1), np.where(c2 + d > 0, x2 / np.maximum(c2 + d, 1), 0.0))
    raise KeyError(t)


def _space(g: dict, halves: bool):
    """(poids, a, b, c, d) de tous les scores possibles du match."""
    ft, fh, sh = g.get("ft"), g.get("fh"), g.get("sh")
    if halves:
        if fh is None or sh is None:
            return None
        n1, n2 = fh.shape[0], sh.shape[0]
        a, b, c, d = np.meshgrid(np.arange(n1), np.arange(n1), np.arange(n2), np.arange(n2), indexing="ij")
        w = fh[:, :, None, None] * sh[None, None, :, :]
    else:
        n = ft.shape[0]
        a, b = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        c = d = np.zeros_like(a)
        w = ft
    return w / w.sum(), a, b, c, d


def _share(goals: np.ndarray, w: np.ndarray, p: float) -> float:
    """Part des buts de l'équipe marqués par le joueur, cohérente avec sa chance de marquer."""
    f = lambda s: float((w * (1 - (1 - s) ** goals)).sum())
    if f(1.0) <= p:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(mid) < p else (lo, mid)
    return (lo + hi) / 2


def _at_least(goals, s: float, n: int):
    """Chance que le joueur marque au moins n des `goals` buts de son équipe."""
    g = goals.astype(float)
    out = 1 - (1 - s) ** g
    if n >= 2:
        out = out - g * s * (1 - s) ** np.maximum(g - 1, 0)
    if n >= 3:
        out = out - g * (g - 1) / 2 * s ** 2 * (1 - s) ** np.maximum(g - 2, 0)
    return np.clip(out, 0, 1)


def leg_prob(conds: list[dict], g: dict, quote) -> float | None:
    """Chance qu'un match remplisse toutes ses conditions. `quote(marché, joueur)` : chance tirée des cotes, sans marge."""
    if any(c["t"] == "kpl" for c in conds):  # au moins k buteurs parmi n, supposés indépendants
        c, dist = conds[0], [1.0]
        for e, k in c["p"]:
            q = quote("ANYTIME_GOALSCORER" + (f"@{c['half']}" if c.get("half") else ""), k, e)
            if q is None or len(conds) > 1:
                return None
            dist = [x * (1 - q) + y * q for x, y in zip(dist + [0.0], [0.0] + dist)]
        return sum(dist[c["k"]:])
    plain = [c for c in conds if c["t"] not in ("pl", "pq", "por", "mine")]
    pls = [c for c in conds if c["t"] in ("pl", "pq", "por", "mine")]
    if any(c["t"] in ("pq", "por") for c in pls):
        if len(conds) > 1:
            return None                      # premier buteur, passeur… combiné à autre chose : pas de calcul fiable
        c = pls[0]
        if c["t"] == "pq":
            return quote(c["m"], c["p"])
        ps = [quote("ANYTIME_GOALSCORER", k) for k in c["p"]]
        return None if None in ps else 1 - math.prod(1 - p for p in ps)
    sp = _space(g, needs_halves(plain))
    if sp is None:
        return None
    w, a, b, c2, d = sp
    ok = w.copy()
    for c in plain:
        ok = ok * test(c, a, b, c2, d)
    if not pls:
        return float(ok.sum())
    scor = [c for c in pls if c["t"] == "pl"]
    if len(scor) != 1 or any(c["t"] == "mine" for c in pls) and len(pls) > 2:
        return None
    p1 = quote("ANYTIME_GOALSCORER", scor[0]["p"])
    if p1 is None:
        return None
    best = []
    for home in (True, False):               # équipe du joueur inconnue des relevés : on garde le cas le moins favorable
        goals = a + c2 if home else b + d
        x = ok * _at_least(goals, _share(goals, w, p1), scor[0]["n"])
        if any(c["t"] == "mine" for c in pls):
            x = x * ((a + c2 > b + d) if home else (b + d > a + c2))
        best.append(float(x.sum()))
    p = min(best)
    if scor[0]["n"] == 2 and len(conds) == 1:
        q = quote("PLAYER_TO_SCORE_2_PLUS", scor[0]["p"])
        p = _sig((_logit(p) + _logit(q)) / 2) if q is not None else p      # deux estimations imparfaites : on prend le milieu
    return p


def _logit(p: float) -> float:
    p = min(max(p, 5e-4), 1 - 5e-4)
    return math.log(p / (1 - p))


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def model_grid(mp) -> tuple[str, dict] | None:
    if mp is None:
        return None
    if hasattr(mp, "m1"):
        return ("Elo" if hasattr(mp, "elo") else "OddsMaker"), {"ft": np.asarray(mp.ft), "fh": np.asarray(mp.m1), "sh": np.asarray(mp.m2)}
    return ("modèle de buts", {"ft": np.asarray(mp)}) if isinstance(mp, np.ndarray) else None


def price(legs: list[dict], imps: dict, mps: dict, quotes: dict) -> dict | None:
    """Chance de référence, avis des statistiques, chance retenue et chance prudente de l'ensemble du boost."""
    z_ref = []
    stats, srcs, kinds, sigma, p_all = 1.0, set(), set(), 0.0, 1.0
    for leg in legs:
        conds, eid = leg["conds"], leg["event"]
        quote = lambda m, k, e=eid: quotes.get((e, m, k))
        imp, mg = imps.get(eid), model_grid(mps.get(eid))
        ref = ("marché" if getattr(imp, "live", False) else "Pinnacle", {"ft": np.asarray(imp.ft), "fh": np.asarray(imp.fh), "sh": np.asarray(imp.sh)}) \
            if imp is not None and getattr(imp, "ft", None) is not None else mg
        if ref is None:
            return None
        p = leg_prob(conds, ref[1], quote)
        if p is None or p <= 0:
            return None
        src, ps, w = ref[0], None, 0.0
        player = any(c["t"] in ("pl", "pq", "por", "mine", "kpl") for c in conds)
        if src not in MARKET:
            ps = p
        elif mg and mg[0] in W_STATS and not player and (mg[0] != "Elo" or getattr(mps[eid], "elo_ok", True)):
            ps = leg_prob(conds, mg[1], quote)          # deuxième avis : affiché, et pesé seulement là où il a été validé
            w = W_STATS[mg[0]] if mg[0] != "Elo" or all(c["t"] in RESULT for c in conds) else 0.0
            kinds.add(mg[0] if w else mg[0] + ", pour information")
        if ps and (w or src not in MARKET):
            mix = _sig((_logit(p) + w * _logit(ps)) / (1 + w))
            gap = min(0.15, (0.05 if src in MARKET else 0.25) * abs(_logit(p) - _logit(ps)))
        else:
            mix, gap = p, 0.0
        stats = None if stats is None or not ps else stats * ps
        z_ref.append(p)
        p_all *= mix
        srcs.add(src)
        sigma = max(sigma, SIGMA.get(src, 0.25) + gap + (0.05 if needs_halves(conds) else 0)
                    + 0.12 * sum(len(c["p"]) if c["t"] == "kpl" else c["t"] in ("pl", "pq", "por") for c in conds) + 0.04 * max(0, len(conds) - 2))
    sigma += 0.05 * (len(legs) - 1)
    return {"p": p_all, "low": _sig(_logit(p_all) - sigma), "ref": math.prod(z_ref), "stats": stats,
            "source": " et ".join(sorted(srcs)), "stats_model": " et ".join(sorted(kinds)) or None}


def same_bet(conds: list[dict]) -> tuple | None:
    """(marché, période, ligne, issue) du même pari dans les tableaux normaux des bookmakers, s'il y existe."""
    side = lambda c: "HOME" if c.get("team") == "H" else "AWAY"
    per = lambda c: {0: "FULL_TIME", 1: "FIRST_HALF", 2: "SECOND_HALF"}[c.get("half") or 0]
    num = lambda x: str(int(x)) if float(x).is_integer() else str(x)
    if len(conds) == 1:
        c = conds[0]
        t = c["t"]
        if t == "res":
            return "MATCH_RESULT", "FULL_TIME", "", c["v"]
        if t == "dc":
            return "DOUBLE_CHANCE", "FULL_TIME", "", c["v"]
        if t == "nodraw":
            return "DOUBLE_CHANCE", "FULL_TIME", "", "HOME_AWAY"
        if t == "btts":
            return "BOTH_TEAMS_TO_SCORE", per(c), "", "YES"
        if t == "tot":
            return "OVER_UNDER", per(c), num(c["line"]), c["side"]
        if t == "team":
            return f"{side(c)}_OVER_UNDER", per(c), num(c["line"]), c["side"]
        if t == "htft":
            return "HALF_TIME_FULL_TIME", "FULL_TIME", "", f"hf:{side(c)}|{side(c)}"
        if t == "first":
            return "FIRST_TEAM_TO_SCORE", "FULL_TIME", "", side(c)
        if t in ("nil", "sbh", "weh", "wbh"):
            return side(c) + {"nil": "_WIN_TO_NIL", "sbh": "_SCORE_BOTH_HALVES", "weh": "_WIN_EITHER_HALF", "wbh": "_WIN_BOTH_HALVES"}[t], "FULL_TIME", "", "YES"
        if t == "pq":
            return c["m"], "FULL_TIME", "", c["p"]
        if t == "kpl" and len(c["p"]) == 1:
            return "ANYTIME_GOALSCORER", per(c), "", c["p"][0][1]
        if t == "pl" and c["n"] <= 3:
            return {1: "ANYTIME_GOALSCORER", 2: "PLAYER_TO_SCORE_2_PLUS", 3: "PLAYER_HATTRICK"}[c["n"]], "FULL_TIME", "", c["p"]
    if len(conds) == 2 and {c["t"] for c in conds} in ({"res", "btts"}, {"res", "tot"}):
        r, o = sorted(conds, key=lambda c: c["t"] != "res")
        if not o.get("half"):
            return ("RESULT_BOTH_TEAMS_TO_SCORE", "FULL_TIME", "", f"rb:{r['v']}|YES") if o["t"] == "btts" else \
                ("RESULT_OVER_UNDER", "FULL_TIME", "", f"rt:{r['v']}|{o['side']}|{num(o['line'])}")
    return None


def elsewhere(legs: list[dict], index: dict, book: str) -> dict:
    """Cotes normales du même pari chez les autres bookmakers : un boost vaut parfois moins qu'un prix ordinaire."""
    k = same_bet(legs[0]["conds"]) if len(legs) == 1 else None
    return {NAMES[b]: o for b, o in index.get((legs[0]["event"],) + k, {}).items() if b != book and b in NAMES} if k else {}


def judge(odds: float, old: float | None, pr: dict) -> dict:
    p, low = pr["p"], pr["low"]
    if old and p > 1 / old:          # la cote normale contient déjà la marge : une chance au-dessus de 1/cote est suspecte
        low, p = min(low, _sig(_logit(1 / old) - (_logit(p) - _logit(low)))), 1 / old
    v, vl = p * odds - 1, low * odds - 1
    stake = round(min(CAP, max(0.0, vl / (odds - 1)) * KELLY), 4)
    # avantage énorme : suspect, sauf si le bookmaker affiche lui-même l'ancienne cote et qu'elle confirme notre chance (gros boost)
    if v > (MAX_EDGE_OLD if old and p >= 0.75 / old else MAX_EDGE):
        verdict, stake = "vérifier", 0.0
    elif vl >= MIN_EDGE and stake >= MIN_STAKE:
        verdict = "jouer"
    else:
        verdict, stake = ("juste" if v >= 0 else "éviter"), 0.0
    return {"prob": round(p, 4), "prob_low": round(low, 4), "value": round(v, 4), "value_low": round(vl, 4),
            "stake_pct": stake, "verdict": verdict}


def player_quotes(quotes: list) -> dict:
    """{(match, marché, joueur): chance sans marge} à partir des cotes joueurs des bookmakers français."""
    by, halves = {}, {}
    for q in quotes:
        if q.market == "ANYTIME_GOALSCORER" and q.period in ("FIRST_HALF", "SECOND_HALF") and q.book != "ps3838" and q.odds > 1:
            halves.setdefault((q.event, q.outcome), {}).setdefault(q.period, {})[q.book] = q.odds
        if q.market in ("ANYTIME_GOALSCORER", "FIRST_GOALSCORER", "PLAYER_TO_SCORE_2_PLUS", "PLAYER_TO_SCORE_OR_ASSIST", "PLAYER_TO_ASSIST") \
                and q.period == "FULL_TIME" and q.book != "ps3838" and q.odds > 1:
            by.setdefault((q.event, q.market, q.outcome), {})[q.book] = q.odds
    out = {k: SCORER_KEEP * median(1 / o for o in v.values()) for k, v in by.items()}
    # buteur dans une mi-temps : la marge y est plus forte. On la règle pour que les deux mi-temps redonnent le match entier
    for (e, k), v in halves.items():
        p = out.get((e, "ANYTIME_GOALSCORER", k))
        if p is None or len(v) < 2:
            continue
        a, b = (median(1 / o for o in v[x].values()) for x in ("FIRST_HALF", "SECOND_HALF"))
        f = min(1.0, (a + b - math.sqrt(max(0.0, (a + b) ** 2 - 4 * a * b * p))) / (2 * a * b))
        out[(e, "ANYTIME_GOALSCORER@1", k)], out[(e, "ANYTIME_GOALSCORER@2", k)] = f * a, f * b
    return out


OLD = "ancienne cote"       # source d'un boost jugé sur la seule cote d'avant le boost


def old_keep(con, book: str) -> float:
    """Part de 1/ancienne cote qui est une vraie chance, apprise sur les boosts que l'on sait calculer : les bookmakers gardent
    une marge très forte sur ces paris composés (constat du 8 décembre 2026 : environ 0,75). Prudente tant qu'il y a peu d'exemples."""
    r = [json.loads(x["details"] or "{}") | {"old": x["old"]} for x in
         db.rows(con, "SELECT old, details FROM c_boosts WHERE book=? AND old IS NOT NULL AND prob IS NOT NULL ORDER BY id DESC LIMIT 200", (book,))]
    r = [x["ref"] * x["old"] for x in r if x.get("ref") and x.get("source") != OLD]
    r = [min(1.0, max(0.5, x)) for x in r]
    return round(min(0.85, (0.76 * 15 + sum(r)) / (15 + len(r))), 4)


def price_from_old(old: float, keep: float) -> dict:
    """N'importe quel sport ou pari : la chance vient de la cote normale du bookmaker, sa marge retirée."""
    p = keep / old
    return {"p": p, "low": _sig(_logit(p) - 0.18), "ref": p, "stats": None, "source": OLD, "stats_model": None}


def with_player_stats(pq: dict, pstats: dict) -> dict:
    """Chances des joueurs : cotes sans marge, corrigées par les statistiques de leur saison quand on les a."""
    out = dict(pq)
    for (eid, k), (ps, w) in pstats.items():
        p = pq.get((eid, "ANYTIME_GOALSCORER", k))
        if not p or not 0 < ps < 1:
            continue
        new = _sig((1 - w) * _logit(p) + w * _logit(ps))
        lam, ratio = -math.log(1 - new), math.log(1 - new) / math.log(1 - min(p, 0.98))
        out[(eid, "ANYTIME_GOALSCORER", k)] = new
        for h in ("ANYTIME_GOALSCORER@1", "ANYTIME_GOALSCORER@2"):
            if (eid, h, k) in pq:
                out[(eid, h, k)] = 1 - (1 - min(pq[(eid, h, k)], 0.98)) ** ratio
        if (eid, "PLAYER_TO_SCORE_2_PLUS", k) in pq:         # marge énorme sur ce pari : la chance vient de celle de marquer
            out[(eid, "PLAYER_TO_SCORE_2_PLUS", k)] = 1 - math.exp(-lam) * (1 + lam)
    return out


# ------------------------------------------------------------------ un passage
def update(con, found: list[dict], events: dict, quotes: list, mps: dict, imps: dict, now: datetime, complete: set = frozenset(),
           pstats: dict | None = None) -> dict:
    """Enregistre les boosts lus, et (re)juge tous ceux encore affichés avec les chances du moment.

    `complete` : bookmakers dont `found` est la liste entière ; leurs boosts absents viennent donc d'être retirés."""
    for b in found:
        con.execute("INSERT INTO c_boosts(book, title, text, odds, old, max_stake, start, first_at, seen_at) VALUES(?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(book, title, text) DO UPDATE SET odds=excluded.odds, old=COALESCE(excluded.old, old),"
                    " max_stake=COALESCE(excluded.max_stake, max_stake), start=COALESCE(excluded.start, start), seen_at=excluded.seen_at, gone_at=NULL",
                    (b["book"], b["title"], b["text"], b["odds"], b["old"], b["max"], b["start"], now.isoformat(), now.isoformat()))
    for book in complete:
        here = {(b["title"], b["text"]) for b in found if b["book"] == book}
        for r in active(con, now):
            if here and r["book"] == book and (r["title"], r["text"]) not in here:
                con.execute("UPDATE c_boosts SET gone_at=? WHERE id=?", (now.isoformat(), r["id"]))
    known = set(imps or {}) | set(mps or {})
    index = {}
    for q in quotes:
        if (now - datetime.fromisoformat(q.fetched_at)) <= timedelta(hours=8):
            index.setdefault((q.event, q.market, q.period, q.line if q.market.endswith("OVER_UNDER") and q.market[:6] != "RESULT" else "", q.outcome), {})[q.book] = q.odds
    M, pq, cache = Matches(events, now, known), with_player_stats(player_quotes(quotes), pstats or {}), {}
    keep = {}
    players = lambda e: cache.setdefault(e, scorers(quotes, e))
    n = {"lus": len(found), "analysés": 0, "à jouer": 0}
    for r in active(con, now):
        b = {"title": r["title"], "text": r["text"], "start": r["start"]}
        legs, why = parse(b, M, players)
        pr = price(legs, imps or {}, mps or {}, pq) if legs else None
        if legs and pr is None:
            why = "chances indisponibles pour ce match ou ce joueur"
        by_old = pr is None and bool(r["old"]) and r["old"] < r["odds"]
        if by_old:                          # autre sport, autre championnat, pari pas compris : jugé sur l'ancienne cote affichée
            pr, legs = price_from_old(r["old"], keep.setdefault(r["book"], old_keep(con, r["book"]))), []
        if pr is None:
            con.execute("UPDATE c_boosts SET legs=?, why=?, verdict='non analysé', prob=NULL, prob_low=NULL, value=NULL, value_low=NULL,"
                        " stake_pct=0 WHERE id=?", (json.dumps(legs) if legs else None, why, r["id"]))
            continue
        if by_old:
            j = judge(r["odds"], r["old"], pr)
            j["stake_pct"] = round(j["stake_pct"] / 2, 4)       # méthode moins précise : demi-mise
            con.execute("UPDATE c_boosts SET legs='[]', why=?, prob=?, prob_low=?, value=?, value_low=?, stake_pct=?, verdict=?, details=? WHERE id=?",
                        (why, j["prob"], j["prob_low"], j["value"], j["value_low"], j["stake_pct"], j["verdict"],
                         json.dumps({"ref": round(pr["ref"], 4), "stats": None, "source": OLD, "stats_model": None, "others": {}, "league": None}, ensure_ascii=False), r["id"]))
            n["analysés"] += 1
            n["à jouer"] += j["verdict"] == "jouer"
            continue
        k = same_bet(legs[0]["conds"]) if len(legs) == 1 else None
        usual = index.get((legs[0]["event"],) + k, {}).get(r["book"]) if k else None       # cote normale du même bookmaker
        old = r["old"] or (usual if usual and usual < r["odds"] else None)
        j = judge(r["odds"], old, pr)
        start = min(events[x["event"]]["start"] for x in legs).isoformat()
        det = {"ref": round(pr["ref"], 4), "stats": round(pr["stats"], 4) if pr["stats"] else None, "source": pr["source"], "stats_model": pr["stats_model"],
               "others": elsewhere(legs, index, r["book"]), "league": events[legs[0]["event"]]["league"]}
        con.execute("UPDATE c_boosts SET legs=?, why='', old=?, start=?, prob=?, prob_low=?, value=?, value_low=?, stake_pct=?, verdict=?, details=?"
                    " WHERE id=?", (json.dumps(legs), old, start, j["prob"], j["prob_low"], j["value"], j["value_low"], j["stake_pct"],
                                    j["verdict"], json.dumps(det, ensure_ascii=False), r["id"]))
        n["analysés"] += 1
        n["à jouer"] += j["verdict"] == "jouer"
    con.commit()
    return n


def active(con, now: datetime) -> list[dict]:
    """Boosts encore affichés par le bookmaker (vus il y a moins de 2 h, sans retrait constaté), match non commencé."""
    return db.rows(con, "SELECT * FROM c_boosts WHERE seen_at >= ? AND gone_at IS NULL AND (start IS NULL OR start > ?) AND settled_at IS NULL",
                   ((now - timedelta(hours=2)).isoformat(), now.isoformat()))


# Demande de l'utilisateur (14 décembre) : ne proposer que des paris dont on peut vérifier le résultat. Une cote boostée
# sans match de football reconnu (autre sport, pari pas compris) n'est plus affichée ni notifiée.
NEEDS_MATCH = True


def export(con, now: datetime, play: set = frozenset()) -> list[dict]:
    """`play` : boosts également affichés dans l'onglet « À jouer »."""
    order = {"jouer": 0, "vérifier": 1, "juste": 2, "éviter": 3, "non analysé": 4}
    out = []
    for r in active(con, now):
        legs = json.loads(r["legs"] or "[]")
        if NEEDS_MATCH and not legs:    # autre sport, match non reconnu : résultat invérifiable, donc pas proposée
            continue
        out.append({**{k: r[k] for k in ("id", "book", "title", "text", "odds", "old", "start", "why", "prob", "prob_low", "value",
                                         "value_low", "stake_pct", "verdict", "seen_at")},
                    "play": r["id"] in play, "max": r["max_stake"], "book_name": NAMES.get(r["book"], r["book"]), "n_matchs": len(legs),
                    "event": legs[0]["event"] if len(legs) == 1 else None, **json.loads(r["details"] or "{}")})
    return sorted(out, key=lambda x: (order.get(x["verdict"], 9), -(x["value_low"] if x["value_low"] is not None else -9), x["title"]))


# ------------------------------------------------------------------ suivi jusqu'au résultat
def pending(con, now: datetime) -> set[str]:
    out = set()
    for r in db.rows(con, "SELECT legs FROM c_boosts WHERE settled_at IS NULL AND verdict IS NOT NULL AND verdict <> 'non analysé' AND start < ?",
                     ((now - timedelta(hours=3)).isoformat(),)):
        out |= {x["event"] for x in json.loads(r["legs"] or "[]")}
    return out


def outcome(legs: list[dict], scores: dict) -> float | None:
    """1 gagné, 0 perdu, None si le score ne suffit pas (buteur, premier but, mi-temps inconnue)."""
    res = []
    for leg in legs:
        sc = scores.get(leg["event"])
        if sc is None:
            return None
        half = sc[2] is not None and sc[3] is not None
        a, b = (sc[2], sc[3]) if half else (0, 0)
        arr = [np.array([x]) for x in (a, b, sc[0] - a, sc[1] - b)]
        for c in leg["conds"]:
            if c["t"] in ("pl", "pq", "por", "mine", "kpl") or (needs_halves([c]) and not half):
                res.append(None)
                continue
            v = float(test(c, *arr)[0])
            res.append(v if v in (0.0, 1.0) else None)
    if 0.0 in res:
        return 0.0                           # une seule condition ratée suffit à perdre
    return None if None in res else 1.0


def settle(con, scores: dict, now: datetime) -> int:
    n = 0
    for r in db.rows(con, "SELECT * FROM c_boosts WHERE settled_at IS NULL AND start < ?", ((now - timedelta(hours=3)).isoformat(),)):
        legs = json.loads(r["legs"] or "[]")
        ready = legs and all(x["event"] in scores for x in legs)
        if not ready and datetime.fromisoformat(r["start"]) > now - timedelta(days=10):
            continue
        con.execute("UPDATE c_boosts SET result=?, settled_at=? WHERE id=?", (outcome(legs, scores) if ready else None, now.isoformat(), r["id"]))
        n += bool(ready)
    con.execute("DELETE FROM c_boosts WHERE (verdict='non analysé' OR verdict IS NULL) AND seen_at < ?", ((now - timedelta(days=3)).isoformat(),))
    con.commit()
    return n


def summary(con) -> dict:
    out = {}
    for v in ("jouer", "juste", "éviter", "vérifier"):
        rr = db.rows(con, "SELECT * FROM c_boosts WHERE verdict=? AND start IS NOT NULL", (v,))
        done = [r for r in rr if r["result"] is not None]
        out[v] = {"suivis": len(rr), "réglés": len(done), "gagnés": sum(r["result"] == 1 for r in done),
                  "prévus": round(sum(r["prob"] for r in done), 1),
                  "bénéfice_unités": round(sum((r["odds"] - 1) if r["result"] == 1 else -1 for r in done), 2)}
    return out


KIND = {"res": "Résultat", "nodraw": "Résultat", "dc": "Résultat", "mrg": "Résultat", "nil": "Résultat", "scores": "Score exact", "htft": "Mi-temps", "wh": "Mi-temps",
        "weh": "Mi-temps", "wbh": "Mi-temps", "sbh": "Mi-temps", "bbh": "Mi-temps", "tot": "Buts", "team": "Buts", "btts": "Buts", "first": "Buts",
        "pl": "Buteurs", "pq": "Buteurs", "por": "Buteurs", "kpl": "Buteurs", "mine": "Buteurs"}


def kind(legs: list[dict]) -> str:
    """Famille d'un boost : celle de sa condition, ou « Combiné » s'il en mélange plusieurs."""
    f = {KIND.get(c["t"], "Autre") for x in legs for c in x["conds"]}
    return "Autre sport ou championnat" if not legs else "Buteurs" if "Buteurs" in f else next(iter(f)) if len(f) == 1 else "Combiné"


def breakdown(con) -> dict:
    """Bilan des boosts terminés par bookmaker et par type : ce que chaque famille aurait rapporté à mise égale."""
    out = {"bookmaker": {}, "type": {}}
    for r in db.rows(con, "SELECT * FROM c_boosts WHERE result IS NOT NULL AND prob IS NOT NULL"):
        for dim, k in (("bookmaker", NAMES.get(r["book"], r["book"])), ("type", kind(json.loads(r["legs"] or "[]")))):
            b = out[dim].setdefault(k, {"réglés": 0, "gagnés": 0, "prévus": 0.0, "bénéfice_unités": 0.0})
            b["réglés"] += 1
            b["gagnés"] += r["result"] == 1
            b["prévus"] = round(b["prévus"] + r["prob"], 2)
            b["bénéfice_unités"] = round(b["bénéfice_unités"] + ((r["odds"] - 1) if r["result"] == 1 else -1), 2)
    return out
