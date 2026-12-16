"""Apprentissage continu : le modèle se juge sur ses propres pronostics et se corrige.

Chaque pronostic avec un avantage (pas seulement ceux notifiés) est suivi dans `c_track` :
  1. au coup d'envoi, on relève la cote de clôture et la probabilité « juste » de clôture (Pinnacle sans marge,
     sinon les autres bookmakers). La CLV (cote prise × probabilité de clôture − 1) dit si le pronostic battait
     vraiment le marché. C'est le meilleur juge à court terme : disponible pour tous les paris, même ceux qu'on
     ne sait pas régler, et bien moins soumis à la chance qu'un résultat ;
  2. après le match, le résultat réel (football-data.co.uk) : on compare la réussite réelle à la réussite prévue.

À chaque passage, l'apprentissage recalcule, par type de pari (source de la probabilité × famille de paris) :
  - une CORRECTION de probabilité (calibration) : si un type de pari gagne moins souvent que prévu, ses
    probabilités sont baissées d'autant, et inversement. Ajustement bayésien : avec peu de matchs vérifiés, la
    correction reste proche de zéro et grandit à mesure que les preuves s'accumulent ;
  - une CONFIANCE (multiplicateur de mise, de ×0,5 à ×1,5) tirée de la CLV moyenne, elle aussi rapprochée de
    zéro tant que l'échantillon est petit ;
  - la MISE DE CÔTÉ d'un type de pari qui perd nettement de la valeur sur un échantillon suffisant ;
  - à partir de 200 pronostics vérifiés, les POIDS du mélange Pinnacle / modèle / marché, choisis pour
    minimiser la log loss (on n'apprend jamais « gagné = bon, perdu = mauvais »).
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

from . import db
from .board_engine import ASSUMED_MARGIN, SHARP, TARGETS, _family, model_prob, no_vig
from .boards import PLAYER_MARKETS, Quote
from .config import CUPS

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_track (id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, label TEXT, book TEXT,
  league TEXT, start TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT, cat TEXT, boost INTEGER,
  picked INTEGER DEFAULT 0, first_at TEXT, odds REAL, prob REAL, prob_raw REAL, p_sharp REAL, p_model REAL,
  p_cons REAL, value REAL, close_odds REAL, close_prob REAL, clv REAL, closed_at TEXT, won REAL, settled_at TEXT,
  UNIQUE(event, label, book));
"""

PRIOR_GLOBAL = 0.20     # écart-type a priori de la correction globale (échelle logit)
PRIOR_CAT = 0.25        # écart-type a priori de la correction propre à un type de pari
CLV_SHRINK = 30         # nombre de pronostics « virtuels » à CLV nulle ajoutés à chaque type de pari
DEFAULT_W = {"w_sharp": 0.6, "w_model": 0.15, "w_cons": 0.25}
SOURCES = ("Pinnacle", "Pinnacle dérivé", "modèle", "marché", "boost")
HALF_LIFE_DAYS = 90     # un pronostic de 3 mois compte moitié moins qu'un pronostic récent


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def _logit(p: float) -> float:
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def group(market: str, outcome: str = "") -> str:
    if market in PLAYER_MARKETS:
        return "joueurs"
    if _family(market, outcome) == "score":
        return "scores & combinés"
    if market in ("MATCH_RESULT", "DOUBLE_CHANCE", "DRAW_NO_BET", "HALF_TIME_RESULT") or "HANDICAP" in market:
        return "résultat"
    if any(k in market for k in ("OVER_UNDER", "GOAL", "SCORE", "CLEAN_SHEET", "TO_NIL")):
        return "buts"
    return "autres"


def source(b) -> str:
    s = b.sources or {}
    if s.get("Pinnacle") is not None:
        return "Pinnacle"
    if s.get("Pinnacle dérivé") is not None:
        return "Pinnacle dérivé"
    if b.boost:
        return "boost"
    if s.get("modèle") is not None:
        return "modèle"
    return "marché"


def category(b) -> str:
    return f"{source(b)} · {group(b.market, b.outcome)}"


# ------------------------------------------------------------------ appliquer ce qui a été appris
class Learner:
    def __init__(self, state: dict | None = None):
        self.s = state or {}

    @property
    def weights(self) -> dict:
        return self.s.get("weights") or DEFAULT_W

    def league_factor(self, league: str) -> float:
        """Principe 8 par championnat : la valeur moyenne face aux cotes d'avant-match (CLV) dans ce championnat,
        rapprochée de zéro tant qu'il y a peu de pronostics clôturés, fait varier l'indice d'intérêt de ±20 %."""
        m = ((self.s.get("fiabilité") or {}).get("championnats") or {}).get(league) or {}
        n, clv = m.get("clôturés") or 0, m.get("clv")
        if not n or clv is None:
            return 1.0
        return max(0.8, min(1.2, math.exp(3 * clv * n / (n + CLV_SHRINK))))

    def adjust(self, b) -> None:
        """Corrige la probabilité, la fiabilité et la confiance d'un pari selon l'expérience passée."""
        cat = category(b)
        c = self.s.get("cats", {}).get(cat, {})
        b.cat, b.prob_raw = cat, b.prob
        d = self.s.get("global_delta", 0.0) + c.get("delta", 0.0)
        if abs(d) > 1e-4:
            sigma = (b.value - b.value_low) / b.odds
            p = _sig(_logit(b.prob) + d)
            b.prob, b.fair_odds = p, 1 / p
            b.value, b.value_low = p * b.odds - 1, (p - sigma) * b.odds - 1
            b.why.append(f"Correction apprise sur {c.get('n_res', 0)} pronostics vérifiés de ce type : "
                         f"chance {b.prob_raw:.1%} → {p:.1%}")
        b.trust = c.get("trust", 1.0)
        if c.get("disabled"):
            b.confidence = "faible"
            b.why.append("Type de pari mis de côté : ses pronostics passés n'ont pas battu le marché")
        elif b.trust >= 1.15 and c.get("n_clv", 0) >= 60 and b.confidence == "moyenne":
            b.confidence = "élevée"
            b.why.append(f"Fiabilité relevée : ce type de pari bat le marché ({c['clv']:+.1%} en moyenne sur {c['n_clv']})")
        elif b.trust <= 0.8 and b.confidence == "élevée":
            b.confidence = "moyenne"
        if abs(b.trust - 1) >= 0.05 and not c.get("disabled"):
            b.why.append(f"Mise ajustée ×{b.trust:.2f} selon les résultats passés de ce type de pari")


# ------------------------------------------------------------------ enregistrer, clôturer, régler
def record(con, bets: list, picked: list, now: datetime) -> int:
    """Suit tout pronostic avec un avantage (une seule ligne par pari et par bookmaker)."""
    n = 0
    for b in bets:
        if b.value <= 0 or b.odds > 30 or b.boost:      # les cotes boostées ne servent pas à l'apprentissage (14 décembre)
            continue
        s = b.sources or {}
        cur = con.execute(
            "INSERT OR IGNORE INTO c_track(event, label, book, league, start, market, period, line, outcome, cat, boost,"
            " first_at, odds, prob, prob_raw, p_sharp, p_model, p_cons, value) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (b.event, b.label, b.book, b.league, b.start, b.market, b.period, b.line, b.outcome,
             getattr(b, "cat", "") or category(b), int(b.boost), now.isoformat(), b.odds, b.prob,
             getattr(b, "prob_raw", 0) or b.prob, s.get("Pinnacle") if s.get("Pinnacle") is not None else s.get("Pinnacle dérivé"),
             s.get("modèle"), s.get("marché"), b.value))
        n += cur.rowcount
    for b in picked:
        con.execute("UPDATE c_track SET picked=1 WHERE event=? AND label=? AND book=?", (b.event, b.label, b.book))
    return n


def close(con, now: datetime) -> int:
    """Au coup d'envoi : cote et probabilité de clôture, CLV."""
    rows = db.rows(con, "SELECT * FROM c_track WHERE closed_at IS NULL AND start <= ?", (now.isoformat(),))
    by_ev = defaultdict(list)
    for r in rows:
        by_ev[r["event"]].append(r)
    n = 0
    for ev, rs in by_ev.items():
        start = rs[0]["start"]
        qs = [Quote(q["event"], q["book"], q["market"], q["period"], q["line"], q["outcome"], q["label"], q["odds"],
                    q["fetched_at"]) for q in db.rows(con, "SELECT * FROM c_quotes WHERE event=?", (ev,))
              if q["fetched_at"] <= start]
        nv = no_vig(qs)
        by_sel = defaultdict(dict)
        for q in qs:
            by_sel[q.sel][q.book] = q
        # Pinnacle reconstitué à la clôture, pour les paris qu'il ne cote pas directement
        from . import implied
        ps_q = [q for q in qs if q.book == SHARP]
        sharp = {sel[1:]: v[SHARP] for sel, v in nv.items() if SHARP in v}
        ps_stamp = max((q.fetched_at for q in ps_q), default="")
        imp = implied.fit(sharp) if ps_q else None
        for r in rs:
            sel = (r["event"], r["market"], r["period"], r["line"], r["outcome"])
            # seules comptent les cotes relevées APRÈS le pronostic : sinon on comparerait le pronostic à lui-même
            after = (datetime.fromisoformat(r["first_at"]) + timedelta(minutes=20)).isoformat() if r["first_at"] else ""
            books = {b: q for b, q in by_sel.get(sel, {}).items() if q.fetched_at > after}
            pnv = {b: p for b, p in nv.get(sel, {}).items() if b in books}
            ref = pnv.get(SHARP)
            if ref is None and ps_q and ps_stamp > after:
                ref = implied.derived(imp, sharp, r["market"], r["period"], r["line"] or "", r["outcome"] or "")
            if ref is None:
                oth = [p for b, p in pnv.items() if b != r["book"]]
                ref = sum(oth) / len(oth) if oth else None
            if ref is None:
                oth = sorted(1 / q.odds for b, q in books.items() if b != r["book"])
                if len(oth) >= 2:
                    ref = oth[len(oth) // 2] * (1 - ASSUMED_MARGIN[_family(r["market"], r["outcome"])])
            close_odds = books[r["book"]].odds if r["book"] in books else None
            clv = r["odds"] * ref - 1 if ref else None
            if ref is None and not books and datetime.fromisoformat(start) > now - timedelta(minutes=45):
                continue        # le dernier relevé d'avant-match peut encore arriver : on réessaiera
            con.execute("UPDATE c_track SET close_odds=?, close_prob=?, clv=?, closed_at=? WHERE id=?",
                        (close_odds, ref, clv, now.isoformat(), r["id"]))
            n += 1
    return n


# Ordre des buts inconnu (seuls les scores sont publiés) : souvent impossible à régler, donc jamais proposé.
UNSETTLEABLE = ("FIRST_TEAM_TO_SCORE", "LAST_TEAM_TO_SCORE")
# Sans aucun résultat 3 jours après le match (ESPN, football-data.org, football-data.co.uk et The Odds API muets), un pari
# proposé est classé non vérifiable au lieu de rester « en attente » (demande de l'utilisateur, 16 décembre 2026 : plus
# de paris en attente dans Progrès). Avant : 10 jours, le temps qu'arrive la mi-temps de football-data.co.uk.
GIVE_UP_DAYS = 3


# Avant le 16 décembre 2026, les paris de mi-temps des coupes et des coupes d'Europe n'étaient pas proposés (aucune source
# du score à la pause). ESPN le donne : plus aucune compétition n'est écartée à cause de ses résultats (demande de
# l'utilisateur, 16 décembre : proposer le pari, et trouver le résultat ensuite).
NO_HALVES_LEAGUES: set = set()


def has_results(league: str) -> bool:
    """Compétition dont un score arrivera après le match (ESPN, ou fichier football-data.co.uk). Sert seulement au bilan de
    santé : une compétition sans source est quand même proposée (demande de l'utilisateur, 16 décembre 2026), il faut
    alors lui en trouver une."""
    from .config import FD_EXTRA, LEAGUES
    from .sources.espn import SLUGS
    return league in SLUGS or bool((LEAGUES.get(league) or {}).get("fd")) or league in FD_EXTRA


def verifiable(market: str, period: str, league: str) -> bool:
    """Pari dont le résultat pourra être vérifié automatiquement."""
    return market not in UNSETTLEABLE and not (league in NO_HALVES_LEAGUES and needs_halves(market, period))


def needs_halves(market: str, period: str) -> bool:
    """Pari qui se règle avec le score de chaque mi-temps (et pas seulement le score final)."""
    return (period or "FULL_TIME") != "FULL_TIME" or any(k in (market or "") for k in ("HALF", "HALVES", "FIRST_TEAM", "LAST_TEAM"))


def outcome_result(market: str, period: str, line: str, outcome: str, sc: tuple) -> float | None:
    """1 gagné, 0 perdu, 0,5 remboursé, None si le pari ne se déduit pas du score."""
    r = _outcome_basic(market, period, line, outcome, sc)
    if r is None and len(sc) >= 4 and sc[2] is not None:
        # paris de déroulé (mi-temps/fin de match, 1re équipe à marquer, handicaps…) : règlement d'OddsMaker
        from .oddsmaker.tracker import result
        r = result(market, period, line, outcome, {"fh": sc[0], "fa": sc[1], "hh": sc[2], "ha": sc[3]})
    elif r is None and sc and sc[0] is not None and not needs_halves(market, period):
        # score final seul (The Odds API, football-data.org) : handicaps, écart de buts… se règlent sans la mi-temps
        from .oddsmaker.tracker import result
        r = result(market, "FULL_TIME", line, outcome, {"fh": sc[0], "fa": sc[1], "hh": sc[0], "ha": sc[1]})
    return r


def _outcome_basic(market: str, period: str, line: str, outcome: str, sc: tuple) -> float | None:
    fh, fa, hh, ha = sc
    if market in ("HALF_TIME_RESULT", "HALF_TIME_OVER_UNDER"):
        market, period = {"HALF_TIME_RESULT": "MATCH_RESULT", "HALF_TIME_OVER_UNDER": "OVER_UNDER"}[market], "FIRST_HALF"
    if period == "FULL_TIME" or not period:
        h, a = fh, fa
    elif period == "FIRST_HALF":
        h, a = hh, ha
    elif period == "SECOND_HALF" and hh is not None:
        h, a = fh - hh, fa - ha
    else:
        return None
    if h is None or a is None:
        return None
    if market == "DRAW_NO_BET" and h == a:
        return 0.5
    m = np.zeros((11, 11))
    m[min(h, 10), min(a, 10)] = 1.0
    pr = model_prob(market, "FULL_TIME", line or "", outcome or "", m)
    if pr is None:
        return None
    return 1.0 if pr >= 0.999 else 0.0 if pr <= 0.001 else 0.5


def settle(con, scores: dict, now: datetime) -> int:
    n = 0
    for r in db.rows(con, "SELECT * FROM c_track WHERE settled_at IS NULL AND start < ?",
                     ((now - timedelta(hours=3)).isoformat(),)):
        sc = scores.get(r["event"])
        if sc is None:
            if datetime.fromisoformat(r["start"]) < now - timedelta(days=10):
                con.execute("UPDATE c_track SET settled_at=? WHERE id=?", (now.isoformat(), r["id"]))
            continue
        res = outcome_result(r["market"], r["period"], r["line"], r["outcome"], sc)
        con.execute("UPDATE c_track SET won=?, settled_at=? WHERE id=?",
                    (res if res in (0.0, 1.0) else None, now.isoformat(), r["id"]))
        n += 1
    return n


# ------------------------------------------------------------------ apprendre
def _fit_delta(zs: list, ys: list, prior_sd: float, offset: float = 0.0, ws: list | None = None) -> float:
    """Correction logit maximisant la vraisemblance (pondérée par l'ancienneté) avec un a priori centré sur 0."""
    d = 0.0
    ws = ws or [1.0] * len(zs)
    for _ in range(25):
        g, h = d / prior_sd ** 2, 1 / prior_sd ** 2
        for z, y, w in zip(zs, ys, ws):
            p = _sig(z + offset + d)
            g += w * (p - y)
            h += w * p * (1 - p)
        step = g / h
        d -= step
        if abs(step) < 1e-7:
            break
    return max(-0.6, min(0.6, d))


def _logloss(ps, ys) -> float:
    return -sum(y * math.log(min(max(p, 1e-6), 1 - 1e-6)) + (1 - y) * math.log(1 - min(max(p, 1e-6), 1 - 1e-6))
                for p, y in zip(ps, ys)) / max(1, len(ys))


def _fit_weights(rows: list) -> dict | None:
    rows = [r for r in rows if sum(r[k] is not None for k in ("p_sharp", "p_model", "p_cons")) >= 2]
    if len(rows) < 200:
        return None
    ys = [r["won"] for r in rows]

    def blend(w):
        out = []
        for r in rows:
            parts = [(r["p_sharp"], w[0]), (r["p_model"], w[1]), (r["p_cons"], w[2])]
            parts = [(p, x) for p, x in parts if p is not None and x > 0]
            s = sum(x for _, x in parts)
            out.append(sum(p * x for p, x in parts) / s if s else 0.5)
        return out

    base = _logloss(blend((0.6, 0.15, 0.25)), ys)
    best, best_ll = None, base
    for ws in (0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        for wm in (0.0, 0.05, 0.1, 0.15, 0.2, 0.3):
            wc = round(1 - ws - wm, 2)
            if wc < 0:
                continue
            ll = _logloss(blend((ws, wm, wc)), ys)
            if ll < best_ll - 0.002 * base:        # amélioration d'au moins 0,2 % : sinon on garde les poids par défaut
                best, best_ll = (ws, wm, wc), ll
    return {"w_sharp": best[0], "w_model": best[1], "w_cons": best[2], "logloss": round(best_ll, 4),
            "logloss_défaut": round(base, 4), "n": len(rows)} if best else None


def _age_w(r, now: datetime) -> float:
    try:
        days = (now - datetime.fromisoformat(r["start"])).total_seconds() / 86400
    except (TypeError, ValueError):
        return 1.0
    return 0.5 ** (max(0.0, days) / HALF_LIFE_DAYS)


def fit(con) -> dict:
    rows = db.rows(con, "SELECT * FROM c_track WHERE COALESCE(boost, 0) = 0")     # sans les cotes boostées
    now = datetime.utcnow()
    res = [r for r in rows if r["won"] is not None and r["prob_raw"]]
    clvs = [r for r in rows if r["clv"] is not None]
    gd = _fit_delta([_logit(r["prob_raw"]) for r in res], [r["won"] for r in res], PRIOR_GLOBAL,
                    ws=[_age_w(r, now) for r in res]) if res else 0.0

    cats = {}
    names = sorted({r["cat"] for r in rows if r["cat"]})
    for cat in names:
        rr = [r for r in res if r["cat"] == cat]
        crows = [r for r in clvs if r["cat"] == cat]
        cc = [max(-0.5, min(1.0, r["clv"])) for r in crows]
        cw = [_age_w(r, now) for r in crows]
        delta = _fit_delta([_logit(r["prob_raw"]) for r in rr], [r["won"] for r in rr], PRIOR_CAT, gd,
                           ws=[_age_w(r, now) for r in rr]) if rr else 0.0
        clv_mean = sum(cc) / len(cc) if cc else None
        shrunk = sum(c * w for c, w in zip(cc, cw)) / (sum(cw) + CLV_SHRINK) if cc else 0.0
        trust = max(0.5, min(1.5, math.exp(3 * shrunk)))
        if not cat.startswith("Pinnacle") and len(rr) < 50:
            # sans Pinnacle, la clôture est jugée avec les mêmes bookmakers que le pronostic : elle peut faire
            # baisser la confiance, mais seuls de vrais résultats peuvent l'augmenter
            trust = min(trust, 1.0)
        disabled = (len(cc) >= 40 and clv_mean < -0.04 and shrunk < -0.025) or (len(rr) >= 60 and gd + delta < -0.35)
        cats[cat] = {"n": sum(r["cat"] == cat for r in rows), "n_clv": len(cc), "clv": round(clv_mean, 4) if cc else None,
                     "n_res": len(rr), "réussite": round(sum(r["won"] for r in rr) / len(rr), 3) if rr else None,
                     "prévue": round(sum(r["prob_raw"] for r in rr) / len(rr), 3) if rr else None,
                     "delta": round(delta, 4), "trust": round(trust, 3), "disabled": bool(disabled)}

    n_res, n_clv = len(res), len(clvs)
    clv_all = sum(max(-0.5, min(1.0, r["clv"])) for r in clvs) / n_clv if n_clv else None
    picks_res = [r for r in res if r["picked"]]
    if n_res + n_clv < 50:
        level = "débutant"
    elif clv_all is not None and clv_all < 0:
        level = "à surveiller"
    elif n_res >= 300 and (clv_all or 0) > 0:
        level = "fiable"
    else:
        level = "en apprentissage"
    return {
        "fiabilité": reliability(rows),
        "level": level, "progress": round(min(1.0, n_res / 300), 3), "global_delta": round(gd, 4),
        "n_suivis": len(rows), "n_vérifiés": n_res, "n_clôturés": n_clv,
        "réussite": round(sum(r["won"] for r in res) / n_res, 3) if n_res else None,
        "prévue": round(sum(r["prob_raw"] for r in res) / n_res, 3) if n_res else None,
        "clv": round(clv_all, 4) if clv_all is not None else None,
        "conseillés_vérifiés": len(picks_res),
        "conseillés_réussite": round(sum(r["won"] for r in picks_res) / len(picks_res), 3) if picks_res else None,
        "logloss": round(_logloss([r["prob_raw"] for r in res], [r["won"] for r in res]), 4) if res else None,
        "weights": _fit_weights(res), "cats": cats,
    }


def _metrics(rows: list) -> dict:
    """Qualité d'un ensemble de pronostics suivis : nombre, Brier, log loss, réussite réelle / prévue, rendement à
    mise égale (1 unité par pari), valeur face à la cote d'avant-match (CLV)."""
    res = [r for r in rows if r["won"] is not None and r["prob"]]
    clv = [max(-0.5, min(1.0, r["clv"])) for r in rows if r["clv"] is not None]
    out = {"suivis": len(rows), "vérifiés": len(res), "clôturés": len(clv),
           "clv": round(sum(clv) / len(clv), 4) if clv else None}
    if res:
        ps, ys = [min(max(r["prob"], 1e-4), 1 - 1e-4) for r in res], [r["won"] for r in res]
        out.update({
            "brier": round(sum((p - y) ** 2 for p, y in zip(ps, ys)) / len(ps), 4),
            "brier_marché": round(sum((1 / r["odds"] - y) ** 2 for r, y in zip(res, ys)) / len(ys), 4),
            "log_loss": round(_logloss(ps, ys), 4),
            "réussite": round(sum(ys) / len(ys), 3), "prévue": round(sum(ps) / len(ps), 3),
            "roi": round(sum((r["odds"] - 1) if r["won"] else -1 for r in res) / len(res), 4)})
    return out


def reliability(rows: list) -> dict:
    """Principe 8 : fiabilité globale, par championnat, par type de pari, et calibration (prévu / observé par
    tranche de probabilité)."""
    by_lg, by_cat = defaultdict(list), defaultdict(list)
    for r in rows:
        by_lg[r["league"] or "?"].append(r)
        by_cat[r["cat"] or "?"].append(r)
    calib = []
    res = [r for r in rows if r["won"] is not None and r["prob"]]
    for lo in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        b = [r for r in res if lo <= r["prob"] < lo + 0.1]
        if len(b) >= 5:
            calib.append({"tranche": f"{int(lo * 100)}-{int(lo * 100) + 10} %", "n": len(b),
                          "prévu": round(sum(r["prob"] for r in b) / len(b), 3),
                          "observé": round(sum(r["won"] for r in b) / len(b), 3)})
    return {"global": _metrics(rows), "championnats": {k: _metrics(v) for k, v in by_lg.items()},
            "types": {k: _metrics(v) for k, v in by_cat.items()}, "calibration": calib}


def prune(con, now: datetime) -> None:
    con.execute("DELETE FROM c_track WHERE start < ?", ((now - timedelta(days=180)).isoformat(),))
