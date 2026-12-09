"""Équipes de chaque championnat cette saison : un match n'est rangé dans un championnat que si ses deux équipes y jouent.

Les noms de compétition ne suffisent pas : la « Premier League » de Malte, d'Ukraine ou du pays de Galles, la « Serie A »
d'Équateur ou la deuxième division espagnole passaient sous le nom du grand championnat (constat du 9 décembre 2026 :
30 matchs étrangers sur 67 en Premier League, 18 sur 51 en Liga). Nos statistiques les jugeaient avec les données d'un
autre championnat, et leur résultat n'était jamais trouvé. Les coupes nationales (un club de division inférieure) sortent aussi.

Liste des équipes : les matchs de la saison en cours des fichiers football-data.co.uk déjà téléchargés pour le modèle.
Tant qu'une liste n'est pas sûre (début de saison, fichier absent), rien n'est filtré dans ce championnat.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from . import db
from .config import LEAGUES
from .teams import same_team

log = logging.getLogger("valuebet.membres")
REFRESH = timedelta(hours=12)
MIN_TEAMS = 16


def season_start(now: datetime) -> datetime:
    return datetime(now.year if now.month >= 7 else now.year - 1, 7, 1)


def teams(con, league: str, now: datetime, load=None) -> list[str] | None:
    """Équipes de la saison en cours, gardées 12 h. None si la liste n'est pas sûre."""
    code = LEAGUES.get(league, {}).get("fd")
    if not code:
        return None
    k = f"membres:{league}"
    got = db.kv_get(con, k)
    if got and got.get("at", "") > (now - REFRESH).isoformat():
        return got["teams"] or None
    try:
        if load is None:
            from .sources import football_data
            load = football_data.load
        df = load(code)
        cur = df[df["date"] >= season_start(now)] if not df.empty else df
        T = sorted(set(map(str, cur["home"])) | set(map(str, cur["away"]))) if not cur.empty else []
    except Exception:
        log.exception("Équipes de %s illisibles", league)
        T = []
    T = T if len(T) >= MIN_TEAMS else []
    db.kv_set(con, k, {"at": now.isoformat(), "teams": T})
    return T or None


def belongs(e: dict, T: list[str]) -> bool:
    return all(any(same_team(n or "", t) for t in T) for n in (e["home"], e["away"]))


def purge(con, idx, now: datetime, load=None) -> dict:
    """Retire les matchs à venir hors championnat (et leurs cotes), et classe « non vérifiable » les paris déjà proposés
    sur de tels matchs : leur résultat ne sera jamais trouvé. Renvoie le nombre de matchs écartés par championnat."""
    cache, out, gone = {}, {}, []
    for r in db.rows(con, "SELECT * FROM c_events WHERE start > ?", ((now - timedelta(days=30)).isoformat(),)):
        lg = r["league"]
        if lg not in cache:
            cache[lg] = teams(con, lg, now, load)
        if cache[lg] and not belongs(r, cache[lg]):
            gone.append(r)
            out[lg] = out.get(lg, 0) + 1
    later = [r["id"] for r in gone if r["start"] > now.isoformat()]
    past = [r["id"] for r in gone if r["start"] <= now.isoformat()]
    for i in range(0, len(later), 400):
        ids = later[i:i + 400]
        q = ",".join("?" * len(ids))
        con.execute(f"DELETE FROM c_quotes WHERE event IN ({q})", ids)
        con.execute(f"DELETE FROM c_events WHERE id IN ({q})", ids)
    for i in range(0, len(past), 400):
        ids = past[i:i + 400]
        q = ",".join("?" * len(ids))
        con.execute(f"UPDATE c_picks SET result='non vérifiable', settled_at=? WHERE result IS NULL AND event IN ({q})", (now.isoformat(), *ids))
        for t in ("c_statpicks", "c_proches", "c_track"):
            if db.rows(con, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)):
                con.execute(f"UPDATE {t} SET settled_at=? WHERE settled_at IS NULL AND event IN ({q})", (now.isoformat(), *ids))
    for e in later:
        idx.events.pop(e, None)
    con.commit()
    return out
