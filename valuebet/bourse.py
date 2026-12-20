"""Le juste prix en temps réel : la bourse Smarkets, relue à chaque passage, réunie avec Pinnacle.

Pourquoi (tests du 20 décembre 2026, `claude/valuebet-modele-ideal.md`) :
- Sur 7 332 matchs passés, le prix d'une bourse (Betfair) est aussi précis que celui de Pinnacle (log loss 0,9892 et 0,9888), et la
  moyenne des deux vaut le meilleur des deux. Pinnacle était lu 3 ou 4 fois par jour (quota), la bourse l'est tous les quarts d'heure.
- Ajouter nos statistiques au marché n'améliore rien de mesurable : ce que rapporte un pari suit son prix. Le bon levier est donc de
  comparer chaque cote au juste prix DU MOMENT, et de relire les bookmakers dès que ce prix bouge.

Fonctionnement :
1. `refresh` : relevé de la bourse (matchs proches à chaque passage, les autres moins souvent), et court historique du 1N2 et des buts ;
2. `blend` : remplace les cotes Pinnacle d'un match par le prix de référence (bourse et Pinnacle, selon leur précision et leur âge).
   Tout le reste de ValueBet, qui se compare à « Pinnacle », en profite sans changer ;
3. `fresh` : une cote française lue avant un mouvement du marché n'est plus utilisée tant que sa page n'a pas été relue ;
4. `moved` : les matchs dont le marché a bougé depuis la dernière lecture d'un bookmaker, à relire tout de suite ;
5. au coup d'envoi, le dernier relevé est le prix de clôture, le meilleur juge de la qualité d'un pari (CLV).
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import db
from .board_engine import SHARP, TARGETS, no_vig
from .boards import PLAYER_MARKETS, Quote
from .sources import smarkets as S
from .sources.direct import Refused

HORIZON_H, LIST_MIN, MAP_H, PAUSE_H = 168, 60, 12, 6
CALLS = 18                           # appels « carnets » par passage (l'API en accepte 20 par minute)
USE_H = 8                            # un relevé de la bourse plus vieux ne sert plus de référence (sauf clôture)
ERR_EX, SPREAD_PART = 0.003, 0.25    # imprécision de la bourse : 0,3 point, plus un quart de l'écart acheteur / vendeur
ERR_PIN, PER_H, AGE_MAX = 0.005, 0.002, 0.015        # … de Pinnacle, et de son âge (points de chance par heure)
THIN = 0.03                          # 1N2 trop peu échangé (coupes, petits clubs) : le match n'a pas de juste prix fiable
MAX_SPREAD, TIGHT = 0.05, 0.03       # pari trop large : ignoré ; assez serré pour servir à reconstituer les autres (`tight`)
REMAP = 12                           # listes de marchés renouvelées par passage, au plus (les anciennes servent en attendant)
MOVED = 0.015                        # le marché a bougé : 1,5 point de chance sur le 1N2 ou sur plus de 2,5 buts
STILL_PIN = 0.01                     # Pinnacle seul sur un pari : gardé si la bourse n'a pas bougé d'un point depuis son relevé
NEAR_H, NEAR_GAP = 2, 0.02           # sans historique : relevés à moins de 2 h, ou 1N2 du bookmaker à 2 points de la référence
WRONG = 0.12                         # écart avec les bookmakers qui trahit un match mal rapproché

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_bourse (event TEXT PRIMARY KEY, sm TEXT, map TEXT, map_at TEXT, p TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS c_bourse_h (event TEXT, at TEXT, h REAL, d REAL, a REAL, g REAL, PRIMARY KEY (event, at));
"""
RES = [("MATCH_RESULT", "FULL_TIME", "", o) for o in ("HOME", "DRAW", "AWAY")]
KEYS = RES + [("OVER_UNDER", "FULL_TIME", "2.5", "OVER")]


@dataclass
class Book:
    """Relevé de la bourse pour un match."""
    at: str
    p: dict                                         # {(marché, période, ligne, issue): (chance, écart acheteur / vendeur)}
    hist: list = field(default_factory=list)        # [(date, (domicile, nul, extérieur, plus de 2,5 buts))], du plus ancien au plus récent

    def now(self) -> tuple:
        return tuple(self.p.get(k, (None,))[0] for k in KEYS)

    def drift(self, since: str) -> float | None:
        """Plus grand mouvement du marché depuis cette date (points de chance), ou None si l'historique ne remonte pas si loin.
        Point de départ : le relevé qui précède cette date (la bourse est lue juste avant les bookmakers), jamais un plus récent, qui
        cacherait un mouvement survenu dans les minutes suivantes."""
        i = bisect_right([h[0] for h in self.hist], since) - 1
        if i < 0:
            if not self.hist or self.hist[0][0] > _plus(since, 20):
                return None
            i = 0
        gaps = [abs(a - b) for a, b in zip(self.now(), self.hist[i][1]) if a is not None and b is not None]
        return max(gaps) if gaps else None


def _plus(iso: str, minutes: float) -> str:
    return (datetime.fromisoformat(iso) + timedelta(minutes=minutes)).isoformat()


def _hours(a: str, b: str) -> float:
    return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()) / 3600


def _logit(p: float) -> float:
    p = min(max(p, 1e-5), 1 - 1e-5)
    return math.log(p / (1 - p))


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def prepare(con) -> None:
    con.executescript(SCHEMA)


# ------------------------------------------------------------------ 1. relevé
def every(minutes: float) -> float:
    """Minutes entre deux relevés d'un match, selon le temps avant le coup d'envoi."""
    return 0 if minutes <= 24 * 60 else 55 if minutes <= 48 * 60 else 170


def refresh(con, events: dict, now: datetime, api: S.Client | None = None, only: set | None = None) -> dict:
    """Relève la bourse pour les matchs de ValueBet. `only` : ces matchs seulement, sans relire le calendrier (veille d'avant-match)."""
    prepare(con)
    pause = db.kv_get(con, "direct_pause:smarkets") or {}
    if pause.get("until", "") > now.isoformat():
        return {"état": f"en pause ({pause.get('why')})"}
    api = api or S.Client()
    soon = {k: e for k, e in events.items() if now + timedelta(minutes=2) < e["start"] <= now + timedelta(hours=HORIZON_H)
            and (only is None or k in only)}
    rep: dict = {"matchs": 0}
    if not soon:
        return rep
    try:
        lst = db.kv_get(con, "bourse_liste") or {}
        if only is None and (lst.get("at") or "") < (now - timedelta(minutes=LIST_MIN - 2)).isoformat():
            found = S.events(api, now, HORIZON_H)
            if found:
                lst = {"at": now.isoformat(), "ev": [{**e, "start": e["start"].isoformat()} for e in found]}
                db.kv_set(con, "bourse_liste", lst)
        pairs = S.pair([{**e, "start": datetime.fromisoformat(e["start"])} for e in lst.get("ev") or []], soon)
        have = {r["event"]: r for r in db.rows(con, "SELECT * FROM c_bourse")}
        due = []
        for eid, x in pairs.items():
            r, m = have.get(eid), (soon[eid]["start"] - now).total_seconds() / 60
            same = r is not None and r["sm"] == x["id"]
            if only is None and same and r["at"] and _hours(r["at"], now.isoformat()) * 60 < every(m):
                continue
            due.append((m, eid, x["id"], r if same else None))
        maps, size, renewed = {}, 0, 0
        for m, eid, sm, r in sorted(due, key=lambda d: d[:2]):
            if size >= CALLS * S.CHUNK * 0.97:
                rep["en attente"] = rep.get("en attente", 0) + 1
                continue
            old = json.loads(r["map"]) if r and r["map"] else None
            if old and (r["map_at"] > (now - timedelta(hours=MAP_H)).isoformat() or renewed >= REMAP):
                mp = old
            else:
                renewed += old is not None
                try:
                    mp = S.book_map(api, sm)
                except S.Busy:
                    if old is None:
                        rep["en attente"] = rep.get("en attente", 0) + 1
                        continue
                    mp = old
            if mp is not old:
                con.execute("INSERT OR REPLACE INTO c_bourse(event, sm, map, map_at, p, at) VALUES(?,?,?,?,?,?)",
                            (eid, sm, json.dumps(mp), now.isoformat(), r["p"] if r else None, r["at"] if r else None))
            maps[eid] = mp
            size += len(mp)
        got = S.books(api, [m for mp in maps.values() for m in mp])
        at = now.isoformat()
        for eid, mp in maps.items():
            p = S.chances(mp, got)
            if all(k in p for k in RES):
                _save(con, eid, p, at)
                rep["matchs"] += 1
        rep["non trouvés"] = len(soon) - len(pairs)
    except Refused as e:
        db.kv_set(con, "direct_pause:smarkets", {"until": (now + timedelta(hours=PAUSE_H)).isoformat(), "why": str(e)})
        rep["refus"] = str(e)
    except Exception as e:                              # adresse, réseau, format : le type suffit (journaux publics)
        rep["erreur"] = type(e).__name__
    con.execute("DELETE FROM c_bourse WHERE event NOT IN (SELECT id FROM c_events)")
    con.execute("DELETE FROM c_bourse_h WHERE at < ?", ((now - timedelta(days=8)).isoformat(),))
    con.commit()
    rep["appels"] = api.calls
    return rep


def _save(con, eid: str, p: dict, at: str) -> None:
    con.execute("UPDATE c_bourse SET p=?, at=? WHERE event=?", (json.dumps([[*k, round(v[0], 5), round(v[1], 4)] for k, v in p.items()]), at, eid))
    vals = [round(p[k][0], 4) if k in p else None for k in KEYS]
    last = con.execute("SELECT h, d, a, g FROM c_bourse_h WHERE event=? ORDER BY at DESC LIMIT 1", (eid,)).fetchone()
    if last is None or any((a is None) != (b is None) or (a is not None and abs(a - b) >= 0.002) for a, b in zip(vals, tuple(last))):
        con.execute("INSERT OR REPLACE INTO c_bourse_h VALUES(?,?,?,?,?,?)", (eid, at, *vals))


def solid(p: dict) -> bool:
    """1N2 assez échangé pour servir de juste prix (écart acheteur / vendeur de `THIN` au plus)."""
    return all(k in p and p[k][1] <= THIN for k in RES)


def load(con, now: datetime | None = None, event: str | None = None, before: str | None = None) -> dict[str, Book]:
    """{match: relevé}, matchs assez échangés seulement. `now` : relevés de moins de `USE_H`. `event` et `before` : dernier relevé
    d'un match avant son coup d'envoi."""
    prepare(con)
    hist = defaultdict(list)
    for r in db.rows(con, "SELECT * FROM c_bourse_h" + (" WHERE event=?" if event else "") + " ORDER BY at", (event,) if event else ()):
        hist[r["event"]].append((r["at"], (r["h"], r["d"], r["a"], r["g"])))
    out = {}
    for r in db.rows(con, "SELECT event, p, at FROM c_bourse WHERE p IS NOT NULL" + (" AND event=?" if event else ""), (event,) if event else ()):
        if (now is not None and r["at"] < (now - timedelta(hours=USE_H)).isoformat()) or (before is not None and r["at"] > before):
            continue
        p = {tuple(x[:4]): (x[4], x[5]) for x in json.loads(r["p"])}
        if solid(p):
            out[r["event"]] = Book(r["at"], p, hist[r["event"]])
    return out


# ------------------------------------------------------------------ 2. prix de référence
def trusted(eid: str, bk: Book, nv: dict) -> bool:
    """1N2 assez échangé, et proche de celui des bookmakers (sinon : match mal rapproché)."""
    if not solid(bk.p):
        return False
    for k in RES:
        ours = [x for b, x in nv.get((eid, *k), {}).items() if b in TARGETS or b == SHARP]
        if ours and abs(bk.p[k][0] - sum(ours) / len(ours)) > WRONG:
            return False
    return True


def tight(quotes: list[Quote]) -> list[Quote]:
    """Prix de référence assez précis pour reconstituer la loi des scores d'un match (tous, s'il y en a trop peu)."""
    good = [q for q in quotes if q.err <= ERR_EX + SPREAD_PART * TIGHT + 1e-9 or q.market == "MATCH_RESULT"]
    return good if sum(q.period == "FULL_TIME" for q in good) >= 6 else quotes


def blend(quotes: list[Quote], exchange: dict[str, Book]) -> list[Quote]:
    """Cotes françaises inchangées ; cotes Pinnacle remplacées, pour chaque match suivi par la bourse, par le prix de référence
    (cote sans marge, à l'heure du relevé de la bourse, avec son imprécision `err`)."""
    if not exchange:
        return quotes
    nv = no_vig(quotes)
    pin, pin_at = defaultdict(dict), {}
    for q in quotes:
        if q.book == SHARP and SHARP in nv.get(q.sel, {}):
            pin[q.event][q.sel[1:]] = nv[q.sel][SHARP]
            pin_at[q.event] = min(pin_at.get(q.event, "9"), q.fetched_at)
    here = {q.event for q in quotes}
    # bourse en panne depuis plus d'une heure et Pinnacle relu entre-temps : Pinnacle seul
    use = {eid: bk for eid, bk in exchange.items() if eid in here and pin_at.get(eid, "") <= _plus(bk.at, 60) and trusted(eid, bk, nv)}
    out = [q for q in quotes if q.book != SHARP or q.event not in use]
    for eid, bk in use.items():
        d = bk.drift(pin_at[eid]) if eid in pin_at else None
        age = _hours(pin_at[eid], bk.at) if eid in pin_at else 0.0
        e_pin = ERR_PIN + (min(d, AGE_MAX) if d is not None else min(AGE_MAX, PER_H * age))
        ref = {}                                                # {pari: (chance, imprécision)}
        for k, (p, w) in bk.p.items():
            if w > MAX_SPREAD:
                continue
            e = ERR_EX + SPREAD_PART * w
            x = pin.get(eid, {}).get(k)
            if x is not None:
                a, b = 1 / e ** 2, 1 / e_pin ** 2
                p, gap = _sig((a * _logit(p) + b * _logit(x)) / (a + b)), abs(p - x)
                e = max(ERR_EX, math.hypot(1 / math.sqrt(a + b), gap * math.sqrt(a * b) / (a + b)))
            ref[k] = (p, e)
        if d is not None and d <= STILL_PIN or d is None and age <= 1:
            for k, x in pin.get(eid, {}).items():               # paris que la bourse ne cote pas, Pinnacle encore valable
                ref.setdefault(k, (x, e_pin))
        groups = defaultdict(list)
        for k, (p, e) in ref.items():
            q = Quote(eid, SHARP, k[0], k[1], k[2], k[3], "", 0.0, bk.at, e)
            groups[q.group].append((q, p))
        for g in groups.values():
            total = sum(p for _, p in g)
            if len(g) >= 2 and 0.97 <= total <= 1.03:           # marché complet : les issues totalisent 100 %
                for q, p in g:
                    q.odds = total / p / (1 + 1e-9)
                    out.append(q)
    return out


# ------------------------------------------------------------------ 3. cotes encore valables
def fresh(quotes: list[Quote], exchange: dict[str, Book]) -> list[Quote]:
    """Retire les cotes françaises lues avant un mouvement du marché : leur prix d'aujourd'hui est inconnu tant que la page du
    bookmaker n'a pas été relue. Les cotes de joueurs, peu liées au 1N2, sont gardées."""
    if not exchange:
        return quotes
    nv, ref, move = no_vig(quotes), {}, defaultdict(float)
    for q in quotes:
        if q.book == SHARP:
            ref[q.event] = q.fetched_at
    for sel, b in nv.items():
        if sel[1:] in RES and SHARP in b:
            for k, p in b.items():
                move[(sel[0], k)] = max(move[(sel[0], k)], abs(p - b[SHARP]))
    memo, out = {}, []
    for q in quotes:
        if q.book == SHARP or q.event not in exchange or q.event not in ref or q.market in PLAYER_MARKETS:
            out.append(q)
            continue
        k = (q.event, q.book, q.fetched_at)
        if k not in memo:
            d = exchange[q.event].drift(q.fetched_at)
            memo[k] = d <= MOVED if d is not None else \
                _hours(q.fetched_at, ref[q.event]) <= NEAR_H or move.get((q.event, q.book), 1.0) <= NEAR_GAP
        if memo[k]:
            q.still = True
            out.append(q)
    return out


# ------------------------------------------------------------------ 4. matchs à relire tout de suite
def moved(con, exchange: dict[str, Book], events: dict, now: datetime, hours: float = 30) -> dict[str, float]:
    """{match: mouvement} pour les matchs proches dont le marché a bougé depuis la dernière lecture d'Unibet ou de Winamax."""
    last: dict[str, str] = {}
    for r in db.rows(con, "SELECT event, book, MIN(fetched_at) t FROM c_quotes WHERE book IN ('unibet-fr', 'winamax') AND market='MATCH_RESULT'"
                          " AND period='FULL_TIME' GROUP BY event, book"):
        last[r["event"]] = min(last.get(r["event"], "9"), r["t"])
    out = {}
    for eid, bk in exchange.items():
        e = events.get(eid)
        if e is None or eid not in last or not now + timedelta(minutes=5) < e["start"] <= now + timedelta(hours=hours):
            continue
        d = bk.drift(last[eid])
        if d is not None and d >= MOVED:
            out[eid] = round(d, 4)
    return out
