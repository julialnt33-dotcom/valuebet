"""Feuilles de match : qui est annoncé ce soir, et qui ne l'est pas.

Aucune source gratuite ne publie les compositions. Mais football-data.org ajoute le match du soir au nombre de matchs joués de
chaque joueur dès que les équipes sont annoncées (constat du 8 décembre 2026). On lit donc ce compteur plusieurs heures avant
le match, puis dans l'heure qui précède : un joueur dont le compteur a avancé d'un match est annoncé.

La liste ne contient que les joueurs qui ont déjà marqué ou fait une passe cette saison, ce sont ceux que l'on classe. Si trop peu de compteurs
ont bougé dans une équipe, sa feuille n'est pas sortie : on ne conclut rien.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta

import requests

from . import db, joueurs
from .teams import same_team

log = logging.getLogger("valuebet.feuilles")
COMPS = {"soccer_epl": "PL", **{v: k for k, v in joueurs.FDO_COMPS.items() if v}}
OPEN, CLOSE = timedelta(minutes=75), timedelta(minutes=3)        # fenêtre de lecture avant le coup d'envoi
MIN_IN = 4                                                       # compteurs avancés dans une équipe pour croire à sa feuille


def _counts(rows: list[dict]) -> dict:
    out = {}
    for p in rows:
        out.setdefault(p["team"], {})[p["id"]] = [p["played"], p["keys"]]
    return out


def compare(base: dict, now: dict, team: str) -> tuple[set, set] | None:
    """(clés des joueurs annoncés, clés des absents) d'une équipe, ou None si sa feuille n'est pas sortie."""
    name = next((t for t in now if same_team(t, team)), None)
    if name is None or name not in base:
        return None
    yes, no = [], []
    for pid, (n, keys) in now[name].items():
        old = base[name].get(pid)
        if old is not None:
            (yes if n == old[0] + 1 else no).append(keys)
    if len(yes) < MIN_IN:
        return None
    inn = {k for L in yes for k in L}
    return inn, {k for L in no for k in L} - inn


def update(con, now: datetime, session=requests, wait=time.sleep) -> dict:
    """Lit les compteurs quand il le faut et renvoie {match: {"in": [...], "out": [...]}} des matchs à venir."""
    key = (os.environ.get("FOOTBALL_DATA_KEY") or "").strip()
    known = {k: v for k, v in (db.kv_get(con, "feuilles") or {}).items() if v["start"] > (now - timedelta(hours=3)).isoformat()}
    if not key:
        return {}
    iso, calls = (lambda d: d.isoformat()), 0
    for league, comp in COMPS.items():
        ev = db.rows(con, "SELECT * FROM c_events WHERE league=? AND start > ? AND start < ?", (league, iso(now - timedelta(hours=4)), iso(now + timedelta(hours=30))))
        if not ev:
            continue
        gap = [datetime.fromisoformat(e["start"]) - now for e in ev]
        base, last = db.kv_get(con, f"feuille_base:{comp}"), db.kv_get(con, f"feuille_lue:{comp}") or ""
        soon = [e for e, g in zip(ev, gap) if CLOSE <= g <= OPEN and e["id"] not in known]
        calm = all(g > timedelta(minutes=100) for g in gap)                  # ni match en cours, ni feuille déjà sortie
        need_base = calm and (not base or base["at"] < iso(now - timedelta(hours=8)))
        need_sheet = soon and base and base["at"] > iso(now - timedelta(hours=40)) and last < iso(now - timedelta(minutes=9))
        if not (need_base or need_sheet):
            continue
        try:
            if calls:
                wait(7)                                                      # offre gratuite : 10 requêtes par minute
            calls += 1
            rows = joueurs.parse_fdo(joueurs._get(session, f"{joueurs.FDO}{comp}/scorers?limit=500", {"X-Auth-Token": key}), comp)
        except Exception as e:
            log.warning("Feuilles de match %s : %s", comp, type(e).__name__)
            continue
        c = _counts(rows)
        if need_base:
            db.kv_set(con, f"feuille_base:{comp}", {"at": iso(now), "n": c})
            continue
        db.kv_set(con, f"feuille_lue:{comp}", iso(now))
        for e in soon:
            sides = [compare(base["n"], c, e["home"]), compare(base["n"], c, e["away"])]
            if all(sides):                                                   # les deux feuilles sortent ensemble
                known[e["id"]] = {"start": e["start"], "in": sorted(sides[0][0] | sides[1][0]), "out": sorted((sides[0][1] | sides[1][1]) - sides[0][0] - sides[1][0])}
    db.kv_set(con, "feuilles", known)
    con.commit()
    return known
