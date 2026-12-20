"""Auto-contrôle d'OddsMaker : chaque cote produite est figée avant le match, puis jugée.

1. `freeze` : à chaque passage, pour chaque pari coté par les bookmakers sur un match à venir, on enregistre la
   probabilité d'OddsMaker et celle du marché au même moment (Pinnacle sans marge, sinon les autres bookmakers
   sans marge). La dernière valeur avant le coup d'envoi est conservée : c'est la cote « de clôture » de chacun.
   Tous les paris sont suivis, pas seulement ceux où le modèle voit un avantage : sinon le bilan serait biaisé.
2. `settle` : après le match, le résultat (score final, mi-temps, tirs) donne gagné / perdu.
3. `fit` : par type de pari, on mesure
     - la log loss du modèle, du marché, et du mélange marché + modèle : le POIDS du modèle est celui qui
       minimise la log loss du mélange, rapproché de l'a priori tant que l'échantillon est petit ;
     - une CORRECTION de calibration (décalage logit) : si le modèle surestime un type de pari, il est baissé ;
     - une COUPURE : un type de pari où le modèle fait nettement moins bien que le marché, sur assez de matchs,
       n'est plus utilisé dans ValueBet (il reste suivi : il peut revenir s'il s'améliore).
   ValueBet utilise ces poids, corrections et coupures à chaque passage (board_engine.evaluate).
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

from .. import db
from statistics import median

from ..board_engine import ASSUMED_MARGIN, SHARP, TARGETS, _family, no_vig
from ..boards import PLAYER_MARKETS

SCHEMA = """
CREATE TABLE IF NOT EXISTS om_pred (event TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT, league TEXT,
  start TEXT, version TEXT, p_model REAL, p_market REAL, sharp INTEGER, updated_at TEXT, won REAL, settled_at TEXT,
  PRIMARY KEY (event, market, period, line, outcome));
CREATE INDEX IF NOT EXISTS om_pred_start ON om_pred(start);
"""
PRIOR_W = 0.05          # poids a priori du modèle dans le mélange, pour les types de paris sans réglage propre
# Le poids appris se compte en MATCHS, pas en paris : sur un match, des dizaines de paris suivis gagnent ou perdent ensemble.
# Compté en paris (150 « fictifs »), il était monté à 0,5 après 83 matchs, alors que le test sur 12 442 matchs (20 décembre 2026)
# donne un poids proche de zéro. 1 500 matchs « fictifs » au poids a priori : il faut une vraie saison pour s'en éloigner.
SHRINK_MATCHES = 1500
MIN_N_CUT = 150         # paris vérifiés avant de pouvoir couper un type de pari
CUT_GAP = 0.015         # coupure si la log loss du modèle dépasse celle du marché d'au moins 0,015…
CAL_PRIOR_SD = 0.15     # écart-type a priori de la correction de calibration (logit)
KEEP_DAYS = 45
MAX_SEL_PER_MARKET = 6     # issues suivies par pari (les plus probables) : la base reste légère


def group(market: str, period: str) -> str:
    """Type de pari pour l'apprentissage : famille × période."""
    if market in ("MATCH_RESULT", "DOUBLE_CHANCE", "DRAW_NO_BET", "HALF_TIME_RESULT"):
        fam = "résultat"
    elif market in ("ASIAN_HANDICAP", "EUROPEAN_HANDICAP", "WINNING_MARGIN"):
        fam = "handicaps et écarts"
    elif market in ("CORRECT_SCORE", "HALF_TIME_FULL_TIME", "RESULT_OVER_UNDER", "RESULT_BOTH_TEAMS_TO_SCORE",
                    "EXACT_TOTAL_GOALS", "HOME_EXACT_GOALS", "AWAY_EXACT_GOALS"):
        fam = "scores et combinés"
    elif market in ("FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE", "HALF_WITH_MOST_GOALS", "HOME_WIN_BOTH_HALVES",
                    "AWAY_WIN_BOTH_HALVES", "HOME_WIN_EITHER_HALF", "AWAY_WIN_EITHER_HALF", "HOME_SCORE_BOTH_HALVES",
                    "AWAY_SCORE_BOTH_HALVES", "GOAL_IN_BOTH_HALVES"):
        fam = "déroulé du match"
    elif "SHOTS" in market:
        fam = "tirs"
    else:
        fam = "buts"
    per = {"FIRST_HALF": "1re mi-temps", "SECOND_HALF": "2e mi-temps"}.get(period or "FULL_TIME", "match")
    if market in ("HALF_TIME_RESULT", "HALF_TIME_OVER_UNDER"):
        per = "1re mi-temps"
    return f"{fam} · {per}"


def _sig(z):
    return 1 / (1 + math.exp(-z))


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _ll(ps, ys) -> float:
    return -sum(math.log(min(max(p if y else 1 - p, 1e-6), 1)) for p, y in zip(ps, ys)) / max(1, len(ys))


# ------------------------------------------------------------------ 1. figer
def freeze(con, events: dict, mps: dict, quotes: list, now: datetime, version: str, imps: dict | None = None) -> int:
    """Enregistre (ou met à jour avant le coup d'envoi) la probabilité du modèle et celle du marché. Référence du
    marché : Pinnacle sans marge, sinon son prix reconstitué (implied.py, sharp = 2), sinon les autres bookmakers."""
    nv = no_vig(quotes)
    sharp_ev = defaultdict(dict)
    for s_, b_ in nv.items():
        if SHARP in b_:
            sharp_ev[s_[0]][s_[1:]] = b_[SHARP]
    by_sel = defaultdict(dict)
    for q in quotes:
        by_sel[q.sel][q.book] = q
    cand = defaultdict(list)            # (match, pari, période) → [(ligne, issue, p_modèle, p_marché, sharp)]
    for sel, books in by_sel.items():
        eid, market, period, line, outcome = sel
        ev, mp = events.get(eid), mps.get(eid)
        if ev is None or mp is None or not hasattr(mp, "prob") or ev["start"] <= now or market in PLAYER_MARKETS:
            continue
        if sum(1 for b in books if b in TARGETS or b == SHARP) < 2:
            continue
        p_model = mp.prob(market, period, line, outcome, ev["home"], ev["away"])
        if p_model is None:
            continue
        pn = nv.get(sel, {})
        p_der = None
        if SHARP not in pn and sharp_ev.get(eid) and imps:
            from ..implied import derived
            p_der = derived(imps.get(eid), sharp_ev[eid], market, period, line, outcome)
        if SHARP in pn:
            p_mkt, sharp = pn[SHARP], 1
        elif p_der is not None:
            p_mkt, sharp = p_der, 2
        else:
            vals = [pn[b] for b in books if b in TARGETS and b in pn]
            p_mkt, sharp = (sum(vals) / len(vals), 0) if vals else (None, 0)
            raw = [1 / q.odds for b, q in books.items() if b in TARGETS]
            if p_mkt is None and len(raw) >= 2:
                # pari sans marché complet (score exact, combinés…) : marge habituelle retirée, comme ValueBet
                p_mkt = median(raw) * (1 - ASSUMED_MARGIN[_family(market, outcome)])
        cand[(eid, market, period)].append((line, outcome, p_model, p_mkt, sharp))
    rows = []
    for (eid, market, period), lst in cand.items():
        # une seule ligne par pari : la plus équilibrée (la ligne principale des bookmakers), puis les issues les
        # plus probables. Assez pour juger le modèle, sans faire grossir la base publiée toutes les 15 min.
        lines = defaultdict(list)
        for x in lst:
            lines[x[0]].append(x)
        main = min(lines.values(), key=lambda xs: max(x[2] for x in xs) + (0 if len(xs) > 1 else 0.5))
        ev = events[eid]
        for line, outcome, p_model, p_mkt, sharp in sorted(main, key=lambda x: -x[2])[:MAX_SEL_PER_MARKET]:
            rows.append((eid, market, period, line, outcome, ev["league"], ev["start"].isoformat(), version, p_model,
                         p_mkt, sharp, now.isoformat()))
    con.executemany(
        "INSERT INTO om_pred(event, market, period, line, outcome, league, start, version, p_model, p_market, sharp,"
        " updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event, market, period, line, outcome) DO UPDATE SET"
        " version=excluded.version, p_model=excluded.p_model,"
        " p_market=COALESCE(excluded.p_market, om_pred.p_market), sharp=MAX(excluded.sharp, om_pred.sharp),"
        " updated_at=excluded.updated_at WHERE om_pred.settled_at IS NULL", rows)
    con.commit()
    return len(rows)


# ------------------------------------------------------------------ 2. régler
def result(market: str, period: str, line: str, outcome: str, res: dict, home: str = "", away: str = "") -> float | None:
    """1 gagné, 0 perdu, None si non déductible (remboursé, données manquantes). `res` : fh, fa, hh, ha, hs…"""
    if "SHOTS" in market:
        key = ("HST", "AST") if "ON_TARGET" in market else ("HS", "AS")
        h, a = res.get(key[0]), res.get(key[1])
        if h is None or a is None or not line:
            return None
        v = h if market.startswith("HOME") else a if market.startswith("AWAY") else h + a
        return float((v > float(line)) == (outcome == "OVER"))
    fh, fa, hh, ha = res.get("fh"), res.get("fa"), res.get("hh"), res.get("ha")
    if fh is None or hh is None:
        return None
    from .markets import MatchProbs
    m1, m2 = np.zeros((11, 11)), np.zeros((11, 11))
    if max(hh, ha, fh - hh, fa - ha) > 10:
        return None
    m1[hh, ha], m2[fh - hh, fa - ha] = 1.0, 1.0
    # pour « 1re / dernière équipe à marquer » : décidable seulement si une seule équipe a marqué dans la mi-temps concernée
    r1 = (hh + 1e-9, ha + 1e-9)
    r2 = (fh - hh + 1e-9, fa - ha + 1e-9)
    mp = MatchProbs(m1, m2, r1, r2)
    mp._cache.clear()
    try:
        p = mp._prob(market, period or "FULL_TIME", line or "", outcome or "", home, away)
    except (ValueError, IndexError, KeyError, ZeroDivisionError):
        return None
    if p is None:
        return None
    return 1.0 if p >= 0.999 else 0.0 if p <= 0.001 else None


def scores(con, events: set[str]) -> dict:
    """Résultats complets (score, mi-temps, tirs) des matchs terminés, depuis football-data.co.uk."""
    from datetime import datetime as _dt
    from ..config import LEAGUES
    from ..sources import football_data
    from ..teams import same_team
    out, frames = {}, {}
    for eid in events:
        e = db.rows(con, "SELECT * FROM c_events WHERE id=?", (eid,))
        if not e:
            continue
        e = e[0]
        code = LEAGUES.get(e["league"], {}).get("fd")
        if not code:
            continue
        if code not in frames:
            try:
                df = football_data.load(code)
                frames[code] = df[df["date"] >= _dt.now() - timedelta(days=60)] if not df.empty else None
            except Exception:
                frames[code] = None
        df = frames[code]
        if df is None or df.empty:
            continue
        day = _dt.fromisoformat(e["start"]).date()
        for _, r in df.iterrows():
            if abs((r["date"].date() - day).days) <= 1 and same_team(str(r["home"]), e["home"]) \
                    and same_team(str(r["away"]), e["away"]):
                def num(k):
                    v = r.get(k)
                    try:
                        return int(v) if v == v and v is not None else None
                    except (TypeError, ValueError):
                        return None
                out[eid] = {"fh": num("hg"), "fa": num("ag"), "hh": num("HTHG"), "ha": num("HTAG"),
                            "HS": num("HS"), "AS": num("AS"), "HST": num("HST"), "AST": num("AST"),
                            "home": e["home"], "away": e["away"]}
                break
    return out


def settle(con, now: datetime) -> int:
    pending = {r["event"] for r in db.rows(con, "SELECT DISTINCT event FROM om_pred WHERE settled_at IS NULL AND start < ?",
                                            ((now - timedelta(hours=3)).isoformat(),))}
    if not pending:
        return 0
    res = scores(con, pending)
    n = 0
    for r in db.rows(con, "SELECT rowid, * FROM om_pred WHERE settled_at IS NULL AND start < ?",
                     ((now - timedelta(hours=3)).isoformat(),)):
        sc = res.get(r["event"])
        if sc is None:
            if datetime.fromisoformat(r["start"]) < now - timedelta(days=10):
                con.execute("UPDATE om_pred SET settled_at=? WHERE rowid=?", (now.isoformat(), r["rowid"]))
            continue
        won = result(r["market"], r["period"], r["line"], r["outcome"], sc, sc["home"], sc["away"])
        con.execute("UPDATE om_pred SET won=?, settled_at=? WHERE rowid=?", (won, now.isoformat(), r["rowid"]))
        n += 1
    con.execute("DELETE FROM om_pred WHERE start < ?", ((now - timedelta(days=KEEP_DAYS)).isoformat(),))
    con.commit()
    return n


# ------------------------------------------------------------------ 3. apprendre
def _fit_delta(zs, ys) -> float:
    d = 0.0
    for _ in range(30):
        g, h = d / CAL_PRIOR_SD ** 2, 1 / CAL_PRIOR_SD ** 2
        for z, y in zip(zs, ys):
            p = _sig(z + d)
            g += p - y
            h += p * (1 - p)
        step = g / h
        d -= step
        if abs(step) < 1e-7:
            break
    return max(-0.5, min(0.5, d))


def fit(con, prior: dict | None = None) -> dict:
    """Bilan par type de pari et réglages appliqués par ValueBet. `prior` : poids a priori par type (test sur le passé)."""
    prior = prior or {}
    rows = db.rows(con, "SELECT * FROM om_pred WHERE won IS NOT NULL")
    by = defaultdict(list)
    for r in rows:
        by[group(r["market"], r["period"])].append(r)
    out = {}
    for g, rr in sorted(by.items()):
        ys = [r["won"] for r in rr]
        pm = [r["p_model"] for r in rr]
        delta = _fit_delta([_logit(p) for p in pm], ys)
        both = [r for r in rr if r["p_market"] is not None]
        ll_m = _ll([r["p_model"] for r in both], [r["won"] for r in both]) if both else None
        ll_k = _ll([r["p_market"] for r in both], [r["won"] for r in both]) if both else None
        w_star = None
        if len(both) >= 30:
            yb = [r["won"] for r in both]
            w_star = min((w for w in np.arange(0, 0.61, 0.05)),
                         key=lambda w: _ll([_sig((1 - w) * _logit(r["p_market"]) + w * (_logit(r["p_model"]) + delta))
                                            for r in both], yb))   # mélange en log-cotes, comme ValueBet
        w0 = prior.get(g, PRIOR_W)
        n = len(both)
        m = len({r["event"] for r in both})
        weight = (m * (w_star if w_star is not None else w0) + SHRINK_MATCHES * w0) / (m + SHRINK_MATCHES)
        cut = n >= MIN_N_CUT and w_star is not None and w_star <= 0.0 and ll_m is not None and ll_m - ll_k > CUT_GAP
        out[g] = {"n": len(rr), "n_marché": n, "n_matchs": m, "réussite": round(sum(ys) / len(ys), 3), "prévue": round(sum(pm) / len(pm), 3),
                  "ll_modèle": round(ll_m, 4) if ll_m is not None else None,
                  "ll_marché": round(ll_k, 4) if ll_k is not None else None,
                  "poids_optimal": round(float(w_star), 2) if w_star is not None else None,
                  "poids": round(float(weight), 3), "correction": round(delta, 4), "coupé": bool(cut)}
    total = len(rows)
    return {"types": out, "n_vérifiés": total,
            "n_suivis": db.rows(con, "SELECT COUNT(*) n FROM om_pred")[0]["n"]}


class Applier:
    """Ce que ValueBet applique à la probabilité du modèle, par type de pari."""

    def __init__(self, learned: dict | None, prior: dict | None = None):
        self.t = (learned or {}).get("types", {})
        self.prior = prior or {}

    def adjust(self, market: str, period: str, p: float | None) -> tuple[float | None, float | None]:
        """Renvoie (probabilité corrigée ou None si le type est coupé, poids du modèle dans le mélange)."""
        if p is None:
            return None, None
        g = group(market, period)
        c = self.t.get(g)
        if c is None:
            return p, self.prior.get(g)
        if c.get("coupé"):
            return None, 0.0
        d = c.get("correction", 0.0)
        return (_sig(_logit(p) + d) if abs(d) > 1e-4 else p), c.get("poids")
