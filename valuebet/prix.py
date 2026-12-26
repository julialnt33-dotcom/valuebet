"""Onglet Stats, règle du 20 décembre 2026 : le prix d'abord, et une liste figée.

Pourquoi (tests du 20 décembre 2026) :
- L'ancienne règle comparait chaque cote à nos seules statistiques. Rejouée sur 7 665 matchs de championnat (cote moyenne du
  marché), elle perd 13 % sur les paris « sûrs » et 11 % sur les autres : annoncés à 53 % de chances, les « sûrs » passent
  38 fois sur 100. Là où nos statistiques contredisent le marché, c'est le marché qui a raison.
- Sur 12 442 matchs (août 2024 à décembre 2026), ce qu'un pari rapporte suit le prix payé : cote × chance de Pinnacle. Ajouter
  nos statistiques au marché n'améliore rien de mesurable sur le résultat et sur les buts.
- En conditions réelles (256 paris, 4 au 20 décembre), les paris de Stats étaient pris 13 % sous le juste prix de Pinnacle, et
  15 % sous le juste prix au coup d'envoi. Leur bilan (+6 %) tenait à la chance.
- Au-delà de la cote 6, un pari pris au hasard perd 28 % : le bookmaker y prend beaucoup plus de marge.

Règle :
1. Juste prix = prix du marché en temps réel (`bourse` : Smarkets et Pinnacle réunis), direct ou reconstitué à partir des autres
   cotes du match, avec une petite part de nos statistiques (poids appris, `oddsmaker.tracker`). Match que la bourse ne suit pas :
   Pinnacle sans marge s'il est récent, sinon moyenne sans marge d'au moins deux bookmakers, si nos statistiques sont d'accord.
2. Retour attendu = cote × chance prudente (la chance, moins l'imprécision de la référence et de son âge). Un pari entre dans
   la liste à partir de 0,97 ; au-dessus de 1, il paie plus que le juste prix.
3. Trois paris au plus par match (deux jusqu'au 22 décembre 2026), jamais deux qui dépendent du même scénario ni deux qui
   s'opposent (mesuré sur la grille des scores : `corr`). Demandes de l'utilisateur, 20 et 22 décembre 2026.
4. La liste du jour est figée (cote comprise) à 9 h. Ensuite, un pari n'est ajouté que s'il paie plus que le juste prix, ou si
   son match n'avait pas encore de cotes à 9 h. Rien n'est retiré : Progrès compte exactement ce qui a été proposé (avant, les
   paris retirés avant leur match disparaissaient du bilan). Demande de l'utilisateur, 20 décembre 2026.
5. « Les plus intéressants du jour » : une section à part, sous la liste, du meilleur au moins bon retour attendu. Le seuil de la
   liste ne change pas. Demandes de l'utilisateur du 26 décembre 2026 : 5 paris d'abord, puis entre 15 et 25 le même jour.
   Jusqu'à 25 paris à 0,94 ou plus ; s'il y en a moins de 15, complétés par les meilleurs suivants, jamais sous 0,90. 2 paris au plus
   par match, liste comprise : une place reste libre pour un ajout de la liste. Figés, comptés dans Progrès, bilan à part (`proche`).
   Mesuré ce jour-là : 30 matchs, 6 paris à 0,95 ou plus, 18 à 0,94 (moyenne 0,949) ; le lendemain, 18 matchs, 8 paris à 0,94 et 15
   en descendant à 0,91 (moyenne 0,937). Coût attendu : 5 à 6 centimes par euro misé, 10 au pire.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import numpy as np

from . import db, implied, stats_picks, stats_track
from .board_engine import BIAS_MAX, SHARP, TARGETS, _oclass, market_bias, no_vig
from .boards import PLAYER_MARKETS
from .learning import outcome_result, verifiable
from .oddsmaker.tracker import group
from .stats_picks import _logit, _sig

PARIS = ZoneInfo("Europe/Paris")
FLOOR, GREAT = 0.97, 1.00            # retour attendu minimum : à 9 h (ou à la première analyse du match), puis pour un ajout
TOO_GOOD = 1.12                      # au-delà, presque toujours un pari mal reconnu : laissé à « À jouer », qui a ses contrôles
MIN_ODDS, MAX_ODDS = 1.20, 4.0
PER_MATCH, PER_DAY, EXTRA = 3, 10, 5
# « Les plus intéressants du jour » : jusqu'à NEAR_MAX à NEAR_FLOOR ou plus, puis complétés jusqu'à NEAR_MIN sans passer sous NEAR_LOW
NEAR_FLOOR, NEAR_LOW, NEAR_MIN, NEAR_MAX, NEAR_PER_MATCH = 0.94, 0.90, 15, 25, 2
SAME, OPPOSITE = 0.35, -0.20         # corrélation entre deux paris d'un même match
OPEN_H = 9                           # heure de Paris de la liste du jour
BOOK_AGE_H, PIN_GAP_H, SAME_TIME_H = 8, 8, 3
# Deux relevés à plus de 2 h d'écart : si le 1N2 du bookmaker n'est plus à 2 points de celui de Pinnacle, c'est que le marché a
# bougé entre les deux (compositions, blessures), pas que le bookmaker paie trop. Constat du 20 décembre : 32 « bons prix » d'un
# coup sur les 5 matchs du soir, avec un Pinnacle de l'après-midi.
NEAR_H, MOVED = 2, 0.02
ERR = {"Pinnacle": 0.0, "Pinnacle reconstitué": 0.008, "bourse": 0.0, "bourse reconstituée": 0.006, "bookmakers": 0.012}      # imprécision de la référence (points de chance)
ERR_PER_H, ERR_AGE_MAX = 0.002, 0.015                                            # … et de son âge par rapport à la cote


# ------------------------------------------------------------------ juste prix
def _hours(a: str, b: str) -> float:
    return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()) / 3600


def candidates(quotes: list, events: dict, mps: dict, applier, imps: dict | None, now: datetime, floor: float | None = None,
               odds: tuple[float, float] = (MIN_ODDS, MAX_ODDS), per_book: bool = False, age_h: float = BOOK_AGE_H) -> tuple[list[dict], dict]:
    """Chaque pari des matchs `events` au-dessus de `floor` (FLOOR par défaut), à sa meilleure cote (ou à celle de chaque bookmaker si
    `per_book` : combinés et freebets se jouent chez un seul), et ce qu'on sait de chaque match :
    {match: {"ref": source du juste prix ou None, "best": meilleur retour attendu trouvé}}."""
    floor = FLOOR if floor is None else floor
    quotes = [q for q in quotes if q.event in events]
    nv = no_vig(quotes)
    by_sel = defaultdict(dict)
    for q in quotes:
        by_sel[q.sel][q.book] = q
    bias = market_bias(by_sel)
    sharp, sharp_at, main_at = defaultdict(dict), {}, {}       # plus ancienne cote Pinnacle du match (prix reconstitués), et âge de son 1N2
    for sel, b in by_sel.items():
        if SHARP in b:
            sharp_at[sel[0]] = min(sharp_at.get(sel[0], "9"), b[SHARP].fetched_at)
            if sel[1] == "MATCH_RESULT":
                main_at[(sel[0], sel[2])] = b[SHARP].fetched_at
            if SHARP in nv.get(sel, {}):
                sharp[sel[0]][sel[1:]] = nv[sel][SHARP]
    wide = {}                    # matchs suivis par la bourse ; (match, période) : imprécision de son 1N2, reportée sur les prix reconstitués
    for q in quotes:
        if q.book == SHARP and q.err:
            wide[q.event] = 0.0
            if q.market == "MATCH_RESULT":
                wide[(q.event, q.period)] = max(q.err, wide.get((q.event, q.period), 0.0)) * 0.5
    move = defaultdict(float)                             # (match, bookmaker) -> plus grand écart de son 1N2 avec celui de Pinnacle
    for sel, probs in nv.items():
        if sel[1] == "MATCH_RESULT" and sel[2] == "FULL_TIME" and SHARP in probs:
            for b, x in probs.items():
                move[(sel[0], b)] = max(move[(sel[0], b)], abs(x - probs[SHARP]))
    far = stats_picks._incoherent(quotes, events, mps)
    info = {eid: {"ref": None, "best": None} for eid in events}
    out = []
    for sel, books in by_sel.items():
        eid, market, period, line, outcome = sel
        e = events[eid]
        if e["start"] <= now + timedelta(minutes=5) or market in PLAYER_MARKETS or not verifiable(market, period, e["league"]):
            continue
        typ = group(market, period)
        if typ.split(" · ")[0] in stats_picks.EXCLUDED:
            continue
        ours = [q for b, q in books.items() if b in TARGETS and _hours(q.fetched_at, now.isoformat()) <= age_h
                and abs(math.log(bias.get((b, market, period, _oclass(outcome)), 1.0))) <= math.log(BIAS_MAX)]
        if not ours:
            continue
        mp = mps.get(eid)
        pm = mp.prob(market, period, line, outcome, e["home"], e["away"]) if mp is not None and getattr(mp, "elo_ok", True) else None
        w = 0.05
        if pm is not None and not hasattr(mp, "elo") and applier is not None:
            pm, w_ = applier.adjust(market, period, pm)
            w = w_ if w_ is not None else w
        for q in ours if per_book else [max(ours, key=lambda x: x.odds)]:
            # 1. juste prix : Pinnacle (assez récent par rapport à la cote), sinon les bookmakers entre eux
            p, ref, gap, doubt = None, None, 0.0, 0.0
            if eid in sharp_at:
                direct = nv.get(sel, {}).get(SHARP)
                t = books[SHARP].fetched_at if direct is not None else main_at.get((eid, period)) if market in ("DOUBLE_CHANCE", "DRAW_NO_BET") else None
                gap = _hours(q.fetched_at, t or sharp_at[eid])
                if gap <= max(PIN_GAP_H, age_h) and (q.still or gap <= NEAR_H or move.get((eid, q.book), 1.0) <= MOVED):
                    p = direct if direct is not None else implied.derived((imps or {}).get(eid), sharp[eid], market, period, line, outcome)
                    live = eid in wide                        # prix de la bourse (`bourse.blend`), avec sa propre imprécision
                    # double chance et remboursé si nul : simple calcul à partir du 1N2, aussi précis que lui
                    exact = direct is not None or (market in ("DOUBLE_CHANCE", "DRAW_NO_BET") and ("MATCH_RESULT", period, "", "HOME") in sharp[eid])
                    ref = ("bourse" if live else "Pinnacle") if exact else "bourse reconstituée" if live else "Pinnacle reconstitué"
                    doubt = books[SHARP].err if direct is not None else wide.get((eid, period), wide.get((eid, "FULL_TIME"), 0.0)) \
                        + (0.0 if exact else max(0.0, getattr((imps or {}).get(eid), "fit_error", 0.0) - 0.003))
            pin = p
            if p is None:
                near = [nv[sel][b] for b, x in books.items() if b in TARGETS and b in nv.get(sel, {}) and _hours(x.fetched_at, q.fetched_at) <= SAME_TIME_H]
                if len(near) < 2 or pm is None or eid in far:
                    continue
                p, ref, gap, doubt = sum(near) / len(near), "bookmakers", 0.0, 0.0
            if not 0 < p < 1:
                continue
            info[eid]["ref"] = ("bourse" if eid in wide else "Pinnacle") if pin is not None else info[eid]["ref"] or "bookmakers"
            if not odds[0] <= q.odds <= odds[1]:
                continue
            # 2. chance retenue, puis retour attendu une fois retirée l'imprécision de la référence
            prob = _sig((1 - w) * _logit(p) + w * _logit(pm)) if pm is not None else p
            low = prob - ERR[ref] - doubt - min(ERR_AGE_MAX, ERR_PER_H * gap)
            back = q.odds * low
            if ref == "bookmakers" and q.odds * pm < 1:           # sans Pinnacle, il faut aussi l'accord de nos statistiques
                continue
            if back > TOO_GOOD:
                continue
            if info[eid]["best"] is None or back > info[eid]["best"]:
                info[eid]["best"] = round(back, 4)
            if back < floor:
                continue
            out.append({"of": "team", "event": eid, "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(),
                        "market": market, "period": period, "line": line, "outcome": outcome, "label": q.label, "book": q.book, "book_name": TARGETS[q.book],
                        "odds": q.odds, "prob": round(prob, 4), "prob_low": round(low, 4), "fair_odds": round(1 / prob, 2), "ret": round(back, 4),
                        "min_odds": math.ceil(floor / low * 100 - 1e-9) / 100, "ref": ref, "pinnacle": round(pin, 4) if pin is not None else None,
                        "p_stats": round(pm, 4) if pm is not None else None, "type": typ, "fetched_at": q.fetched_at,
                        "others": {TARGETS[b]: x.odds for b, x in books.items() if b in TARGETS and b != q.book}})
    return out, info


# ------------------------------------------------------------------ où jouer un freebet
FREE_ODDS, FREE_HOURS, FREE_SHOW = (2.5, 6.0), 72, 3


def freebets(quotes: list, events: dict, mps: dict, applier, imps: dict | None, now: datetime) -> list[dict]:
    """Les meilleurs paris pour un freebet (mise offerte, non rendue), bookmaker par bookmaker.

    Un freebet gagnant ne paie que le bénéfice : il rapporte en moyenne (cote − 1) × chance. Sur les cotes françaises de décembre 2026,
    c'est 36 % du freebet en moyenne entre 1,50 et 2 de cote, et 66 à 69 % sur le meilleur pari du jour entre 3 et 6. Au-delà de 6, on
    gagne quelques points de plus, mais le pari passe une fois sur dix environ."""
    near = {k: e for k, e in events.items() if e["start"] <= now + timedelta(hours=FREE_HOURS)}
    best = defaultdict(list)
    for c in candidates(quotes, near, mps, applier, imps, now, floor=0.0, odds=FREE_ODDS, per_book=True, age_h=12)[0]:
        best[c["book"]].append({**{k: c[k] for k in ("event", "match", "league", "start", "label", "market", "period", "line", "outcome", "book",
                                                     "book_name", "odds", "prob", "fetched_at", "ref")}, "free": round((c["odds"] - 1) * c["prob_low"], 4)})
    out = []
    for book, L in best.items():
        seen = set()
        for c in sorted(L, key=lambda c: -c["free"]):
            if c["event"] not in seen and len(seen) < FREE_SHOW:
                seen.add(c["event"])
                out.append(c)
    return sorted(out, key=lambda c: (list(TARGETS).index(c["book"]), -c["free"]))


# ------------------------------------------------------------------ deux paris d'un même match : proches, opposés ?
_N = 6


@lru_cache(maxsize=4096)
def _results(market: str, period: str, line: str, outcome: str) -> np.ndarray | None:
    """Règlement du pari (1 passé, 0,5 remboursé, 0 perdu) pour chaque score possible des deux mi-temps."""
    out, memo = np.full((_N,) * 4, np.nan), {}
    halves = period != "FULL_TIME" or "HAL" in market
    for h1, a1, h2, a2 in np.ndindex(out.shape):
        k = (h1, a1, h2, a2) if halves else (h1 + h2, a1 + a2)
        if k not in memo:
            try:
                r = outcome_result(market, period, line, outcome, (h1 + h2, a1 + a2, h1, a1))
            except Exception:
                r = None
            memo[k] = np.nan if r is None else r
        out[h1, a1, h2, a2] = memo[k]
    return None if np.isnan(out).mean() > 0.1 else out


def _weights(mp=None) -> np.ndarray:
    """Chance de chaque score des deux mi-temps : celle du match, sinon un match type (1,5 but contre 1,2)."""
    if mp is not None and getattr(mp, "m1", None) is not None and getattr(mp, "m2", None) is not None:
        a, b = np.asarray(mp.m1)[:_N, :_N], np.asarray(mp.m2)[:_N, :_N]
        if a.shape == b.shape == (_N, _N):
            return np.einsum("ij,kl->ijkl", a, b)
    from .oddsmaker.model import half_matrix
    return np.einsum("ij,kl->ijkl", half_matrix(0.68, 0.54, -0.05)[:_N, :_N], half_matrix(0.84, 0.68, -0.05)[:_N, :_N])


def corr(a: dict, b: dict, mp=None) -> float | None:
    """Corrélation entre les résultats de deux paris d'un même match (1 : même pari, 0 : sans lien, négatif : opposés)."""
    va, vb = (_results(x["market"], x.get("period") or "FULL_TIME", x.get("line") or "", x.get("outcome") or "") for x in (a, b))
    if va is None or vb is None:
        return None
    w = _weights(mp)
    ok = ~np.isnan(va) & ~np.isnan(vb)
    va, vb, w = va[ok], vb[ok], w[ok] / w[ok].sum()
    da, db_ = va - (va * w).sum(), vb - (vb * w).sum()
    s = math.sqrt((da ** 2 * w).sum() * (db_ ** 2 * w).sum())
    return float((da * db_ * w).sum() / s) if s > 1e-12 else 1.0


def fits(c: dict, mine: list[dict], mp=None, per_match: int | None = None) -> bool:
    """Ce pari peut-il s'ajouter à ceux déjà retenus sur le même match ?"""
    if len(mine) >= (per_match or PER_MATCH):
        return False
    for x in mine:
        if "player" in (c.get("of"), x.get("of")):
            if c.get("of") == x.get("of"):
                return False                    # un seul pari joueur par match
            continue
        r = corr(c, x, mp)
        if r is None or not OPPOSITE <= r <= SAME:
            return False
    return True


def choose(cands: list[dict], taken: list[dict], mps: dict, limit: int, per_match: int | None = None) -> list[dict]:
    """Les meilleurs retours attendus d'abord, en respectant les paris déjà retenus (`taken`)."""
    per = defaultdict(list)
    for x in taken:
        per[x["event"]].append(x)
    out = []
    for c in sorted(cands, key=lambda c: -c["ret"]):
        if len(out) >= limit:
            break
        if fits(c, per[c["event"]], mps.get(c["event"]), per_match):
            per[c["event"]].append(c)
            out.append(c)
    return out


# ------------------------------------------------------------------ la liste du jour
def _local(d: datetime) -> datetime:
    return d.replace(tzinfo=timezone.utc).astimezone(PARIS)


def opening(day_start: datetime, first: datetime | None) -> datetime:
    """Heure de la liste (Paris) : 9 h, ou 2 h avant le premier match s'il est très tôt."""
    nine = day_start.replace(hour=OPEN_H, minute=0, second=0, microsecond=0)
    return min(nine, _local(first) - timedelta(hours=2)) if first else nine


def daily(con, events: dict, quotes: list, mps: dict, applier, imps: dict, players: list, now: datetime) -> tuple[list[dict], dict]:
    """Met à jour la liste figée du jour et la renvoie telle qu'affichée, avec ce qu'il faut pour l'expliquer."""
    stats_track.prepare(con)
    here = _local(now)
    day = here.date().isoformat()
    today = {k: e for k, e in events.items() if _local(e["start"]).date().isoformat() == day}
    seen = db.kv_get(con, "stats_vus") or {}
    if seen.get("day") != day:
        # jour de la mise en service : ce qui était déjà affiché est gardé tel quel, sans nouvelle liste
        old = stats_track.adopt(con, day)
        seen = {"day": day, "events": sorted(set(today) | old) if old else []}
    cands, info, at = [], {}, opening(here, min((e["start"] for e in today.values()), default=None))
    if today:
        cands, info = candidates(quotes, today, mps, applier, imps, now)
        for p in players:
            if p["event"] in today and stats_picks.player_ok(p):
                cands.append({**p, "of": "player", "ret": round(1 + p["value_low"], 4), "min_odds": round(1.02 / p["prob"], 2), "ref": "stats du joueur",
                              "type": "buteurs et passeurs", "label": p["label"], "fair_odds": p.get("fair")})
        if here >= at:
            vus, kept = set(seen["events"]), stats_track.frozen(con, day)
            n, plus = sum(x["added"] in ("liste", "avant") for x in kept), sum(x["added"] == "ajout" for x in kept)
            new = choose([c for c in cands if c["event"] not in vus], kept, mps, PER_DAY - n)
            late = choose([c for c in cands if c["event"] in vus and c["ret"] >= GREAT], kept + new, mps, EXTRA - plus)
            stats_track.freeze(con, day, new, "liste", now)
            stats_track.freeze(con, day, late, "ajout", now)
            judged = {k for k, v in info.items() if v["ref"]}
            seen["events"] = sorted(vus | judged)
            # sous le seuil : les bons prix de chaque match à sa première analyse, puis de quoi arriver à NEAR_MIN si possible
            old, taken, have = set(seen.get("interet", [])), kept + new + late, sum(x["added"] == "proche" for x in kept)
            pool = candidates(quotes, today, mps, applier, imps, now, floor=NEAR_LOW)[0]
            for c in pool:              # cote minimum : ne pas sortir de la tranche de prix où le pari a été choisi
                c["min_odds"] = math.ceil((NEAR_FLOOR if c["ret"] >= NEAR_FLOOR else NEAR_LOW) / c["prob_low"] * 100 - 1e-9) / 100
            near = choose([c for c in pool if c["event"] not in old and c["ret"] >= NEAR_FLOOR], taken, mps, NEAR_MAX - have, NEAR_PER_MATCH)
            near += choose(pool, taken + near, mps, NEAR_MIN - have - len(near), NEAR_PER_MATCH)
            stats_track.freeze(con, day, near, "proche", now)
            seen["interet"] = sorted(old | judged)
    db.kv_set(con, "stats_vus", seen)
    great = {(c["event"], c["label"], c["book"]): c["odds"] for c in cands if c["ret"] >= GREAT}
    live = {}
    for q in quotes:
        live[(q.event, q.market, q.period or "", q.line or "", q.outcome or "", q.book)] = q.odds
    out = []
    for x in stats_track.frozen(con, day):
        cur = live.get((x["event"], x["market"], x["period"] or "", x["line"] or "", x["outcome"] or "", x["book"]))
        x["low_now"] = cur if cur and x.get("min_odds") and cur < x["min_odds"] - 1e-9 else None      # cote tombée sous le minimum
        x["up_now"] = great.get((x["event"], x["label"], x["book"])) if x["added"] == "proche" else None      # paie maintenant plus que le juste prix
        x["started"] = x["start"] <= now.isoformat()
        out.append(x)
    for i, x in enumerate(out, 1):
        x["rank"] = i
    nxt = min((e["start"] for e in events.values() if _local(e["start"]).date().isoformat() > day), default=None)
    state = {"jour": day, "ouverte": here >= at, "heure": f"{at:%H:%M}", "matchs": len(today), "ajouts": sum(x["added"] == "ajout" for x in out),
             "suivant": _local(nxt).date().isoformat() if nxt else None, "info": info}
    return out, state


def bilan(con, added: tuple = ("liste", "ajout")) -> dict:
    """Résultat de la liste figée (ou des paris « proche ») depuis la mise en service, à mise égale (Stats et bilan de santé)."""
    stats_track.prepare(con)
    rows = [json.loads(json.dumps(r)) for r in db.rows(con, "SELECT t.odds, t.prob, s.result FROM c_top t JOIN c_statpicks s ON s.event=t.event AND s.label=t.label "
                                                            f"AND s.book=t.book WHERE t.added IN ({','.join('?' * len(added))}) AND t.of='team'", added)]
    done = [r for r in rows if r["result"] is not None]
    gain = sum((r["odds"] - 1) if r["result"] == 1 else -1 if r["result"] == 0 else 0 for r in done)
    return {"suivis": len(rows), "réglés": len(done), "gagnés": sum(r["result"] == 1 for r in done), "prévus": round(sum(r["prob"] for r in done), 1),
            "bénéfice_unités": round(gain, 2), "rendement": round(gain / len(done), 3) if done else None}
