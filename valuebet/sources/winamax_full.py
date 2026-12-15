"""Winamax : tous les paris d'un match, lus dans les données que la page publique reçoit (comme chez un visiteur).

La page d'un match (https://www.winamax.fr/paris-sportifs/match/<id>) ne contient presque rien sans JavaScript : ses
cotes arrivent ensuite par la connexion en direct de la page (socket.io, messages `42["m", {...}]`), déjà écoutée par la
veille des cotes boostées. Ces messages décrivent des tables : `matches`, `bets`, `outcomes`, `odds`, `tournaments`…
Elles sont fusionnées, puis chaque pari du match est traduit par son titre. Un pari dont un libellé n'est pas compris
est ignoré en entier, et ses titres inconnus sont comptés (relevé de contrôle dans l'état du passage).
Robots.txt de Winamax : /paris-sportifs/ est autorisé. Aucun compte, aucun pari.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone

from ..boards import player_key
from ..teams import same_team

BOOK = "winamax"
BASE = "https://www.winamax.fr/paris-sportifs"
SPORT_PAGE = f"{BASE}/sports/1"
TABLES = ("matches", "bets", "outcomes", "odds", "tournaments", "categories")


def match_url(mid) -> str:
    return f"{BASE}/match/{mid}"


def _plain(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9+\-]+", " ", s).strip()


def payloads(raw: str) -> list[dict]:
    """Objets JSON des messages socket.io `42["m", {...}]` d'un texte (trame websocket ou réponse de sondage HTTP)."""
    out = []
    for m in re.finditer(r'42\["m",', raw if isinstance(raw, str) else ""):
        try:
            d, _ = json.JSONDecoder().raw_decode(raw[m.end():])
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def preloaded(html: str) -> list[dict]:
    """État initial éventuellement rendu dans la page (`PRELOADED_STATE = {...}`)."""
    m = re.search(r"PRELOADED_STATE\s*=\s*", html or "")
    if not m:
        return []
    try:
        d, _ = json.JSONDecoder().raw_decode(html[m.end():])
    except ValueError:
        return []
    return [d] if isinstance(d, dict) else []


def merge(objs: list[dict]) -> dict:
    """Tables fusionnées : {table: {id: objet}} (les messages plus récents complètent ou remplacent les anciens)."""
    st = {t: {} for t in TABLES}
    for d in objs:
        for t in TABLES:
            v = d.get(t)
            if isinstance(v, dict):
                for k, x in v.items():
                    if isinstance(x, dict) and isinstance(st[t].get(str(k)), dict):
                        st[t][str(k)] = {**st[t][str(k)], **x}
                    else:
                        st[t][str(k)] = x
    return st


def describe(objs: list[dict]) -> dict:
    """Relevé de contrôle quand rien n'est compris : clés reçues et forme d'un objet de chaque table (sans valeurs longues)."""
    keys = Counter(k for d in objs for k in d)
    st = merge(objs)
    shape = {}
    for t in TABLES:
        one = next(iter(st[t].values()), None)
        if isinstance(one, dict):
            shape[t] = {k: (v if isinstance(v, (int, float, bool)) or (isinstance(v, str) and len(v) < 40) else type(v).__name__)
                        for k, v in list(one.items())[:25]}
        elif one is not None:
            shape[t] = type(one).__name__
    return {"messages": len(objs), "clés": dict(keys.most_common(15)), "forme": shape}


def _start(m: dict) -> datetime | None:
    v = m.get("matchStart") or m.get("startTime") or m.get("start")
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc).replace(tzinfo=None)
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError):
        return None


def teams_of(m: dict) -> tuple[str, str] | None:
    h, a = m.get("competitor1Name"), m.get("competitor2Name")
    if h and a:
        return str(h), str(a)
    t = str(m.get("title") or "")
    p = [x.strip() for x in re.split(r"\s+-\s+", t)]
    return (p[0], p[1]) if len(p) == 2 and all(p) else None


def matches(st: dict) -> list[dict]:
    """Matchs connus : [{id, home, away, start (UTC), tournament}]."""
    out = []
    for k, m in st["matches"].items():
        if not isinstance(m, dict) or str(m.get("sportId", 1)) not in ("1", "None"):
            continue
        tm, s = teams_of(m), _start(m)
        if tm and s:
            tour = st["tournaments"].get(str(m.get("tournamentId")), {})
            out.append({"id": str(m.get("matchId") or k), "home": tm[0], "away": tm[1], "start": s,
                        "tournament": tour.get("tournamentName", "") if isinstance(tour, dict) else ""})
    return out


GENERIC = {"fc", "cf", "real", "ac", "as", "sc", "cd", "ce", "club", "de", "afc", "us", "ss", "ssc", "rc", "sd", "ud", "cp", "ca"}


def same(a: str, b: str) -> bool:
    """Même équipe : règle commune (alias), ou mots distinctifs de l'un tous présents dans l'autre (« Real Saragosse »)."""
    if same_team(a, b):
        return True
    ta, tb = set(_plain(a).replace("-", " ").split()) - GENERIC, set(_plain(b).replace("-", " ").split()) - GENERIC
    return bool(ta and tb) and (ta <= tb or tb <= ta)


# ---------------------------------------------------------------- traduction des paris

class Unknown(Exception):
    """Libellé non compris : le pari entier est ignoré."""


def _side(lab: str, names: dict) -> str | None:
    p = _plain(lab)
    if p in ("n", "x", "nul", "match nul", "egalite"):
        return "DRAW"
    if p == "1":
        return "HOME"
    if p == "2":
        return "AWAY"
    hit = [s for s, al in names.items() if any(p == _plain(x) for x in al if x)]
    if len(hit) == 1:
        return hit[0]
    hit = [s for s, al in names.items() if any(x and same(lab, x) for x in al)]
    return hit[0] if len(hit) == 1 else None


def _period(t: str) -> str:
    if re.search(r"\b(1ere|1re|premiere|1er) mi temps\b|\bmi temps\b(?! fin)", t) and not re.search(r"2(eme|e|nde)|seconde", t):
        return "FIRST_HALF"
    if re.search(r"\b(2eme|2e|2nde|seconde|deuxieme) mi temps\b", t):
        return "SECOND_HALF"
    return "FULL_TIME"


def _ou(lab: str, special: str) -> tuple[str, str]:
    p = _plain(lab).replace(",", ".")
    m = re.fullmatch(r"(plus|moins|\+|-) (?:de )?(\d+(?:[. ]5)?)(?: buts?)?", p)
    if not m:
        raise Unknown(lab)
    line = m[2].replace(" ", ".")
    if "." not in line:
        sp = re.search(r"(\d+\.5)", str(special or ""))
        if not sp:
            raise Unknown(lab)
        line = sp[1]
    return ("OVER" if m[1] in ("plus", "+") else "UNDER"), f"{float(line):g}"


SKIP = re.compile(r"corner|carton|tir|passe|minute|1er but|premier but|dernier but|prochain|penalt|hors jeu|"
                  r"qualif|vainqueur final|prolong|tirs au but|combin|boost|joueur decisif|remplacant|intervalle")


def bet_rows(title: str, labels: list[tuple[str, float]], special: str, names: dict) -> list[tuple]:
    """Un pari : [(market, period, line, outcome, libellé, cote)] ou Unknown."""
    t = re.sub(r"\s+", " ", _plain(title).replace("-", " "))
    t = re.sub(r"\s*\(?(temps reglementaire|t reg|90 min)\)?", "", t).strip()
    per = _period(t)
    base = re.sub(r"\b(a la |de la |en )?(1ere|1re|premiere|1er|2eme|2e|2nde|seconde|deuxieme)? ?mi temps\b(?! fin)", "", t)
    base = re.sub(r"\s+", " ", base).strip(" -")
    out = []
    if SKIP.search(t):
        return out

    def add(market, line, outcome, label, odds):
        out.append((market, per, line, outcome, label, odds))

    team_total = None
    m = re.fullmatch(r"(?:nombre de buts|total de buts|nombre total de buts|plus moins)(?: de| d| pour)? (.+)", base)
    if m and m[1] not in ("du match", "dans le match", "match"):
        s = _side(m[1], names)
        if s in ("HOME", "AWAY"):
            team_total = s
    for lab, odds in labels:
        if base in ("resultat", "1n2", "resultat du match", "vainqueur du match", "resultat final"):
            s = _side(lab, names)
            if s is None:
                raise Unknown(lab)
            add("MATCH_RESULT", "", s, f"Résultat : {lab}", odds)
        elif base == "double chance":
            p = [x for x in re.split(r"\s+ou\s+|\s*/\s*", lab.strip()) if x]
            if len(p) == 1 and re.fullmatch(r"(?i)[1nx2]{2}", lab.strip()):
                p = list(lab.strip())
            sides = tuple(_side(x, names) for x in p)
            key = {("HOME", "DRAW"): "HOME_DRAW", ("DRAW", "HOME"): "HOME_DRAW", ("DRAW", "AWAY"): "DRAW_AWAY",
                   ("AWAY", "DRAW"): "DRAW_AWAY", ("HOME", "AWAY"): "HOME_AWAY", ("AWAY", "HOME"): "HOME_AWAY"}.get(sides)
            if len(p) != 2 or key is None:
                raise Unknown(lab)
            add("DOUBLE_CHANCE", "", key, f"Double chance : {lab}", odds)
        elif base in ("rembourse si match nul", "rembourse si nul", "draw no bet"):
            s = _side(lab, names)
            if s not in ("HOME", "AWAY"):
                raise Unknown(lab)
            add("DRAW_NO_BET", "", s, f"Remboursé si nul : {lab}", odds)
        elif base in ("nombre de buts", "total de buts", "nombre total de buts", "plus moins", "nombre de buts du match",
                      "nombre de buts dans le match") or team_total:
            ou, line = _ou(lab, special)
            market = f"{team_total}_OVER_UNDER" if team_total else "OVER_UNDER"
            add(market, line, ou, f"{title} : {lab}", odds)
        elif base in ("les 2 equipes marquent", "les deux equipes marquent", "les 2 equipes marquent ou non"):
            k = {"oui": "YES", "non": "NO"}.get(_plain(lab))
            if k is None:
                raise Unknown(lab)
            add("BOTH_TEAMS_TO_SCORE", "", k, f"Les 2 équipes marquent : {lab}", odds)
        elif base == "score exact":
            m2 = re.fullmatch(r"(\d+)\s*[-:]\s*(\d+)", lab.strip())
            if not m2:
                if re.search(r"(?i)autre", lab):
                    continue
                raise Unknown(lab)
            add("CORRECT_SCORE", "", f"s:{m2[1]}-{m2[2]}", f"Score exact : {m2[1]}-{m2[2]}", odds)
        elif re.fullmatch(r"mi temps fin d[eu] match|mi temps fin du temps reglementaire", t):
            p = [x.strip() for x in re.split(r"\s*/\s*|\s+-\s+", lab) if x.strip()]
            sides = [_side(x, names) for x in p]
            if len(p) != 2 or None in sides:
                raise Unknown(lab)
            out.append(("HALF_TIME_FULL_TIME", "FULL_TIME", "", f"hf:{sides[0]}|{sides[1]}", f"Mi-temps / fin de match : {lab}", odds))
        elif base in ("buteur", "buteurs", "buteur a tout moment", "marque un but", "buteur du match") and per == "FULL_TIME":
            if re.search(r"(?i)pas de but|aucun", lab):
                continue
            if not player_key(lab):
                raise Unknown(lab)
            add("ANYTIME_GOALSCORER", "", f"p:{player_key(lab)}", f"Buteur : {lab}", odds)
        else:
            raise Unknown(title)
    return out


def _sane(rows: list[tuple]) -> list[tuple]:
    groups: dict[tuple, list] = {}
    for r in rows:
        if r[0] in ("MATCH_RESULT", "BOTH_TEAMS_TO_SCORE", "DRAW_NO_BET") or r[0].endswith("OVER_UNDER"):
            groups.setdefault((r[0], r[1], r[2]), []).append(r)
    bad = {k for k, g in groups.items()
           if len(g) == (3 if k[0] == "MATCH_RESULT" else 2) and not 1.0 <= sum(1 / r[5] for r in g) <= 1.3}
    return [r for r in rows if (r[0], r[1], r[2]) not in bad]


def _odds(v) -> float | None:
    try:
        x = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return x if 1.0 < x < 1000 else None


def parse_match(st: dict, mid: str, home: str, away: str, names: tuple = (), unknown: Counter | None = None) -> list[tuple]:
    """Tous les paris compris du match `mid` : [(market, period, line, outcome, libellé, cote)], sans doublon."""
    m = st["matches"].get(str(mid)) or {}
    tm = teams_of(m) or ("", "")
    al = {"HOME": (home, tm[0], *(names[:1] or ())), "AWAY": (away, tm[1], *(names[1:2] or ()))}
    ids = [str(b) for b in (m.get("bets") or [])] if isinstance(m.get("bets"), list) else []
    ids += [k for k, b in st["bets"].items() if isinstance(b, dict) and str(b.get("matchId")) == str(mid) and k not in ids]
    seen, out = set(), []
    for bid in ids:
        b = st["bets"].get(bid)
        if not isinstance(b, dict):
            continue
        title = str(b.get("betTitle") or b.get("title") or b.get("marketName") or b.get("betTypeName") or "")
        labels = []
        for oid in b.get("outcomes") or []:
            o = st["outcomes"].get(str(oid)) or {}
            odds = _odds(st["odds"].get(str(oid))) or _odds(o.get("odds") if isinstance(o, dict) else None)
            lab = (o.get("label") or o.get("name") or o.get("code")) if isinstance(o, dict) else None
            if lab and odds:
                labels.append((str(lab), odds))
        if not title or not labels:
            continue
        try:
            rows = bet_rows(title, labels, str(b.get("specialBetValue") or ""), al)
        except (Unknown, ValueError, TypeError):
            if unknown is not None:
                unknown[title] += 1
            continue
        for r in rows:
            if r[:4] not in seen:
                seen.add(r[:4])
                out.append(r)
    return _sane(out)
