"""Diagnostic 4 (branche de travail) : le nouveau code sur les vraies données. Totaux seulement."""
import warnings
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from valuebet import cloud, coffre, db, prix, sante, stats_picks as S, stats_track
from valuebet.diag import pnl
from valuebet.diag2 import ev_se
from valuebet.oddsmaker import service as om, stretch, tracker
from valuebet.stats_track import paris_day

warnings.filterwarnings("ignore")


def replay(con):
    print("== 1. Nouvelle règle rejouée (4 au 20 décembre)")
    best = {}
    for r in db.rows(con, "SELECT * FROM c_track WHERE COALESCE(boost,0)=0 AND p_sharp IS NOT NULL"):
        k = (r["event"], r["market"], r["period"], r["line"], r["outcome"])
        if k not in best or r["odds"] > best[k]["odds"]:
            best[k] = r
    by = defaultdict(list)
    for r in best.values():
        if not prix.MIN_ODDS <= r["odds"] <= prix.MAX_ODDS:
            continue
        w = om.PRIOR_WEIGHTS.get(tracker.group(r["market"], r["period"]), .05)
        p = S._sig((1 - w) * S._logit(r["p_sharp"]) + w * S._logit(r["p_model"])) if r["p_model"] else r["p_sharp"]
        ret = r["odds"] * (p - (0.008 if "dérivé" in (r["cat"] or "") else 0) - 0.004)
        if prix.FLOOR <= ret <= prix.TOO_GOOD:
            by[paris_day(r["start"])].append({"event": r["event"], "market": r["market"], "period": r["period"], "line": r["line"], "outcome": r["outcome"], "of": "team",
                                              "ret": ret, "odds": r["odds"], "r": r["won"], "clv": r["clv"], "day": paris_day(r["start"])})
    X = [c for d in by for c in prix.choose(by[d], [], {}, 10)]
    Y = [c for c in X if c["r"] is not None]
    m, se, k = ev_se([pnl(c["odds"], c["r"]) for c in Y], [c["event"] for c in Y])
    g = defaultdict(float)
    for c in Y:
        g[c["day"]] += 5 * pnl(c["odds"], c["r"])
    C = [c["clv"] for c in X if c["clv"] is not None]
    print(f"{len(X)} paris sur {len(by)} jours, {len(Y)} réglés ({k} matchs), gagnés {sum(c['r'] == 1 for c in Y)}, rendement {m * 100:+.1f} % ± {se * 100:.0f}, total {sum(g.values()):+.1f} €, "
          f"jours + {sum(v > 0 for v in g.values())} - {sum(v < 0 for v in g.values())}, attendu {(np.mean([c['ret'] for c in X]) - 1) * 100:+.1f} %, clôture {np.mean(C) * 100:+.1f} % ({len(C)})")


def removed(con):
    print("== 2. Paris affichés puis retirés avant leur match (depuis le 14 décembre)")
    kept = {(r["event"], r["market"], r["period"], r["line"], r["outcome"]) for r in db.rows(con, "SELECT * FROM c_top WHERE of='team'")}
    out = {}
    for r in db.rows(con, "SELECT * FROM c_statpicks WHERE wild=0 AND result IS NOT NULL ORDER BY first_at"):
        k = (r["event"], r["market"], r["period"], r["line"], r["outcome"])
        if paris_day(r["start"]) >= "2026-12-14" and k not in kept:
            out.setdefault(k, r)
    by = defaultdict(list)
    for r in out.values():
        by[paris_day(r["start"])].append(5 * pnl(r["odds"], r["result"]))
    allv = [v for L in by.values() for v in L]
    print(f"{len(allv)} paris différents, total {sum(allv):+.1f} € ; par jour { {d: (len(L), round(sum(L), 1)) for d, L in sorted(by.items())} }")
    late = [r for r in out.values() if (datetime.fromisoformat(r["start"]) - datetime.fromisoformat(r["first_at"])) < timedelta(hours=12)]
    print(f"dont proposés moins de 12 h avant le match : {len(late)}, {5 * sum(pnl(r['odds'], r['result']) for r in late):+.1f} €")


def slate(con):
    print("== 3. Matchs du 20 décembre : ce que la nouvelle liste aurait donné, chaque match jugé juste avant son coup d'envoi")
    from valuebet.boards import Quote
    idx, day = cloud.load_index(con), "2026-12-20"
    E = {r["id"]: {"home": r["home"], "away": r["away"], "league": r["league"], "start": datetime.fromisoformat(r["start"])} for r in db.rows(con, "SELECT * FROM c_events") if paris_day(r["start"]) == day}
    qs = [Quote(q["event"], q["book"], q["market"], q["period"], q["line"], q["outcome"], q["label"], q["odds"], q["fetched_at"]) for q in db.rows(con, "SELECT * FROM c_quotes")
          if q["event"] in E and q["fetched_at"] <= E[q["event"]]["start"].isoformat()]
    mps = cloud.matrices(con, idx, E)
    mps = stretch.apply(con, E, float((db.kv_get(con, "om_stretch") or {}).get("s") or 0), {k: v for k, v in mps.items() if hasattr(v, "prob")})
    imps = cloud.implied_models(con, qs)
    ap = tracker.Applier(tracker.fit(con, om.PRIOR_WEIGHTS), om.PRIOR_WEIGHTS)
    print("poids du modèle :", {g: (c["poids"], c["n_matchs"]) for g, c in ap.t.items() if c["n"] > 400})
    C, info = [], {}
    for k, e in E.items():
        now = e["start"] - timedelta(minutes=10)
        c, i = prix.candidates(qs, {a: b for a, b in E.items() if b["start"] >= e["start"]}, mps, ap, imps, now)
        C += [x for x in c if x["event"] == k]
        info[k] = i[k]
    X = prix.choose(C, [], mps, 99)
    print(f"{len(E)} matchs, références {dict(Counter(v['ref'] for v in info.values()))}, meilleurs retours {sorted((v['best'] for v in info.values() if v['best']), reverse=True)}")
    print(f"{len(C)} paris au bon prix, {len(X)} retenus sur {len({x['event'] for x in X})} matchs ; plafond de 10 : {len(prix.choose(C, [], mps, 10))}")
    for x in X:
        print(f"  {x['type']} | {x['book']} cote {x['odds']} | retour {x['ret']} | réf {x['ref']} | chance {x['prob']} pinnacle {x['pinnacle']} stats {x['p_stats']} | ailleurs {list(x['others'].values())} | {x['league'][7:]}")


if __name__ == "__main__":
    coffre.restore(Path("live"))
    con = db.connect("live/state.db")
    for f in (replay, removed, slate, lambda c: print("\n".join(["== 4. Bilan de santé, paris du jour"] + sante.today(c, cloud.utcnow()) + sante.pending(c, cloud.utcnow())[:8]))):
        try:
            f(con)
        except Exception as e:
            import traceback
            print("ERREUR", type(e).__name__, str(e)[:200], traceback.format_exc().splitlines()[-6:])
