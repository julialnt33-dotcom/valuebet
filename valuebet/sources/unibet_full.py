"""Unibet, page publique d'un match : tous les types de paris affichés, traduits au format interne de ValueBet.

La page d'un match (https://www.unibet.fr/paris-football/<pays>/<compétition>/<id>/<équipes>) contient, sans compte ni
JavaScript, une cinquantaine de tableaux : résultat, buts (match, équipes, mi-temps), handicaps européens et asiatiques,
scores exacts, mi-temps/fin de match, résultat & buts, résultat & les deux marquent, écart, buteurs… Les robots.txt
d'Unibet autorisent ces pages (seuls /api/, /services-api/ et /apigw/ sont exclus : ils ne sont pas utilisés).

Chaque tableau est lu de façon générique (en-têtes de colonnes, en-têtes de lignes, cases avec libellé et cote), puis
traduit par type de pari. Un tableau dont un libellé n'est pas compris est ignoré en entier : rien n'est deviné.
Les paris impossibles à vérifier au résultat (1re/dernière équipe à marquer, moment du but…) ne sont pas lus.
"""
from __future__ import annotations

import html as _html
import re

from ..boards import player_key
from ..teams import same_team

BOOK = "unibet-fr"
SKIP = re.compile(r"(?i)p[ée]riodes|1er but|dernier but|moment|prochain|minute|corner|carton|tir|hors-jeu|penalty|"
                  r"multichoix|combos?|\+2 gagnant|mi-temps la plus|passes?|d[ée]cisif|remplaçant|titulaire|"
                  r"double chance et|cage inviol|chaque mi-temps")


def _odds(s: str) -> float | None:
    try:
        v = float(s.replace("\xa0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None
    return v if 1.0 < v < 1000 else None


def _txt(s: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _line(s: str) -> str:
    """« 2,5 », « 2.5 », « +2,5 » → « 2.5 » ; « -1 » → « -1 »."""
    v = float(s.replace(",", ".").replace("+", ""))
    return f"{v:g}"


def period_of(title: str) -> str | None:
    t = title.lower()
    if re.search(r"1(?:è|e)re mi-temps|1ère mi-temps", t):
        return "FIRST_HALF"
    if re.search(r"2(?:è|e)me mi-temps|2eme mi-temps", t):
        return "SECOND_HALF"
    return "FULL_TIME"


def cards(page: str) -> list[dict]:
    """Tableaux de la page : [{title, cols: [libellés de colonnes, une par case], rows: [{head, cells: [(libellé, cote)]}]}]."""
    page = page.replace("<!---->", "")
    out = []
    for c in page.split('class="psel-market-card"')[1:]:
        m = re.search(r'psel-title-market__label"[^>]*>(.*?)</span>', c, re.S)
        body = c[c.find("psel-market-content"):] if "psel-market-content" in c else ""
        table = re.search(r"<table.*?</table>", body, re.S)
        if not m or not table:
            continue
        t = table[0]
        cols = []
        thead = re.search(r"<thead>(.*?)</thead>", t, re.S)
        if thead:
            for th in re.finditer(r"<t([hd])([^>]*)>(.*?)</t\1>", thead[1], re.S):
                span = re.search(r'colspan="(\d+)"', th[2])
                cols += [_txt(th[3])] * (int(span[1]) if span else 1)
        rows = []
        tb = t[thead.end():] if thead else t
        for tr in re.finditer(r"<tr[^>]*>(.*?)</tr>", tb, re.S):
            head = re.search(r'<th[^>]*scope="row"[^>]*>(.*?)</th>', tr[1], re.S)
            cells = []
            for td in re.finditer(r"<td[^>]*>(.*?)</td>", tr[1], re.S):
                lab = re.search(r'psel-outcome__label"[^>]*>(.*?)</span>', td[1], re.S)
                dat = re.search(r'psel-outcome__data"[^>]*>(.*?)</span>', td[1], re.S)
                cells.append((_txt(lab[1]) if lab else "", _odds(_txt(dat[1])) if dat else None))
            rows.append({"head": _txt(head[1]) if head else "", "cells": cells})
        out.append({"title": _txt(m[1]), "cols": cols, "rows": rows})
    return out


def _side(name: str, home: str, away: str) -> str | None:
    n = (name or "").strip()
    if n in ("N", "Nul", "Match nul"):
        return "DRAW"
    h, a = same_team(n, home), same_team(n, away)
    return "HOME" if h and not a else "AWAY" if a and not h else None


def _cells(card: dict):
    """(en-tête de ligne, libellé de colonne, libellé de case, cote) de chaque case cotée."""
    cols = card["cols"]
    for r in card["rows"]:
        off = 1 if cols and len(cols) == len(r["cells"]) + 1 else 0      # 1re colonne d'en-tête vide (noms des lignes)
        for i, (lab, odds) in enumerate(r["cells"]):
            if odds:
                yield r["head"], (cols[i + off] if i + off < len(cols) else ""), lab, odds


class Unknown(Exception):
    """Libellé non compris : le tableau entier est ignoré."""


def _one(card: dict, home: str, away: str, period: str) -> list[tuple]:
    """Traduit un tableau : [(market, period, line, outcome, libellé, cote)]."""
    base = re.split(r"\s+-\s+", card["title"])[0].strip()
    b = base.lower()
    out = []

    def add(market, line, outcome, label, odds):
        out.append((market, period, line, outcome, label, odds))

    for head, col, lab, odds in _cells(card):
        text = lab or head
        if b == "1 n 2":
            s = _side(text, home, away)
            if s is None:
                raise Unknown(text)
            add("MATCH_RESULT", "", s, f"Résultat : {text}", odds)
        elif b == "double chance":
            parts = [p.strip() for p in text.split(" / ")]
            sides = [_side(p, home, away) for p in parts]
            key = {("HOME", "DRAW"): "HOME_DRAW", ("DRAW", "AWAY"): "DRAW_AWAY", ("HOME", "AWAY"): "HOME_AWAY"}.get(tuple(sides))
            if len(parts) != 2 or key is None:
                raise Unknown(text)
            add("DOUBLE_CHANCE", "", key, f"Double chance : {text}", odds)
        elif b == "les 2 équipes marquent":
            k = {"oui": "YES", "non": "NO"}.get(text.lower())
            if k is None:
                raise Unknown(text)
            add("BOTH_TEAMS_TO_SCORE", "", k, f"Les 2 équipes marquent : {text}", odds)
        elif b in ("plus / moins buts", "plus / moins buts equipe"):
            m = re.fullmatch(r"(Plus|Moins)\s+(\d+[.,]5)", text)
            if not m:
                raise Unknown(text)
            market = "OVER_UNDER"
            if b.endswith("equipe"):
                s = _side(col, home, away)
                if s not in ("HOME", "AWAY"):
                    raise Unknown(col)
                market = f"{s}_OVER_UNDER"
            add(market, _line(m[2]), "OVER" if m[1] == "Plus" else "UNDER",
                f"{'Buts ' + col + ' : ' if col else 'Nombre de buts : '}{m[1]} de {m[2]}", odds)
        elif b == "score exact":
            m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", text)
            if not m:
                raise Unknown(text)
            add("CORRECT_SCORE", "", f"s:{m[1]}-{m[2]}", f"Score exact : {m[1]}-{m[2]}", odds)
        elif b == "mi-temps / fin de match" and period == "FULL_TIME":
            parts = [p.strip() for p in re.split(r"\s+-\s+", text)]
            sides = [_side(p, home, away) for p in parts]
            if len(parts) != 2 or None in sides:
                raise Unknown(text)
            add("HALF_TIME_FULL_TIME", "", f"hf:{sides[0]}|{sides[1]}", f"Mi-temps / fin de match : {text}", odds)
        elif b.startswith("1n2 handicap"):
            m = re.fullmatch(r"(?:N \()?(.+?) \[([+-]?\d+)\]\)?", text)
            if not m:
                raise Unknown(text)
            team = _side(m[1], home, away)
            if team not in ("HOME", "AWAY"):
                raise Unknown(text)
            h = float(m[2])
            line = f"{(h if team == 'HOME' else -h):g}"
            outcome = "DRAW" if text.startswith("N (") else team
            add("EUROPEAN_HANDICAP", line, outcome, f"Handicap : {text}", odds)
        elif b == "face à face handicap buts":
            m = re.fullmatch(r"(.+?) \[([+-]?\d+(?:[.,]\d+)?)\]", text)
            s = _side(m[1], home, away) if m else None
            if s not in ("HOME", "AWAY"):
                raise Unknown(text)
            add("ASIAN_HANDICAP", _line(m[2]), s, f"Handicap asiatique : {text}", odds)
        elif b.startswith("résultat et plus/moins"):
            m = re.fullmatch(r"(.+?) et (plus|moins) (\d+[.,]5)", text)
            s = "DRAW" if m and m[1] == "Match nul" else _side(m[1], home, away) if m else None
            if s is None:
                raise Unknown(text)
            ln, ou = _line(m[3]), "OVER" if m[2] == "plus" else "UNDER"
            add("RESULT_OVER_UNDER", ln, f"rt:{s}|{ou}|{ln}", f"Résultat & nombre de buts : {text}", odds)
        elif b.startswith("résultat et les"):
            m = re.fullmatch(r"(.+?) / (Oui|Non)", text)
            s = _side(m[1], home, away) if m else None
            if s is None:
                raise Unknown(text)
            add("RESULT_BOTH_TEAMS_TO_SCORE", "", f"rb:{s}|{'YES' if m[2] == 'Oui' else 'NO'}",
                f"Résultat & les 2 marquent : {text}", odds)
        elif b in ("equipe gagnera les 2 mi-temps", "equipe gagnera au moins une mi-temps"):
            m = re.fullmatch(r"(.+?) gagnera (?:les 2 mi temps|au moins une mi-temps)", head, re.I)
            s = _side(m[1], home, away) if m else None
            k = {"oui": "YES", "non": "NO"}.get(col.lower())
            if s not in ("HOME", "AWAY") or k is None:
                raise Unknown(head)
            market = f"{s}_WIN_BOTH_HALVES" if "les 2" in b else f"{s}_WIN_EITHER_HALF"
            add(market, "", k, f"{head} : {col}", odds)
        elif b.startswith("nombre de buts") and period == "FULL_TIME" and " - " in card["title"]:
            team = re.split(r"\s+-\s+", card["title"])[1]
            s = _side(team, home, away)
            m = re.fullmatch(r"Exactement (\d+)", text)
            if s not in ("HOME", "AWAY") or not m:
                raise Unknown(text)
            add(f"{s}_EXACT_GOALS", m[1], f"n:{m[1]}", f"Buts exacts {team} : {m[1]}", odds)
        elif b.startswith("nombre exact de buts"):
            m = re.fullmatch(r"(?:Exactement (\d+)|Pas de but)", text)
            if not m:
                raise Unknown(text)
            k = m[1] or "0"
            add("EXACT_TOTAL_GOALS", k, f"n:{k}", f"Nombre exact de buts : {k}", odds)
        elif b.startswith("ecart du gagnant"):
            if text == "Nul":
                add("WINNING_MARGIN", "", "n:nul", "Écart de buts : Nul", odds)
                continue
            m = re.fullmatch(r"(.+?) par (exactement )?(\d+) Buts?( ou plus)?", text, re.I)
            if not m or _side(m[1], home, away) not in ("HOME", "AWAY"):
                raise Unknown(text)
            add("WINNING_MARGIN", "", "n:" + re.sub(r"\s+", " ", text.lower()), f"Écart de buts : {text}", odds)
        elif b == "buteurs" and period == "FULL_TIME":
            market = {"buteur": "ANYTIME_GOALSCORER", "1er buteur": "FIRST_GOALSCORER",
                      "dernier buteur": "LAST_GOALSCORER"}.get(col.lower())
            name = head
            if "," in name:                 # « Lopez, Fermin » → « Fermin Lopez »
                last, first = [x.strip() for x in name.split(",", 1)]
                name = f"{first} {last}"
            if market is None or not player_key(name):
                raise Unknown(col)
            lab = {"ANYTIME_GOALSCORER": "Buteur", "FIRST_GOALSCORER": "Premier buteur", "LAST_GOALSCORER": "Dernier buteur"}
            add(market, "", f"p:{player_key(name)}", f"{lab[market]} : {name}", odds)
        else:
            return []
    return out


def parse_event(page: str, home: str, away: str) -> list[tuple]:
    """Tous les paris compris d'une page de match : [(market, period, line, outcome, libellé, cote)], sans doublon."""
    seen, out = set(), []
    for card in cards(page):
        if SKIP.search(card["title"]):
            continue
        period = period_of(card["title"])
        try:
            rows = _one(card, home, away, period)
        except (Unknown, ValueError, TypeError):
            continue
        for r in rows:
            k = r[:4]
            if k not in seen:
                seen.add(k)
                out.append(r[:4] + (_label(r[4], r[1]),) + r[5:])
    return out


def _label(text: str, period: str) -> str:
    """Libellé affiché : virgule décimale, et la mi-temps toujours écrite (« Moins de 1,5 » d'une 1re mi-temps ne doit
    pas se lire comme un pari sur le match entier)."""
    text = re.sub(r"(\d)\.(\d)", r"\1,\2", text)
    if period != "FULL_TIME" and "mi-temps" not in text.lower():
        text += " (1re mi-temps)" if period == "FIRST_HALF" else " (2e mi-temps)"
    return text


COMPETITION = re.compile(r'href="(?:https://www\.unibet\.fr)?/paris-football/([a-z0-9\-]+/[a-z0-9\-]+)(?:["#?/])')


def competitions(page: str) -> set[str]:
    """Chemins « pays/compétition » cités par une page Unibet (accueil football, page d'un pays, d'une compétition), directement ou
    par le lien d'un de leurs matchs."""
    return {m[1] for m in COMPETITION.finditer(page)}
