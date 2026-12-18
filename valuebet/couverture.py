"""Garde-fou de couverture : aucune compétition importante ne doit manquer (demande de l'utilisateur, 18 décembre 2026).

Le 18 décembre, les 32es de finale de la Coupe de France (32 matchs du 18 au 21) n'existaient pas dans ValueBet : sa page
Unibet avait changé de nom (« coupe-de-france-fff »), Betclic était en pause et The Odds API n'a pas son calendrier.
Rien ne le signalait.

Désormais, toutes les 6 h, le calendrier ESPN (indépendant des bookmakers) des compétitions importantes est comparé à
nos matchs. Un match qu'ESPN annonce dans les 30 prochaines heures et que nous n'avons pas est un trou :
  - ses heures de coup d'envoi servent de calendrier de secours (la page du bookmaker est alors relue à temps) ;
  - le trou est écrit dans l'état du site et le bilan de santé ;
  - une notification « panne » part, une fois par compétition et par jour, pour qu'il soit corrigé."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import requests

from . import db
from .config import CUPS, LEAGUES
from .sources import espn
from .teams import same_team

log = logging.getLogger(__name__)

# compétitions importantes : grands championnats, Ligue 2, coupes d'Europe et coupes nationales
IMPORTANT = ["soccer_france_ligue_one", "soccer_france_ligue_two", "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
             "soccer_germany_bundesliga", "soccer_uefa_champs_league", "soccer_uefa_europa_league",
             "soccer_uefa_europa_conference_league", *sorted(CUPS)]
EVERY_H, AHEAD_DAYS, ALERT_H = 6, 3, 30


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)


def check(con, now: datetime, session=requests, force: bool = False) -> dict:
    """{compétition: {"espn": matchs annoncés sous 30 h, "manquants": [« A – B, heure »]}} ; seulement les trous."""
    last = db.kv_get(con, "couverture") or {}
    if not force and (last.get("at") or "") > (now - timedelta(hours=EVERY_H)).isoformat():
        return last.get("trous") or {}
    ours = db.rows(con, "SELECT league, home, away, start FROM c_events WHERE start > ? AND start < ?",
                   ((now - timedelta(hours=3)).isoformat(), (now + timedelta(days=AHEAD_DAYS + 1)).isoformat()))
    gaps = {}
    for lg in IMPORTANT:
        slug = espn.SLUGS.get(lg)
        if not slug:
            continue
        games = []
        for d in range(AHEAD_DAYS + 1):
            try:
                r = session.get(espn.URL.format(slug=slug), params={"dates": espn.day_param(now + timedelta(days=d))}, timeout=20)
                if r.status_code == 200:
                    games += [g for g in espn.parse(r.json()) if g["t"] and not g["done"] and not g["void"]]
            except Exception as e:
                log.warning("Calendrier ESPN %s : %s", lg, type(e).__name__)
        fut = {(g["h"], g["a"], g["t"]): g for g in games if now < _utc(g["t"]) < now + timedelta(days=AHEAD_DAYS)}.values()
        if not fut:
            continue
        # calendrier de secours : heures de coup d'envoi (lues par `cloud.schedule` si aucun bookmaker ne les a données)
        db.kv_set(con, f"espn_kick:{lg}", sorted({_utc(g["t"]).isoformat() for g in fut}))
        mine = [e for e in ours if e["league"] == lg]
        soon = [g for g in fut if _utc(g["t"]) < now + timedelta(hours=ALERT_H)]
        miss = [g for g in soon if not any(
            abs((_utc(g["t"]) - datetime.fromisoformat(e["start"])).total_seconds()) <= 3 * 3600
            and (same_team(g["h"], e["home"]) or same_team(g["a"], e["away"])) for e in mine)]
        # un ou deux noms mal reconnus ne font pas un trou : il faut au moins un tiers des matchs, ou aucun match chez nous
        if miss and (not mine or len(miss) >= max(2, len(soon) / 3)):
            gaps[lg] = {"espn": len(soon), "chez nous": len(mine), "manquants": [
                f"{g['h']} – {g['a']}, {_utc(g['t']):%d/%m %H:%M} UTC" for g in sorted(miss, key=lambda g: g["t"])[:5]]}
    db.kv_set(con, "couverture", {"at": now.isoformat(), "trous": gaps})
    return gaps


def alert(con, gaps: dict, now: datetime) -> int:
    """Une notification « panne » par compétition mal couverte et par jour."""
    from . import push
    n = 0
    for lg, g in gaps.items():
        k = f"couverture_alerte:{lg}:{now:%Y-%m-%d}"
        if db.kv_get(con, k):
            continue
        name = LEAGUES.get(lg, {}).get("name", lg)
        try:
            push.send(con, f"ValueBet : {name} pas couverte",
                      f"{g['espn']} matchs annoncés dans les 30 h, {len(g['manquants'])} absents de ValueBet "
                      f"(ex. {g['manquants'][0]}). À corriger.", tag=f"couverture-{lg}", kind="panne")
        except Exception as e:
            log.warning("Notification couverture : %s", type(e).__name__)
        db.kv_set(con, k, 1)
        n += 1
    return n
