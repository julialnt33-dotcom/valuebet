"""API web (FastAPI) + service de l'interface. Lancement : uvicorn valuebet.api:app --port 8000"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse

from . import backtest as bt
from . import db, pipeline
from .config import LEAGUES, book_name, settings
from .markets import LABELS, model_selections, fair_odds_from_matrix
from .metrics import betting_summary, brier, calibration, log_loss
from .ranking import NO_SELECTION_MSG
from .sources import football_data
from .teams import match_team

app = FastAPI(title="ValueBet Betclic", version="2.0")


@app.on_event("startup")
def _startup() -> None:
    from . import system
    system.keep_awake()
    with db.session() as con:
        pipeline.register_extra_leagues(con)
    if settings.auto_scheduler and settings.odds_api_key:
        from . import scheduler
        scheduler.start_background()
    if settings.auto_scheduler and settings.pulsescore_key:
        # Flux temps réel : chaque changement de cote déclenche l'analyse, sans attendre le planificateur
        from . import feeds

        def _on_changes(con, ids):
            pipeline.on_odds_changes(con, ids)
        feeds.start(on_changes=_on_changes)
WEB = Path(__file__).resolve().parent.parent / "web"
USER_KEYS = ["bankroll", "kelly_fraction", "max_stake_pct", "max_daily_exposure_pct", "min_value", "min_prob",
             "max_odds", "max_selections", "staking"]

PLACED_SQL = """SELECT p.*, e.home, e.away, e.commence_time, e.home_score, e.away_score FROM predictions p
  JOIN (SELECT MIN(id) mid FROM predictions WHERE recommended=1
        GROUP BY event_id, market, selection, IFNULL(line,-99)) f ON f.mid = p.id
  JOIN events e ON e.id = p.event_id"""


def apply_user_settings(con) -> dict:
    user = db.kv_get(con, "user_settings", {})
    for k, v in user.items():
        if k in USER_KEYS:
            setattr(settings, k, type(getattr(settings, k))(v))
    return {k: getattr(settings, k) for k in USER_KEYS}


def _league_name(code: str) -> str:
    return LEAGUES.get(code, {}).get("name", code)


def _pred_out(r: dict) -> dict:
    d = json.loads(r.get("details") or "{}")
    return {**{k: r.get(k) for k in (
        "id", "event_id", "market", "selection", "line", "label", "odds", "odds_initial", "odds_fetched_at",
        "prob", "prob_model", "prob_sharp", "prob_book_norm", "fair_odds", "value", "value_low", "score",
        "confidence", "data_quality", "n_matches", "rank_errors", "rank_value", "recommended", "stake",
        "created_at", "result", "pnl", "unit_pnl", "clv", "closing_odds", "model_version")},
        "league": _league_name(r["league"]), "market_label": LABELS.get(r["market"], r["market"]),
        "home": r.get("home"), "away": r.get("away"), "commence_time": r.get("commence_time"),
        "arguments": d.get("arguments", []), "risk": d.get("risk"), "excluded": d.get("excluded", []),
        "decision": d.get("decision"), "reference": d.get("reference"), "prob_consensus": d.get("prob_consensus"),
        "ev_per_100": round((r["value"] or 0) * 100, 2),
        "bookmaker": r.get("bookmaker") or "betclic_fr", "book_label": book_name(r.get("bookmaker") or "betclic_fr"),
        "stake_pct": r.get("stake_pct"), "best_price": d.get("best_price", True),
        "other_books": [{"book": book_name(b), "odds": o} for b, o in
                        sorted((d.get("other_books") or {}).items(), key=lambda kv: -kv[1])],
        "min_odds": (1 + settings.min_value) / r["prob"] if r.get("prob") else None}


def _latest(con, where: str, order: str, limit: int = 30) -> list[dict]:
    run_id = db.kv_get(con, "latest_run")
    if run_id is None:
        return []
    rows = db.rows(con, f"""SELECT p.*, e.home, e.away, e.commence_time FROM predictions p
                            JOIN events e ON e.id=p.event_id WHERE p.run_id=? AND {where}
                            ORDER BY {order} LIMIT ?""", (run_id, limit))
    return [_pred_out(r) for r in rows]


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/status")
def status():
    with db.session() as con:
        runs = db.rows(con, """SELECT kind, MAX(finished_at) last FROM runs GROUP BY kind""")
        return {"demo": bool(db.kv_get(con, "demo", False)), "runs": {r["kind"]: r["last"] for r in runs},
                "quota_remaining": db.kv_get(con, "quota_remaining"), "weight_sharp": db.kv_get(con, "weight_sharp", settings.weight_sharp),
                "has_api_key": bool(settings.odds_api_key), "model_version": settings.model_version,
                "target_book": settings.target_book, "sharp_book": settings.sharp_book,
                "consensus_books": settings.consensus_books,
                "target_books": [book_name(b) for b in settings.target_books],
                "last_refresh_msg": db.kv_get(con, "last_refresh_msg"),
                "last_odds_refresh": db.kv_get(con, "last_odds_refresh"),
                "watch": db.kv_get(con, "watch_state"),
                "stream": (__import__("valuebet.feeds", fromlist=["x"]).current().status()
                           if __import__("valuebet.feeds", fromlist=["x"]).current() else db.kv_get(con, "stream_status")),
                "awake": __import__("valuebet.system", fromlist=["x"]).awake_status(),
                "scheduler": __import__("valuebet.scheduler", fromlist=["x"]).status(),
                "quotas": {"the_odds_api": db.kv_get(con, "quota_remaining"),
                           "pulsescore_mois": f"{db.kv_get(con, 'ps_used:' + datetime.utcnow().strftime('%Y-%m'), 0)}/500",
                           "api_football_jour": f"{db.kv_get(con, 'af_used:' + str(datetime.utcnow().date()), 0)}/100"},
                "last_daily": db.kv_get(con, "last_daily"), "last_odds_fetch": db.kv_get(con, "last_odds_fetch"), "league_penalty": db.kv_get(con, "league_penalty", {}), "alert_channels": __import__("valuebet.alerts", fromlist=["x"]).channels(),
                "settings": apply_user_settings(con)}


@app.get("/api/dashboard")
def dashboard():
    with db.session() as con:
        apply_user_settings(con)
        run_id = db.kv_get(con, "latest_run")
        run = db.rows(con, "SELECT * FROM runs WHERE id=?", (run_id,))[0] if run_id else {}
        opp = db.rows(con, """SELECT COUNT(*) n, AVG(value) v FROM predictions WHERE run_id=? AND exploitable=1
                              AND value>0 AND rank_errors IS NOT NULL""", (run_id,))[0] if run_id else {"n": 0, "v": None}
        placed = db.rows(con, PLACED_SQL + " WHERE p.settled_at IS NOT NULL ORDER BY e.commence_time")
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        def perf(days):
            sub = [b for b in placed if days is None or datetime.fromisoformat(b["commence_time"]) >= now - timedelta(days=days)]
            s = betting_summary([{"stake": b["stake"], "odds": b["odds"], "pnl": b["pnl"], "clv": b["clv"]} for b in sub],
                                settings.bankroll)
            s.pop("curve")
            return s

        full = betting_summary([{"stake": b["stake"], "odds": b["odds"], "pnl": b["pnl"], "clv": b["clv"]} for b in placed],
                               settings.bankroll)
        by_league = {}
        for b in placed:
            g = by_league.setdefault(_league_name(b["league"]), {"league": _league_name(b["league"]), "n": 0, "staked": 0, "profit": 0})
            g["n"] += 1; g["staked"] += b["stake"]; g["profit"] += b["pnl"]
        return {
            "matches_analysed": run.get("n_events", 0), "opportunities": opp["n"], "selections": run.get("n_selected", 0),
            "avg_value": opp["v"], "last_update": run.get("finished_at"),
            "perf_7d": perf(7), "perf_30d": perf(30), "perf_all": perf(None),
            "bankroll_initial": settings.bankroll, "bankroll_theoretical": round(settings.bankroll + full["profit"], 2),
            "bankroll_curve": [{"date": b["commence_time"][:10], "bankroll": c}
                               for b, c in zip(placed, full["curve"][1:])],
            "by_league": [{**g, "yield": g["profit"] / g["staked"] if g["staked"] else 0} for g in by_league.values()],
            "engine": status(),
            "real": real_summary(con),
            "alerts": db.rows(con, "SELECT * FROM alerts ORDER BY id DESC LIMIT 8"),
            "moves": db.rows(con, """SELECT m.*, e.home, e.away FROM odds_moves m JOIN events e ON e.id=m.event_id
                                     ORDER BY m.id DESC LIMIT 8"""),
        }


def real_summary(con) -> dict:
    """Paris réellement joués, déclarés par l'utilisateur : seuls chiffres présentés comme « réels »."""
    bets = db.rows(con, "SELECT * FROM real_bets WHERE settled_at IS NOT NULL ORDER BY settled_at")
    pending = db.rows(con, "SELECT COUNT(*) n, IFNULL(SUM(stake),0) s FROM real_bets WHERE settled_at IS NULL")[0]
    s = betting_summary([{"stake": b["stake"], "odds": b["odds_taken"], "pnl": b["pnl"]} for b in bets], settings.bankroll)
    s.pop("curve")
    return {**s, "pending": pending["n"], "pending_stake": pending["s"]}


@app.get("/api/reports")
def reports_ep():
    with db.session() as con:
        return list(reversed(db.kv_get(con, "reports", [])))


@app.post("/api/run/daily")
def run_daily_ep():
    from .sources.odds_api import OddsAPI
    with db.session() as con:
        apply_user_settings(con)
        return pipeline.run_daily(con, OddsAPI())


@app.post("/api/notify/test")
def notify_test():
    from .alerts import channels, send
    if not channels():
        raise HTTPException(400, "Aucun canal configuré (NTFY_URL ou Telegram dans .env)")
    send("ValueBet : nouveau format des notifications",
         "EXEMPLE FICTIF, ne pas jouer.\n"
         "Quand un pari vaut le coup, tu recevras :\n"
         "Titre : A jouer sur Winamax : 1,2 % de ta bankroll\n"
         "Match et heure · le pari · la cote et la cote minimale à accepter · la mise en % et en € · "
         "la chance de gagner et l'avantage · les cotes chez Betclic et Unibet.", "default")
    return {"ok": True, "channels": channels()}


KEY_NAMES = {"ODDS_API_KEY": "The Odds API (cotes Betclic + Pinnacle)",
             "APIFOOTBALL_KEY": "API-Football (stats joueurs, compositions, résultats)",
             "PULSESCORE_KEY": "PulseScore (cotes Betclic, tous marchés)"}


def _env_path():
    from .config import ROOT
    return ROOT / ".env"


@app.get("/api/keys")
def keys_list():
    import os
    out = {}
    for k, label in KEY_NAMES.items():
        v = os.environ.get(k, "")
        out[k] = {"label": label, "set": bool(v), "hint": ("…" + v[-4:]) if len(v) >= 8 else ""}
    return out


@app.post("/api/keys")
def keys_save(body: dict = Body(...)):
    """Enregistre une clé dans .env (saisie par l'utilisateur dans le site), puis redémarre le service."""
    import os, re, threading
    name, value = body.get("name"), (body.get("value") or "").strip()
    if name not in KEY_NAMES:
        raise HTTPException(400, "Clé inconnue")
    if not re.fullmatch(r"[A-Za-z0-9_\-\.]{8,200}", value):
        raise HTTPException(400, "Format de clé invalide")
    path = _env_path()
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [l for l in lines if not l.startswith(name + "=")] + [f"{name}={value}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[name] = value
    threading.Timer(1.5, lambda: os._exit(0)).start()  # macOS relance le service avec la nouvelle clé
    return {"ok": True, "restart": True}


@app.post("/api/keys/test")
def keys_test():
    import os
    import requests as rq
    res = {}
    if os.environ.get("ODDS_API_KEY"):
        try:
            r = rq.get(f"{settings.odds_api_base}/sports", params={"apiKey": os.environ["ODDS_API_KEY"]}, timeout=20)
            res["ODDS_API_KEY"] = f"OK, {r.headers.get('x-requests-remaining', '?')} crédits restants" if r.ok else f"refusée (HTTP {r.status_code})"
        except Exception as e:
            res["ODDS_API_KEY"] = f"injoignable : {e}"
    if os.environ.get("APIFOOTBALL_KEY"):
        try:
            r = rq.get("https://v3.football.api-sports.io/status", headers={"x-apisports-key": os.environ["APIFOOTBALL_KEY"]}, timeout=20)
            j = r.json()
            if j.get("errors"):
                res["APIFOOTBALL_KEY"] = f"refusée : {j['errors']}"
            else:
                req = (j.get("response") or {}).get("requests", {})
                res["APIFOOTBALL_KEY"] = f"OK, {req.get('current', '?')}/{req.get('limit_day', '?')} requêtes utilisées aujourd'hui"
        except Exception as e:
            res["APIFOOTBALL_KEY"] = f"injoignable : {e}"
    if os.environ.get("PULSESCORE_KEY"):
        from . import feeds
        f = feeds.current()
        st = f.status() if f else {}
        res["PULSESCORE_KEY"] = (f"requêtes : clé enregistrée · flux temps réel : {st.get('état', 'non démarré')}"
                                 + (f" ({st['détail']})" if st.get("détail") else ""))
    return res


@app.post("/api/admin/ps-catalogue")
def ps_catalogue(book: str = "betclic", league: str = "soccer_france_ligue_one"):
    """Inventaire des marchés d'un tableau PulseScore (1 à 2 requêtes) : types de paris, paris joueurs, cotes boostées."""
    from collections import Counter
    from .sources.pulsescore import PulseScore, map_league
    with db.session() as con:
        cl = PulseScore()
        name = map_league(cl.leagues(con, book), league, book)
        if not name:
            return {"erreur": f"compétition introuvable chez {book}"}
        evs = cl.league_events(con, book, name)
    cm, raw, boost, sample = Counter(), Counter(), [], None
    for ev in evs:
        for m in ev.get("markets") or []:
            cm[(m.get("canonicalMarket"), m.get("period"))] += 1
            raw[m.get("rawName")] += 1
            txt = (str(m.get("rawName")) + " " + " ".join(str(s.get("rawName")) for s in m.get("selections") or [])).lower()
            if any(w in txt for w in ("boost", "super cote", "supercote", "cote boost", "enhanced", "promo")):
                boost.append({"event": f"{ev.get('home')} - {ev.get('away')}", "market": m.get("rawName"),
                              "selections": [(s.get("rawName"), s.get("odds")) for s in m.get("selections") or []][:6]})
        sample = sample or {k: v for k, v in ev.items() if k != "markets"}
    samples = {}
    for ev in evs[:2]:
        for m in ev.get("markets") or []:
            c = m.get("canonicalMarket")
            if c in ("ANYTIME_GOALSCORER", "MATCH_RESULT", "PLAYER_TO_ASSIST", "OVER_UNDER", "CORRECT_SCORE") and c not in samples:
                samples[c] = {k: v for k, v in m.items() if k != "selections"} | {"selections": (m.get("selections") or [])[:4]}
    return {"exemples": samples, "ligue": name, "matchs": len(evs), "marchés canoniques": [[f"{a}|{b}", n] for (a, b), n in cm.most_common()],
            "noms bruts": raw.most_common(120), "cotes boostées": boost[:20], "champs d'un match": sample}


@app.post("/api/admin/ps-dump")
def ps_dump(book: str, league_name: str = "", find: str = ""):
    """Enregistre le tableau brut d'une compétition (data/ps_dump_<book>.json) pour construire et tester le moteur.
    Sans league_name : renvoie les noms de compétitions contenant `find`."""
    import json as _json
    from .sources.pulsescore import PulseScore
    with db.session() as con:
        cl = PulseScore()
        if not league_name:
            return [n for n in cl.leagues(con, book) if find.lower() in n.lower()]
        evs = cl.league_events(con, book, league_name)
    path = settings.db_path.replace("valuebet.db", f"ps_dump_{book}.json")
    with open(path, "w") as f:
        _json.dump({"book": book, "league": league_name, "events": evs}, f, ensure_ascii=False)
    return {"matchs": len(evs), "fichier": path, "premier": {k: v for k, v in (evs[0] if evs else {}).items() if k != "markets"}}


@app.post("/api/sources/probe")
def sources_probe():
    """Interroge chaque service une fois pour découvrir ses formats (quelques requêtes seulement)."""
    import os
    import requests as rq
    out = {}
    af = os.environ.get("APIFOOTBALL_KEY")
    if af:
        h = {"x-apisports-key": af}
        base = "https://v3.football.api-sports.io"
        try:
            st = rq.get(f"{base}/status", headers=h, timeout=20).json()
            bk = rq.get(f"{base}/odds/bookmakers", headers=h, timeout=20).json()
            today = datetime.utcnow().strftime("%Y-%m-%d")
            fx = rq.get(f"{base}/fixtures", headers=h, params={"date": today}, timeout=30).json()
            out["api_football"] = {
                "status": st.get("response"), "errors": st.get("errors"),
                "bookmakers": [(b["id"], b["name"]) for b in bk.get("response", [])],
                "fixtures_today": fx.get("results"),
                "fixture_sample": (fx.get("response") or [None])[0],
                "leagues_today": sorted({(f["league"]["id"], f["league"]["country"], f["league"]["name"], f["league"]["season"])
                                         for f in fx.get("response", [])})[:400],
            }
        except Exception as e:
            out["api_football"] = f"erreur : {e}"
    ps = os.environ.get("PULSESCORE_KEY")
    if ps:
        h = {"X-Secret": ps, "Accept-Encoding": "gzip"}
        base = "https://api.pulsescore.net/api"
        res = {}
        for book in ("betclic", "ps3838"):
            try:
                ev = rq.get(f"{base}/{book}/soccer/events", headers=h, params={"page": 1, "limit": 2}, timeout=30)
                j = ev.json() if ev.headers.get("content-type", "").startswith("application/json") else {"raw": ev.text[:500]}
                res[book] = {"http": ev.status_code, "headers": {k: v for k, v in ev.headers.items() if "rate" in k.lower() or "quota" in k.lower()},
                             "total": j.get("total"), "sample": (j.get("events") or [None])[0] if isinstance(j, dict) else j}
            except Exception as e:
                res[book] = f"erreur : {e}"
        try:
            pages = []
            for page in (1, 2, 3):
                lg = rq.get(f"{base}/betclic/soccer/leagues", headers=h, params={"page": page, "limit": 30}, timeout=30).json()
                pages.append(lg)
                if not lg.get("hasNextPage"):
                    break
            res["leagues"] = [x for p_ in pages for x in (p_.get("leagues") or p_.get("data") or [])]
            res["leagues_total"] = pages[0].get("total") if pages else None
            res["leagues_keys"] = list(pages[0].keys()) if pages else None
        except Exception as e:
            res["leagues"] = f"erreur : {e}"
        out["pulsescore"] = res
    return out


@app.post("/api/admin/purge-pulsescore")
def purge_pulsescore():
    """Supprime les matchs créés par PulseScore (et leurs cotes/prédictions), avant un nouvel import propre."""
    with db.session() as con:
        ids = [r["id"] for r in db.rows(con, "SELECT id FROM events WHERE id LIKE 'ps:%'")]
        for t in ("odds_snapshots", "predictions", "odds_moves", "alerts", "real_bets"):
            con.execute(f"DELETE FROM {t} WHERE event_id LIKE 'ps:%'")
        con.execute("DELETE FROM events WHERE id LIKE 'ps:%'")
        return {"supprimés": len(ids)}


@app.post("/api/admin/soccer-mcp/start")
def soccer_mcp_start():
    """Installe football-data-mcp (environnement séparé), collecte les données, déclare soccer-mcp dans Claude Desktop."""
    from .extras import soccer_mcp
    return soccer_mcp.start()


@app.get("/api/admin/soccer-mcp/status")
def soccer_mcp_status():
    from .extras import soccer_mcp
    return soccer_mcp.state()


@app.post("/api/admin/soccer-mcp/stop")
def soccer_mcp_stop():
    from .extras import soccer_mcp
    return soccer_mcp.stop()


@app.post("/api/admin/soccer-mcp/selftest")
def soccer_mcp_selftest():
    from .extras import soccer_mcp
    return soccer_mcp.selftest()


@app.post("/api/admin/restart")
def admin_restart():
    """Redémarre le service (relit .env et le code) ; macOS le relance aussitôt."""
    import os, threading
    threading.Timer(1.0, lambda: os._exit(0)).start()
    return {"ok": True}


@app.get("/api/alerts")
def alerts_ep(limit: int = 100):
    from .alerts import channels
    with db.session() as con:
        return {"channels": channels(), "alerts": db.rows(con, "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))}


@app.get("/api/bets")
def bets_list():
    with db.session() as con:
        rows = db.rows(con, """SELECT b.*, e.home, e.away, e.commence_time, e.home_score, e.away_score FROM real_bets b
                               JOIN events e ON e.id=b.event_id ORDER BY b.id DESC""")
        return {"bets": rows, "summary": real_summary(con)}


@app.post("/api/bets")
def bets_add(bet: dict = Body(...)):
    """Déclare un pari réellement joué (Betclic, Winamax ou Unibet) (cote réellement obtenue et mise réelle)."""
    with db.session() as con:
        p = db.rows(con, "SELECT * FROM predictions WHERE id=?", (int(bet["prediction_id"]),))
        if not p:
            raise HTTPException(404, "Prédiction inconnue")
        p = p[0]
        odds, stake = float(bet["odds_taken"]), float(bet["stake"])
        if odds <= 1 or stake <= 0:
            raise HTTPException(400, "Cote ou mise invalide")
        con.execute("""INSERT INTO real_bets(created_at, prediction_id, event_id, market, selection, line, label,
                       odds_taken, stake, note, bookmaker) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (db.now_iso(), p["id"], p["event_id"], p["market"], p["selection"], p["line"], p["label"],
                     odds, stake, bet.get("note"), p.get("bookmaker")))
        return {"ok": True, "summary": real_summary(con)}


@app.get("/api/top-errors")
def top_errors_ep():
    with db.session() as con:
        return _latest(con, "p.rank_errors IS NOT NULL", "p.rank_errors")


@app.get("/api/top-value")
def top_value_ep():
    with db.session() as con:
        return _latest(con, "p.rank_value IS NOT NULL", "p.rank_value")


@app.get("/api/selections")
def selections_ep():
    with db.session() as con:
        apply_user_settings(con)
        sel = _latest(con, "p.recommended=1", "p.score DESC", 15)
        total = sum(s["stake"] for s in sel)
        return {"selections": sel, "message": None if sel else NO_SELECTION_MSG,
                "total_stake": round(total, 2), "bankroll": settings.bankroll,
                "exposure_pct": total / settings.bankroll if settings.bankroll else 0}


@app.get("/api/matches")
def matches():
    with db.session() as con:
        best = db.kv_get(con, "event_best", {})
        evs = db.rows(con, """SELECT e.* FROM events e WHERE e.commence_time > ? ORDER BY e.commence_time LIMIT 300""",
                      ((datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=3)).isoformat(),))
        for e in evs:
            e["best_value"], e["n_sel"] = (best.get(e["id"]) or [None, 0])
        for e in evs:
            e["league_name"] = _league_name(e["league"])
        return evs


@app.get("/api/matches/{event_id}")
def match_detail(event_id: str):
    with db.session() as con:
        ev = db.rows(con, "SELECT * FROM events WHERE id=?", (event_id,))
        if not ev:
            raise HTTPException(404, "Match inconnu")
        e = ev[0]
        model = pipeline.get_model(con, e["league"])
        out = {"event": {**e, "league_name": _league_name(e["league"])}, "model": None}
        if model is not None:
            mh, ma = match_team(e["home"], model.teams), match_team(e["away"], model.teams)
            if mh and ma:
                mat = model.score_matrix(mh, ma)
                lam, mu = model.rates(mh, ma)
                scores = sorted(((float(mat[i, j]), f"{i}-{j}") for i in range(6) for j in range(6)), reverse=True)[:8]
                out["model"] = {
                    "home_name_in_history": mh, "away_name_in_history": ma, "lambda": lam, "mu": mu,
                    "home": {"attack": model.attack[mh], "defence": model.defence[mh], "matches": model.n_matches.get(mh)},
                    "away": {"attack": model.attack[ma], "defence": model.defence[ma], "matches": model.n_matches.get(ma)},
                    "top_scores": [{"score": s, "prob": p} for p, s in scores],
                    "markets": [{"label": k.label(e["home"], e["away"]), "market": LABELS[k.market],
                                 "prob": 1 / fair_odds_from_matrix(k, mat)} for k in model_selections()],
                    "fitted_at": str(model.fitted_at), "train_size": model.train_size,
                }
        preds = db.rows(con, """SELECT p.*, e.home, e.away, e.commence_time FROM predictions p JOIN events e ON e.id=p.event_id
                                JOIN (SELECT MAX(id) mid FROM predictions WHERE event_id=?
                                      GROUP BY bookmaker, market, selection, IFNULL(line, -99)) l ON l.mid = p.id
                                ORDER BY p.market, p.line, p.selection, p.odds DESC""", (event_id,))
        out["predictions"] = [_pred_out(r) for r in preds]
        out["odds_history"] = db.rows(con, """SELECT bookmaker, market, selection, line, price, fetched_at FROM odds_snapshots
                                              WHERE event_id=? AND market='h2h' AND price > 1 ORDER BY fetched_at""", (event_id,))
        out["quality"] = db.kv_get(con, f"quality:{e['league']}")
        out["moves"] = db.rows(con, "SELECT * FROM odds_moves WHERE event_id=? ORDER BY id DESC", (event_id,))
        from .sources.apifootball import absences_for
        out["absences"] = absences_for(con, e["home"], e["away"], datetime.fromisoformat(e["commence_time"]))
        code = LEAGUES.get(e["league"], {}).get("fd")
        out["stats"] = None
        if code:
            from . import stats as st
            hist = football_data.load(code)
            if not hist.empty:
                names = list(set(hist["home"]) | set(hist["away"]))
                mh, ma = match_team(e["home"], names), match_team(e["away"], names)
                ko = datetime.fromisoformat(e["commence_time"])
                if mh and ma:
                    out["stats"] = {"source": "football-data.co.uk", "retrieved_at": st.retrieved_at(code),
                                    "reliability": "bonne (résultats officiels)" if code != "DEMO" else "données fictives (démo)",
                                    "home": st.team_stats(hist, mh, ko), "away": st.team_stats(hist, ma, ko),
                                    "h2h": st.head_to_head(hist, mh, ma, ko)}
        return out


@app.get("/api/history")
def history(placed_only: bool = True, limit: int = 300):
    with db.session() as con:
        if placed_only:
            rows = db.rows(con, PLACED_SQL + " ORDER BY e.commence_time DESC LIMIT ?", (limit,))
        else:
            rows = db.rows(con, pipeline.last_predictions_sql() .replace("SELECT p.*", "SELECT p.*, e.home, e.away, e.commence_time")
                           .replace("WHERE 1=1", "JOIN events e ON e.id=p.event_id ORDER BY e.commence_time DESC LIMIT ?"), (limit,))
        return [{**_pred_out(r), "score_final": f"{r['home_score']}-{r['away_score']}" if r.get("home_score") is not None else None}
                for r in rows]


@app.get("/api/performance")
def performance():
    with db.session() as con:
        apply_user_settings(con)
        rows = db.rows(con, pipeline.last_predictions_sql("p.result IN (1,-1)"))
        y = [1 if r["result"] > 0 else 0 for r in rows]
        both = [(r, yy) for r, yy in zip(rows, y) if r["prob_model"] is not None and r["prob_sharp"] is not None]
        quality = {"n": len(rows), "n_compared": len(both)}
        if both:
            for name, k in (("Modèle Dixon-Coles", "prob_model"), ("Pinnacle sans marge", "prob_sharp"), ("Mélange retenu", "prob")):
                ps, ys = [r[k] for r, _ in both], [yy for _, yy in both]
                quality[name] = {"brier": brier(ps, ys), "log_loss": log_loss(ps, ys)}
        placed = db.rows(con, PLACED_SQL + " WHERE p.settled_at IS NOT NULL ORDER BY e.commence_time")
        bets = [{"stake": b["stake"], "odds": b["odds"], "pnl": b["pnl"], "clv": b["clv"]} for b in placed]
        groups = {}
        for b in placed:
            band = next(f"{lo}–{hi}" for lo, hi in ((1, 1.5), (1.5, 2), (2, 3), (3, 5), (5, 1000)) if lo <= b["odds"] < hi)
            for dim, key in (("market", LABELS.get(b["market"], b["market"])), ("league", _league_name(b["league"])), ("band", band)):
                g = groups.setdefault(dim, {}).setdefault(key, {"key": key, "n": 0, "staked": 0.0, "profit": 0.0, "clv": []})
                g["n"] += 1; g["staked"] += b["stake"]; g["profit"] += b["pnl"]
                if b["clv"] is not None:
                    g["clv"].append(b["clv"])
        for dim in groups.values():
            for g in dim.values():
                g["yield"] = g["profit"] / g["staked"] if g["staked"] else 0
                g["clv"] = sum(g["clv"]) / len(g["clv"]) if g["clv"] else None
        all_clv = [r["clv"] for r in rows if r["clv"] is not None]
        summary = betting_summary(bets, settings.bankroll)
        return {"quality": quality, "calibration": calibration([r["prob"] for r in rows], y),
                "summary": summary, "groups": {k: list(v.values()) for k, v in groups.items()},
                "avg_clv_all_predictions": sum(all_clv) / len(all_clv) if all_clv else None,
                "weight_history": db.kv_get(con, "weight_history", []),
                "models": db.rows(con, "SELECT league, version, created_at, metrics, active FROM models ORDER BY created_at DESC LIMIT 30")}


@app.post("/api/backtest")
def backtest_ep(params: dict = Body(...)):
    leagues = params.pop("leagues", None) or settings.active_leagues()
    if db.kv_get(db.connect(), "demo", False):
        leagues = list(leagues) + [pipeline.DEMO_LEAGUE]
    codes = [LEAGUES[l]["fd"] for l in leagues if LEAGUES.get(l, {}).get("fd")]
    import pandas as pd
    pairs = [(c, football_data.load(c)) for c in codes]
    pairs = [(c, f) for c, f in pairs if not f.empty]
    codes, frames = [c for c, _ in pairs], [f for _, f in pairs]
    if not frames:
        raise HTTPException(400, "Aucun historique disponible : lance d'abord le cycle de préparation")
    allowed = set(bt.BTParams.__dataclass_fields__)
    p = bt.BTParams(league_codes=codes, **{k: v for k, v in params.items() if k in allowed and k != "league_codes"})
    results = [bt.run(f, p) for f in frames]
    # agrégation simple : on renvoie le détail par compétition et un total
    bets = sorted([b for r in results if "bets" in r for b in r["bets"]], key=lambda b: b["date"])
    total = betting_summary(bets, p.bankroll)
    return {"total": total, "per_league": [{"league": c, **{k: r.get(k) for k in ("summary", "quality", "by_market",
            "by_odds_band", "calibration", "n_evaluated", "error")}} for c, r in zip(codes, results)],
            "bets": bets[-300:], "warning": results[0].get("warning")}


@app.get("/api/settings")
def get_settings():
    with db.session() as con:
        return apply_user_settings(con)


@app.post("/api/settings")
def set_settings(values: dict = Body(...)):
    with db.session() as con:
        user = db.kv_get(con, "user_settings", {})
        for k, v in values.items():
            if k in USER_KEYS:
                user[k] = v
        if float(user.get("max_stake_pct", settings.max_stake_pct)) > 0.05:
            raise HTTPException(400, "Mise maximale par pari plafonnée à 5 % de la bankroll")
        db.kv_set(con, "user_settings", user)
        db.kv_set(con, "bankroll", float(user.get("bankroll", settings.bankroll)))
        return apply_user_settings(con)


@app.post("/api/run/{cycle}")
def run_cycle(cycle: str):
    with db.session() as con:
        apply_user_settings(con)
        if cycle == "prepare":
            return pipeline.cycle_prepare(con)
        if cycle == "odds":
            return pipeline.cycle_odds(con)
        if cycle == "odds-now":  # actualisation immédiate demandée depuis le site, hors budget du jour
            rep = pipeline.cycle_odds(con, leagues=__import__("valuebet.scheduler", fromlist=["x"])._leagues_today(con), force=True)
            return {"cotes": rep, "sélection": pipeline.cycle_select(con)}
        if cycle == "pulsescore":
            return pipeline.cycle_pulsescore(con)
        if cycle == "absences":
            return pipeline.cycle_absences(con)
        if cycle == "extended":
            return pipeline.cycle_extended(con, force=True)
        if cycle == "select":
            return pipeline.cycle_select(con)
        if cycle == "post":
            from .sources.odds_api import OddsAPI
            return pipeline.cycle_post(con, OddsAPI() if settings.odds_api_key else None)
        raise HTTPException(400, "Cycle inconnu")
