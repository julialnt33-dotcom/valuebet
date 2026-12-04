"""Cycles automatiques : préparation, cotation, sélection, après-match, apprentissage."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from . import db
from .config import FD_EXTRA, LEAGUES, PREFERRED_EXTENDED, settings
from .engine import Candidate, evaluate_event
from .markets import SelKey, complement_group, settlement_grid
from .metrics import clv as clv_fn
from .models.dixon_coles import DixonColes
from .models.margin import fair_probs
from .ranking import build_selections, top_errors, top_value
from .sources import football_data
from .teams import match_team

log = logging.getLogger("valuebet")
_MODELS: dict[str, DixonColes] = {}

DEMO_LEAGUE = "demo_ligue_fictive"
LEAGUES.setdefault(DEMO_LEAGUE, {"name": "Ligue fictive (DÉMO)", "fd": "DEMO", "tier": 1})


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None).replace(microsecond=0)


def register_extra_leagues(con) -> dict:
    """Recharge les petites compétitions découvertes automatiquement (nom, code d'historique)."""
    extra = db.kv_get(con, "extra_leagues", {})
    for key, info in extra.items():
        LEAGUES.setdefault(key, info)
    return extra


def model_leagues(con) -> list[str]:
    """Compétitions pour lesquelles un modèle peut être entraîné : principales + explorées avec historique."""
    leagues = list(settings.active_leagues())
    leagues += [k for k in register_extra_leagues(con) if k not in leagues and LEAGUES.get(k, {}).get("fd")]
    return leagues


# =============================================================== modèles
def get_model(con, league: str) -> DixonColes | None:
    if league in _MODELS:
        return _MODELS[league]
    row = con.execute("SELECT params FROM models WHERE league=? AND active=1 ORDER BY created_at DESC LIMIT 1",
                      (league,)).fetchone()
    if row:
        _MODELS[league] = DixonColes.from_dict(json.loads(row["params"]))
        return _MODELS[league]
    return None


def cycle_prepare(con, download: bool = True) -> dict:
    """Télécharge l'historique, ajuste un modèle par compétition, mesure la qualité des données."""
    report = {}
    leagues = model_leagues(con) + ([DEMO_LEAGUE] if settings.demo else [])
    for league in leagues:
        code = LEAGUES.get(league, {}).get("fd")
        if not code:
            report[league] = "pas d'historique gratuit : estimation par le marché seul"
            continue
        if download and code != "DEMO":
            football_data.download(code)
        df = football_data.load(code)
        quality = football_data.data_quality(df)
        db.kv_set(con, f"quality:{league}", quality)
        if len(df) < 150:
            report[league] = f"historique insuffisant ({len(df)} matchs) : modèle non entraîné"
            continue
        prev = get_model(con, league)
        model = DixonColes(half_life_days=settings.dc_half_life_days).fit(df, ref_date=utcnow(), warm_start=prev)
        _MODELS[league] = model
        con.execute("UPDATE models SET active=0 WHERE league=?", (league,))
        con.execute("INSERT INTO models(league, version, created_at, params, metrics, active) VALUES(?,?,?,?,?,1)",
                    (league, settings.model_version, db.now_iso(), json.dumps(model.to_dict()),
                     json.dumps({"train_size": model.train_size, **quality})))
        report[league] = f"modèle entraîné sur {model.train_size} matchs"
    _log_run(con, "prepare", notes=json.dumps(report, ensure_ascii=False))
    return report


def rollback_model(con, league: str) -> bool:
    """Réactive la version précédente du modèle d'une compétition."""
    rows = db.rows(con, "SELECT rowid, created_at FROM models WHERE league=? ORDER BY created_at DESC LIMIT 2", (league,))
    if len(rows) < 2:
        return False
    con.execute("UPDATE models SET active=0 WHERE league=?", (league,))
    con.execute("UPDATE models SET active=1 WHERE rowid=?", (rows[1]["rowid"],))
    con.execute("DELETE FROM models WHERE rowid=?", (rows[0]["rowid"],))
    _MODELS.pop(league, None)
    return True


# =============================================================== cotes
def _daily_budget(con, api_remaining: int | None) -> int:
    """Budget de crédits pour aujourd'hui = crédits restants / jours restants avant le renouvellement."""
    remaining = api_remaining if api_remaining is not None else db.kv_get(con, "quota_remaining", 500)
    now = utcnow()
    next_month = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
    days_left = max(1, (next_month - now).days)
    return max(0, int((remaining - settings.min_quota_reserve) / days_left))


def store_odds(con, events: list[dict], snaps: list[dict]) -> None:
    """Enregistre matchs et cotes. Un même match venu de deux sources (ids différents) est fusionné :
    les cotes sont rattachées au match déjà connu."""
    from .teams import same_team
    alias = {}
    for e in events:
        if db.rows(con, "SELECT 1 FROM events WHERE id=?", (e["id"],)):
            con.execute("UPDATE events SET commence_time=?, updated_at=? WHERE id=?", (e["commence_time"], db.now_iso(), e["id"]))
            continue
        ko = datetime.fromisoformat(e["commence_time"])
        twin = None
        for r in db.rows(con, "SELECT id, home, away FROM events WHERE league=? AND commence_time BETWEEN ? AND ?",
                         (e["league"], (ko - timedelta(hours=3)).isoformat(), (ko + timedelta(hours=3)).isoformat())):
            if same_team(e["home"], r["home"]) and same_team(e["away"], r["away"]):
                twin = r["id"]
                break
        if twin:
            alias[e["id"]] = twin
            continue
        con.execute("""INSERT INTO events(id, league, home, away, commence_time, source, updated_at)
                       VALUES(:id,:league,:home,:away,:commence_time,:source,:u)""", {**e, "u": db.now_iso()})
    for sn in snaps:
        sn["event_id"] = alias.get(sn["event_id"], sn["event_id"])
    if snaps:
        con.executemany("""INSERT INTO odds_snapshots(event_id, bookmaker, market, selection, line, price, fetched_at, source)
                           VALUES(:event_id,:bookmaker,:market,:selection,:line,:price,:fetched_at,:source)""", snaps)


def cycle_odds(con, api=None, leagues: list[str] | None = None, force: bool = False,
               max_spend: int | None = None, hours_ahead: int = 72) -> dict:
    """Récupère les cotes Betclic + Pinnacle des compétitions ayant des matchs dans les 72 h.
    Les compétitions dont le match le plus proche commence le plus tôt passent en premier : si le budget
    de crédits du jour ne suffit pas pour tout, ce sont les matchs lointains qui attendent.
    force=True ignore le budget du jour (la réserve mensuelle reste protégée)."""
    from .sources.odds_api import OddsAPI, QuotaExceeded, normalize_events
    api = api or OddsAPI()
    today = utcnow().date()
    spent_today = db.kv_get(con, f"spent:{today}", 0)
    budget = _daily_budget(con, None)
    if force:
        remaining = db.kv_get(con, "quota_remaining", 500) or 0
        budget = max(budget, spent_today + max(0, remaining - settings.min_quota_reserve))
    report, n_markets = {}, len(settings.markets.split(","))
    planned = []
    for league in (leagues if leagues is not None else settings.active_leagues()):
        try:
            upcoming = api.events(league, hours_ahead=hours_ahead)  # gratuit
        except Exception as e:
            report[league] = f"erreur : {e}"
            continue
        if not upcoming:
            report[league] = f"aucun match dans les {hours_ahead} h"
            continue
        first = min(ev.get("commence_time", "9999") for ev in upcoming)
        planned.append((first, league))
    fetched, spent_now = 0, 0
    for first, league in sorted(planned):
        if spent_today + n_markets > budget:
            report[league] = "reportée : budget de crédits du jour atteint (matchs plus lointains)"
            continue
        if max_spend is not None and spent_now + n_markets > max_spend:
            report[league] = "reportée : crédits gardés pour les prochaines actualisations de la journée"
            continue
        try:
            raw = api.odds(league)
        except QuotaExceeded as e:
            report[league] = str(e)
            break
        except Exception as e:  # une compétition en erreur ne bloque pas les autres
            report[league] = f"erreur : {e}"
            continue
        spent_today += api.used_last or n_markets
        spent_now += api.used_last or n_markets
        fetched += 1
        events, snaps = normalize_events(raw, league, utcnow().isoformat())
        store_odds(con, events, snaps)
        with_target = len({s["event_id"] for s in snaps if s["bookmaker"] in settings.target_books})
        db.kv_set(con, f"coverage:{league}", {"events": len(events), "betclic": with_target, "date": str(today)})
        report[league] = f"{len(events)} matchs ({with_target} cotés par Betclic/Winamax/Unibet), {len(snaps)} cotes"
    db.kv_set(con, f"spent:{today}", spent_today)
    if fetched:
        db.kv_set(con, "last_odds_fetch", db.now_iso())
    if api.remaining is not None:
        db.kv_set(con, "quota_remaining", api.remaining)
    _log_run(con, "odds", quota=api.remaining, notes=json.dumps(report, ensure_ascii=False))
    return report


def core_events_soon(con, hours: int = 48) -> int:
    now = utcnow()
    marks = ",".join("?" * len(settings.active_leagues()))
    return db.rows(con, f"""SELECT COUNT(*) n FROM events WHERE league IN ({marks}) AND commence_time BETWEEN ? AND ?""",
                   (*settings.active_leagues(), now.isoformat(), (now + timedelta(hours=hours)).isoformat()))[0]["n"]


def cycle_extended(con, api=None, force: bool = False) -> dict:
    """Extension automatique : quand le calendrier principal est léger, explore jusqu'à
    EXTENDED_MAX_LEAGUES petites compétitions par jour. Les compétitions où Betclic n'a coté
    aucun match sont mémorisées et laissées de côté pendant 14 jours (économie de crédits)."""
    from .sources.odds_api import OddsAPI
    api = api or OddsAPI()
    n_core = core_events_soon(con)
    if not force and (not settings.extended_auto or n_core >= settings.extended_min_core_events):
        return {"statut": f"non nécessaire : {n_core} matchs principaux dans les 48 h"}
    try:
        active = {s["key"]: s for s in api.sports() if s.get("group") == "Soccer" and not s.get("has_outrights")}
    except Exception as e:
        return {"statut": f"liste des compétitions indisponible : {e}"}
    extra = register_extra_leagues(con)
    today = str(utcnow().date())
    candidates = [k for k in PREFERRED_EXTENDED if k in active] + sorted(k for k in active if k not in PREFERRED_EXTENDED)
    chosen = []
    for key in candidates:
        if key in settings.active_leagues():
            continue
        cov = db.kv_get(con, f"coverage:{key}")
        if cov and cov.get("betclic", 1) == 0 and cov.get("date", "") > str((utcnow() - timedelta(days=14)).date()):
            continue  # Betclic ne cote pas cette compétition : inutile de dépenser des crédits
        if cov and cov.get("date") == today:
            continue  # déjà explorée aujourd'hui
        try:
            if not api.events(key, hours_ahead=48):
                continue
        except Exception:
            continue
        info = {"name": active[key].get("title", key), "fd": FD_EXTRA.get(key) or LEAGUES.get(key, {}).get("fd"),
                "tier": 2, "extended": True}
        LEAGUES[key] = {**LEAGUES.get(key, {}), **info}
        extra[key] = LEAGUES[key]
        chosen.append(key)
        if len(chosen) >= settings.extended_max_leagues:
            break
    db.kv_set(con, "extra_leagues", extra)
    rep = cycle_odds(con, api, leagues=chosen) if chosen else {}
    return {"statut": f"{n_core} matchs principaux dans les 48 h : exploration de {len(chosen)} compétitions", **rep}


def load_books(con, event_id: str, before: datetime | None = None) -> tuple[dict, dict]:
    """Dernière cote connue par bookmaker et sélection (+ première cote relevée, par bookmaker)."""
    cond, params = "", [event_id]
    if before is not None:
        cond, params = " AND fetched_at <= ?", [event_id, before.isoformat()]
    snaps = db.rows(con, f"""SELECT bookmaker, market, selection, line, price, fetched_at, source FROM odds_snapshots
                             WHERE event_id=?{cond} ORDER BY fetched_at, id""", params)
    from .feeds import healthy_books
    live = healthy_books() if before is None or before >= utcnow() - timedelta(minutes=1) else set()
    now = utcnow()
    books, initial = {}, {}
    for s in snaps:
        key = SelKey(s["market"], s["selection"], s["line"])
        bk = books.setdefault(s["bookmaker"], {})
        if s["price"] is None or s["price"] <= 1:
            bk.pop(key, None)            # marché suspendu ou cote retirée : plus utilisable
            continue
        fetched = datetime.fromisoformat(s["fetched_at"])
        if s["bookmaker"] in live and s["source"] == "ps-stream":
            fetched = now                # flux direct en bonne santé : la cote est celle du moment
        bk[key] = (s["price"], fetched)
        initial.setdefault(s["bookmaker"], {}).setdefault(key, s["price"])
    return books, initial


# =============================================================== sélection
def evaluate_upcoming(con, now: datetime | None = None, horizon_days: int = 4) -> list[Candidate]:
    now = now or utcnow()
    events = db.rows(con, "SELECT * FROM events WHERE commence_time > ? AND commence_time < ? AND completed=0",
                     (now.isoformat(), (now + timedelta(days=horizon_days)).isoformat()))
    weight = db.kv_get(con, "weight_sharp", settings.weight_sharp)
    penalties = db.kv_get(con, "league_penalty", {})
    cands = []
    for e in events:
        books, initial = load_books(con, e["id"], before=now)
        if not any(b in books for b in settings.target_books):
            continue
        model = get_model(con, e["league"])
        teams = None
        if model is not None:
            mh, ma = match_team(e["home"], model.teams), match_team(e["away"], model.teams)
            if mh and ma and model.n_matches.get(mh, 0) >= settings.min_team_matches \
                    and model.n_matches.get(ma, 0) >= settings.min_team_matches:
                teams = (mh, ma)
        ev = {**e, "commence_time": datetime.fromisoformat(e["commence_time"]), "books": books, "initial": initial}
        cands += evaluate_event(ev, model, teams, now, weight, penalties.get(e["league"], 0))
    return cands


def cycle_select(con, now: datetime | None = None, kind: str = "select") -> dict:
    now = now or utcnow()
    bankroll = db.kv_get(con, "bankroll", settings.bankroll)
    cands = evaluate_upcoming(con, now)
    errors, best = top_errors(cands), top_value(cands)
    selections = build_selections(cands, bankroll)
    run_id = _log_run(con, kind, started=now, n_events=len({c.event_id for c in cands}),
                      n_candidates=len(cands), n_selected=len(selections))
    save_predictions(con, run_id, cands, now)
    best = {}
    for c in cands:  # résumé par match pour le calendrier (les lignes inchangées ne sont pas réécrites)
        b = best.setdefault(c.event_id, [None, 0])
        if c.exploitable and c.prob_sharp is not None and (b[0] is None or c.value > b[0]):
            b[0] = round(c.value, 4)
        b[1] += int(c.recommended)
    db.kv_set(con, "event_best", best)
    prev_run = db.kv_get(con, "latest_run")
    db.kv_set(con, "latest_run", run_id)
    out = {"run_id": run_id, "candidates": len(cands), "errors": len(errors), "best": len(best),
           "selections": len(selections)}
    if kind == "select":  # pas d'alertes pendant un rejeu historique
        from . import alerts, movements
        moves = movements.detect_all(con, now)
        out["moves"] = len(moves)
        out["alerts"] = len(alerts.generate(con, run_id, prev_run, moves, now))
    return out


def _last_saved(con, event_ids: set[str]) -> dict:
    """Dernière cote et probabilité enregistrées pour chaque sélection de ces matchs."""
    if not event_ids:
        return {}
    marks = ",".join("?" * len(event_ids))
    rows = db.rows(con, f"""SELECT p.event_id, p.bookmaker, p.market, p.selection, p.line, p.odds, p.prob FROM predictions p
                            JOIN (SELECT MAX(id) mid FROM predictions WHERE event_id IN ({marks})
                                  GROUP BY event_id, bookmaker, market, selection, IFNULL(line, -99)) l ON l.mid = p.id""",
                   tuple(event_ids))
    return {(r["event_id"], r["bookmaker"], r["market"], r["selection"], r["line"]): (r["odds"], r["prob"]) for r in rows}


_LAST_FULL = {"t": float("-inf")}


def on_odds_changes(con, event_ids: set[str], min_gap_s: float = 15.0, refresh_s: float = 300.0) -> dict:
    """Appelé dès que des cotes changent (flux temps réel). Analyse immédiate des matchs touchés, sans écrire :
    si l'un d'eux contient un pari qui passe tous les filtres et n'est pas déjà conseillé, le cycle complet
    (classements, mises, historique, notification) est lancé tout de suite. Sinon les classements sont
    rafraîchis au plus toutes les `refresh_s` secondes."""
    import time
    now = utcnow()
    weight = db.kv_get(con, "weight_sharp", settings.weight_sharp)
    penalties = db.kv_get(con, "league_penalty", {})
    marks = ",".join("?" * len(event_ids))
    evs = db.rows(con, f"SELECT * FROM events WHERE id IN ({marks}) AND completed=0 AND commence_time > ?",
                  (*event_ids, now.isoformat())) if event_ids else []
    cands = []
    for e in evs:
        books, initial = load_books(con, e["id"])
        if not any(b in books for b in settings.target_books):
            continue
        model = get_model(con, e["league"])
        teams = None
        if model is not None:
            mh, ma = match_team(e["home"], model.teams), match_team(e["away"], model.teams)
            if mh and ma and model.n_matches.get(mh, 0) >= settings.min_team_matches \
                    and model.n_matches.get(ma, 0) >= settings.min_team_matches:
                teams = (mh, ma)
        ev = {**e, "commence_time": datetime.fromisoformat(e["commence_time"]), "books": books, "initial": initial}
        cands += evaluate_event(ev, model, teams, now, weight, penalties.get(e["league"], 0))
    from .ranking import eligible
    hot = [c for c in cands if eligible(c)]
    current = {(r["event_id"], r["market"], r["selection"], r["line"]) for r in db.rows(
        con, "SELECT event_id, market, selection, line FROM predictions WHERE run_id=? AND recommended=1",
        (db.kv_get(con, "latest_run"),))}
    new = [c for c in hot if (c.event_id, c.key.market, c.key.selection, c.key.line) not in current]
    elapsed = time.monotonic() - _LAST_FULL["t"]
    if (new and elapsed >= min_gap_s) or elapsed >= refresh_s:
        _LAST_FULL["t"] = time.monotonic()
        rep = cycle_select(con)
        db.kv_set(con, "last_odds_refresh", db.now_iso())
        db.kv_set(con, "last_refresh_msg", f"flux temps réel : {len(event_ids)} matchs mis à jour, "
                                           f"{rep.get('selections', 0)} paris à jouer")
        con.commit()
        return {"analyse": "complète", "nouveaux": len(new), **rep}
    return {"analyse": "rapide", "candidats": len(cands), "nouveaux": len(new)}


def save_predictions(con, run_id: int, cands: list[Candidate], now: datetime) -> None:
    """Toutes les prédictions sont conservées, recommandées ou non (historique obligatoire).
    Avec une surveillance toutes les quelques minutes, une ligne identique à la précédente (même cote,
    même probabilité) n'est pas réécrite : l'historique garde chaque changement sans grossir inutilement.
    Les lignes classées ou recommandées sont toujours écrites (elles forment les listes affichées)."""
    prev = _last_saved(con, {c.event_id for c in cands})
    rows = []
    for c in cands:
        old = prev.get((c.event_id, c.bookmaker, c.key.market, c.key.selection, c.key.line))
        if old and not (c.recommended or c.rank_errors or c.rank_value) \
                and abs(old[0] - c.odds) < 1e-9 and abs((old[1] or 0) - c.prob) < 0.002:
            continue
        rows.append({
            "run_id": run_id, "created_at": now.isoformat(), "event_id": c.event_id, "league": c.league,
            "bookmaker": c.bookmaker, "stake_pct": c.stake_pct,
            "market": c.key.market, "selection": c.key.selection, "line": c.key.line, "label": c.label,
            "odds": c.odds, "odds_initial": c.odds_initial, "odds_fetched_at": c.odds_fetched_at.isoformat(),
            "prob": c.prob, "prob_model": c.prob_model, "prob_sharp": c.prob_sharp,
            "prob_book_norm": c.prob_book_norm, "fair_odds": c.fair_odds, "value": c.value,
            "value_low": c.value_low, "score": c.score, "confidence": c.confidence,
            "data_quality": c.data_quality, "n_matches": c.n_matches, "exploitable": int(c.exploitable),
            "rank_errors": c.rank_errors, "rank_value": c.rank_value, "recommended": int(c.recommended),
            "stake": c.stake, "model_version": settings.model_version,
            "details": json.dumps({"arguments": c.arguments, "excluded": c.reasons_excluded,
                                   "decision": c.decision, "reference": c.reference,
                                   "prob_consensus": c.prob_consensus, "n_consensus_books": c.n_consensus_books,
                                   "lam_mu": c.lam_mu, "risk": c.risk, "book_margin": c.book_margin,
                                   "confidence_points": c.confidence_points,
                                   "other_books": c.other_books, "best_price": c.best_price}, ensure_ascii=False)})
    con.executemany(f"INSERT INTO predictions({','.join(rows[0])}) VALUES({','.join(':' + k for k in rows[0])})",
                    rows) if rows else None


# =============================================================== après-match
def cycle_post(con, api=None, now: datetime | None = None) -> dict:
    """Récupère les résultats, règle les prédictions, calcule la CLV, met à jour l'apprentissage."""
    now = now or utcnow()
    pending = db.rows(con, "SELECT * FROM events WHERE completed=0 AND commence_time < ?",
                      ((now - timedelta(hours=2)).isoformat(),))
    report = {"pending": len(pending), "settled": 0}
    if not pending:
        return report
    af_results = {}
    if settings.apifootball_key:  # 0. API-Football : tous les résultats en 1 à 2 requêtes
        try:
            from .sources.apifootball import APIFootball, results as af_res
            af_results = af_res(con, APIFootball(), pending)
        except Exception as ex:
            log.warning("API-Football : %s", ex)
    leagues = {e["league"] for e in pending}
    for league in leagues:
        evs = [x for x in pending if x["league"] == league]
        results = {k: v for k, v in af_results.items() if any(e["id"] == k for e in evs)}
        code = LEAGUES.get(league, {}).get("fd")
        hist = football_data.load(code) if code else pd.DataFrame()
        if not hist.empty:  # 1. gratuit : football-data.co.uk
            names = list(set(hist["home"]) | set(hist["away"]))
            for e in [x for x in evs if x["id"] not in results]:
                mh, ma = match_team(e["home"], names), match_team(e["away"], names)
                ko = datetime.fromisoformat(e["commence_time"])
                m = hist[(hist["home"] == mh) & (hist["away"] == ma) & ((hist["date"] - ko).abs() < pd.Timedelta(days=2))]
                if len(m) and pd.notna(m.iloc[0]["hg"]):
                    results[e["id"]] = (int(m.iloc[0]["hg"]), int(m.iloc[0]["ag"]))
        missing = [e for e in evs if e["id"] not in results]
        spent = db.kv_get(con, f"spent:{now.date()}", 0)
        if missing and api is not None and league != DEMO_LEAGUE and spent + 2 <= _daily_budget(con, None) + 4:
            try:  # 2. The Odds API (2 crédits) seulement pour ce qui manque
                for g in api.scores(league):
                    if g.get("completed") and g.get("scores"):
                        sc = {s_["name"]: int(s_["score"]) for s_ in g["scores"]}
                        results[g["id"]] = (sc.get(g["home_team"]), sc.get(g["away_team"]))
                db.kv_set(con, f"spent:{now.date()}", spent + 2)
            except Exception as ex:
                log.warning("Scores %s indisponibles : %s", league, ex)
        for e in evs:
            hs = results.get(e["id"])
            if hs is None or None in hs:
                continue
            settle_event(con, e, hs)
            report["settled"] += 1
    report["learning"] = update_learning(con)
    _log_run(con, "post", notes=json.dumps(report, ensure_ascii=False))
    return report


def settle_event(con, event: dict, score: tuple[int, int]) -> None:
    con.execute("UPDATE events SET completed=1, home_score=?, away_score=?, updated_at=? WHERE id=?",
                (score[0], score[1], db.now_iso(), event["id"]))
    ko = datetime.fromisoformat(event["commence_time"])
    books, _ = load_books(con, event["id"], before=ko)
    sharp = books.get(settings.sharp_book, {})
    for p in db.rows(con, "SELECT * FROM predictions WHERE event_id=? AND settled_at IS NULL", (event["id"],)):
        key = SelKey(p["market"], p["selection"], p["line"])
        target = books.get(p.get("bookmaker") or settings.target_book, {})
        g = float(settlement_grid(key, max(score) + 1)[score[0], score[1]])
        unit = (p["odds"] - 1) * g if g > 0 else g
        closing = target.get(key, (None,))[0]
        ref = sharp if all(k in sharp for k in complement_group(key)) else target
        group = complement_group(key)
        cfp = None
        if len(group) > 1 and all(k in ref for k in group):
            cfp = fair_probs([ref[k][0] for k in group], "power")[group.index(key)]
        con.execute("""UPDATE predictions SET result=?, unit_pnl=?, pnl=?, closing_odds=?, closing_fair_prob=?,
                       clv=?, settled_at=? WHERE id=?""",
                    (g, unit, unit * (p["stake"] or 0), closing, cfp, clv_fn(p["odds"], cfp), db.now_iso(), p["id"]))
    # Paris réels déclarés par l'utilisateur sur ce match
    for b in db.rows(con, "SELECT * FROM real_bets WHERE event_id=? AND settled_at IS NULL", (event["id"],)):
        key = SelKey(b["market"], b["selection"], b["line"])
        g = float(settlement_grid(key, max(score) + 1)[score[0], score[1]])
        pnl = b["stake"] * ((b["odds_taken"] - 1) * g if g > 0 else g)
        con.execute("UPDATE real_bets SET result=?, pnl=?, settled_at=? WHERE id=?", (g, pnl, db.now_iso(), b["id"]))


# =============================================================== apprentissage
def last_predictions_sql(where: str = "1=1") -> str:
    """Dernière prédiction de chaque sélection avant le coup d'envoi (évite de compter 10 fois un pari)."""
    return f"""SELECT p.* FROM predictions p JOIN (
                 SELECT event_id, market, selection, IFNULL(line, -99) l, MAX(id) mid FROM predictions
                 WHERE settled_at IS NOT NULL GROUP BY event_id, market, selection, IFNULL(line, -99)
               ) last ON last.mid = p.id WHERE {where}"""


def update_learning(con, min_n: int = 300) -> dict:
    """Apprentissage quotidien, sur des prédictions déjà réglées (jamais sur le seul fait de gagner) :
    1. poids marché/modèle recalibré en minimisant la log loss ;
    2. par compétition, si les recommandations perdent en moyenne contre la cote de clôture (CLV < 0
       sur au moins 30 paris), la confiance y est abaissée ; si la CLV redevient positive, la pénalité tombe."""
    out = {"compétitions": _learn_league_penalties(con)}
    out.update(_learn_weight(con, min_n))
    return out


def _learn_league_penalties(con, min_bets: int = 30) -> dict:
    rows = db.rows(con, last_predictions_sql("p.recommended=1 AND p.clv IS NOT NULL"))
    by = {}
    for r in rows:
        by.setdefault(r["league"], []).append(r["clv"])
    penalties = {lg: (15 if len(v) >= min_bets and sum(v) / len(v) < 0 else 0) for lg, v in by.items()}
    db.kv_set(con, "league_penalty", penalties)
    return {lg: {"paris": len(v), "clv_moy": round(sum(v) / len(v), 4), "pénalité": penalties[lg]} for lg, v in by.items()}


def _learn_weight(con, min_n: int) -> dict:
    rows = db.rows(con, last_predictions_sql("p.prob_model IS NOT NULL AND p.prob_sharp IS NOT NULL "
                                             "AND p.market IN ('h2h','totals','btts') AND p.result IN (1,-1)"))
    if len(rows) < min_n:
        return {"poids": f"{len(rows)} prédictions réglées comparables, {min_n} nécessaires avant recalibrage"}
    y = np.array([1 if r["result"] > 0 else 0 for r in rows])
    pm = np.clip([r["prob_model"] for r in rows], 1e-4, 1 - 1e-4)
    ps = np.clip([r["prob_sharp"] for r in rows], 1e-4, 1 - 1e-4)
    best_w, best_ll = None, None
    for w in np.linspace(0, 1, 21):
        p = w * ps + (1 - w) * pm
        ll = float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))
        if best_ll is None or ll < best_ll:
            best_w, best_ll = float(w), ll
    db.kv_set(con, "weight_sharp", best_w)
    hist = db.kv_get(con, "weight_history", [])
    hist.append({"date": db.now_iso(), "weight_sharp": best_w, "log_loss": best_ll, "n": len(rows)})
    db.kv_set(con, "weight_history", hist[-100:])
    return {"poids": "recalibré", "weight_sharp": best_w, "log_loss": best_ll, "n": len(rows)}


def _log_run(con, kind, started=None, n_events=None, n_candidates=None, n_selected=None, quota=None, notes=None):
    cur = con.execute("""INSERT INTO runs(kind, started_at, finished_at, n_events, n_candidates, n_selected,
                         quota_remaining, notes) VALUES(?,?,?,?,?,?,?,?)""",
                      (kind, (started or utcnow()).isoformat(), db.now_iso(), n_events, n_candidates, n_selected,
                       quota, notes))
    return cur.lastrowid


# =============================================================== journée complète
def run_daily(con, api=None, now: datetime | None = None) -> dict:
    """Entretien quotidien, sans intervention : résultats et apprentissage → réentraînement des modèles →
    premier relevé complet des cotes → petites compétitions si besoin → paris à jouer. Le reste de la journée,
    le planificateur actualise en continu."""
    from .sources.odds_api import OddsAPI
    api = api or OddsAPI()
    log_ = {}
    for name, fn in (("après-match", lambda: cycle_post(con, api)),
                     ("préparation", lambda: cycle_prepare(con)),
                     ("cotes des matchs des prochaines 24 h", lambda: _daily_odds(con, api)),
                     ("absences (API-Football)", lambda: cycle_absences(con)),
                     ("petites compétitions", lambda: cycle_extended(con, api)),
                     ("sélection", lambda: cycle_select(con))):
        try:
            log_[name] = fn()
        except Exception as e:  # une étape en erreur n'empêche pas les suivantes
            log.exception("Étape %s en erreur", name)
            log_[name] = f"erreur : {e}"
    report = build_report(con, log_, api)
    db.kv_set(con, "last_daily", str((now or utcnow()).date()))
    return report


def leagues_by_kickoff(con, leagues: list[str], hours: int = 72) -> list[str]:
    """Compétitions triées par match le plus proche (celles sans match connu à la fin)."""
    now = utcnow()
    first = {}
    for r in db.rows(con, """SELECT league, MIN(commence_time) t FROM events WHERE completed=0 AND commence_time BETWEEN ? AND ?
                             GROUP BY league""", (now.isoformat(), (now + timedelta(hours=hours)).isoformat())):
        first[r["league"]] = r["t"]
    return sorted(leagues, key=lambda lg: first.get(lg, "9999"))


def _daily_odds(con, api) -> dict:
    """Premier relevé du matin pour les matchs des 24 h ; la surveillance continue prend ensuite le relais."""
    rep = cycle_odds(con, api, hours_ahead=24)
    for lg, msg in rep.items():
        if "matchs" in str(msg):
            db.kv_set(con, f"watch:odds:{lg}", db.now_iso())
    return rep


def _ps_morning_share(con) -> int:
    """Le matin, un quart seulement du budget PulseScore du jour : le reste sert aux actualisations suivantes."""
    from .sources.pulsescore import monthly_budget_today
    return max(2, monthly_budget_today(con) // 4)


def cycle_pulsescore(con, leagues: list[str] | None = None, max_requests: int | None = None) -> dict:
    """Tous les marchés (1N2, buts, handicaps…) Betclic, PS3838 (Pinnacle), Winamax et Unibet via PulseScore,
    compétitions au match le plus proche en premier, dans le budget du jour."""
    if not settings.pulsescore_key:
        return {"statut": "clé PulseScore absente"}
    from .sources.pulsescore import PulseScore, ingest
    rep = ingest(con, PulseScore(), leagues_by_kickoff(con, leagues or settings.active_leagues()), max_requests)
    _log_run(con, "pulsescore", notes=json.dumps(rep, ensure_ascii=False))
    return rep


def cycle_absences(con) -> dict:
    if not settings.apifootball_key:
        return {"statut": "clé API-Football absente"}
    from .sources.apifootball import APIFootball, refresh_absences
    return {"absences connues": refresh_absences(con, APIFootball())}


def build_report(con, steps: dict, api=None) -> dict:
    today = str(utcnow().date())
    run_id = db.kv_get(con, "latest_run")
    preds = db.rows(con, "SELECT * FROM predictions WHERE run_id=?", (run_id,)) if run_id else []
    sel = [p for p in preds if p["recommended"]]
    leagues = sorted({p["league"] for p in preds})
    since = (utcnow() - timedelta(days=1)).isoformat()
    settled = db.rows(con, """SELECT p.* FROM predictions p JOIN (SELECT MIN(id) mid FROM predictions WHERE recommended=1
                              GROUP BY event_id, market, selection, IFNULL(line,-99)) f ON f.mid=p.id
                              WHERE p.settled_at >= ?""", (since,))
    rep = {
        "date": today, "generated_at": db.now_iso(),
        "matches": len({p["event_id"] for p in preds}), "cotes": len(preds),
        "competitions": [LEAGUES.get(l, {}).get("name", l) for l in leagues],
        "extended": [LEAGUES.get(l, {}).get("name", l) for l in leagues if LEAGUES.get(l, {}).get("extended")],
        "value_positive": sum(1 for p in preds if p["value"] > 0),
        "best_error": max((p["value"] for p in preds), default=None),
        "selections": len(sel), "stake_total": round(sum(p["stake"] or 0 for p in sel), 2),
        "hier": {"paris_regles": len(settled), "resultat": round(sum(p["pnl"] or 0 for p in settled), 2),
                 "clv_moy": (sum(p["clv"] for p in settled if p["clv"] is not None) /
                             max(1, sum(1 for p in settled if p["clv"] is not None))) if settled else None},
        "apprentissage": (steps.get("après-match") or {}).get("learning") if isinstance(steps.get("après-match"), dict) else None,
        "credits_restants": db.kv_get(con, "quota_remaining"),
        "etapes": {k: (v if isinstance(v, (str, int, float)) else json.loads(json.dumps(v, default=str)))
                   for k, v in steps.items()},
    }
    reports = db.kv_get(con, "reports", [])
    reports = [r for r in reports if r.get("date") != today] + [rep]
    db.kv_set(con, "reports", reports[-60:])
    return rep
