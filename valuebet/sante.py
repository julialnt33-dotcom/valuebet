"""Bilan de santé de ValueBet (workflow « Bilan de santé », lancé à la main).

Lit la copie en ligne de la base sans rien publier ni notifier. N'affiche que des totaux, des âges et des noms de
championnats : les journaux GitHub sont publics.
"""
from __future__ import annotations

import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from valuebet import cloud, db

LATE = (6, 24)          # heures après le coup d'envoi : au-delà de 6 h un résultat devrait être connu, au-delà de 24 h c'est un oubli


def _dt(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _age(now: datetime, s) -> str:
    d = _dt(s)
    if d is None:
        return "?"
    h = (now - d).total_seconds() / 3600
    return f"{h * 60:.0f} min" if abs(h) < 1 else f"{h:.1f} h" if abs(h) < 48 else f"{h / 24:.1f} j"


def _tables(con) -> set[str]:
    return {r["name"] for r in db.rows(con, "SELECT name FROM sqlite_master WHERE type='table'")}


def _stamp(v):
    """Date d'une valeur enregistrée (texte ISO, ou dictionnaire avec une date)."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        for k in ("at", "stamp", "time", "date", "last", "until"):
            if v.get(k):
                return v[k]
    return None


def sources(con, now: datetime) -> list[str]:
    out = []
    for r in db.rows(con, "SELECT key, value FROM kv WHERE key LIKE 'c_last:%' OR key LIKE 'direct_pause:%' "
                          "OR key IN ('latest_run', 'last_odds_refresh', 'quota_remaining', 'oddsapi_remaining') ORDER BY key"):
        v = db.kv_get(con, r["key"])
        if r["key"] in ("quota_remaining", "oddsapi_remaining"):
            out.append(f"{r['key']} : {v if isinstance(v, (int, float)) else type(v).__name__}")
        elif r["key"].startswith("direct_pause:"):
            until = _dt(_stamp(v))
            out.append(f"{r['key']} : {'en pause encore ' + _age(until, now.isoformat()) if until and until > now else 'inactive'}")
        else:
            out.append(f"{r['key']} : il y a {_age(now, _stamp(v))}")
    return out


def coverage(con, now: datetime) -> list[str]:
    have = _tables(con)
    if "c_events" not in have:
        return ["pas de matchs enregistrés"]
    ev = {r["id"]: r for r in db.rows(con, "SELECT id, league, start FROM c_events WHERE start >= ? AND start < ?",
                                          (now.isoformat(), (now + timedelta(days=7)).isoformat()))}
    per = Counter(r["league"] for r in ev.values())
    books, fresh = defaultdict(set), {}
    if "c_quotes" in have and ev:
        for r in db.rows(con, "SELECT event, book, MAX(fetched_at) AS at FROM c_quotes GROUP BY event, book"):
            e = ev.get(r["event"])
            if e:
                books[(e["league"], r["book"])].add(r["event"])
                k = (e["league"], r["book"])
                fresh[k] = max(fresh.get(k) or "", r["at"] or "")
    out = []
    for lg, n in sorted(per.items()):
        bk = ", ".join(f"{b} {len(books[(l, b)])} (relevé il y a {_age(now, fresh[(l, b)])})"
                       for (l, b) in sorted(books) if l == lg)
        out.append(f"{lg} : {n} matchs sur 7 jours | {bk or 'aucune cote'}")
    return out or ["aucun match dans les 7 jours"]


def pending(con, now: datetime) -> list[str]:
    """Ce que Progrès affiche « En attente » : par onglet et par ancienneté du match."""
    bets = cloud.past_bets(con, now)
    late = defaultdict(Counter)
    for b in bets:
        if b.get("r") is not None or b.get("nv"):
            continue
        h = ((now - (_dt(b["d"]) or now)).total_seconds()) / 3600
        late[b["t"]]["moins de 6 h" if h < LATE[0] else "6 à 24 h" if h < LATE[1] else "plus de 24 h"] += 1
    done = Counter(b["t"] for b in bets if b.get("r") is not None)
    nv = Counter(b["t"] for b in bets if b.get("nv"))
    out = [f"{t} : réglés {done[t]}, non vérifiables {nv[t]}, en attente {dict(late[t]) or 0}" for t in sorted({b['t'] for b in bets})]
    per = defaultdict(Counter)
    for b in bets:
        if b["t"] == "stats" and b.get("s") != "écarts énormes":
            per[b["d"][:10]]["reconstitués" if b.get("a") else "Top gardé"] += 1
    out += [f"Stats du {d} : {dict(c)}" for d, c in sorted(per.items())[-5:]]
    days = defaultdict(Counter)
    for b in bets:
        days[b["d"][:10]][b["t"] + ("/" + b["s"] if b.get("s") else "") + (" nv" if b.get("nv") else "")] += 1
    out += [f"Jour {d} : {sum(c.values())} paris {dict(sorted(c.items()))}" for d, c in sorted(days.items())[-4:]]
    have = _tables(con)
    since = (now - timedelta(days=30)).isoformat()
    if "c_statpicks" in have:
        out.append(f"Stats non vérifiables (équipes) par marché : {dict(Counter(r['league'][7:] + ' ' + str(r['market']) + ' ' + str(r['period']) for r in db.rows(con, 'SELECT league, market, period FROM c_statpicks WHERE result IS NULL AND settled_at IS NOT NULL AND start >= ?', (since,))))}")
        out.append(f"Stats réglés (équipes) par marché : {dict(Counter(str(r['market']) for r in db.rows(con, 'SELECT market FROM c_statpicks WHERE result IS NOT NULL AND start >= ?', (since,))))}")
    if "c_picks" in have:
        out.append(f"À jouer / à tenter non vérifiables : {dict(Counter(str(r['kind']) + ' ' + str(r['league']) for r in db.rows(con, 'SELECT kind, league FROM c_picks WHERE result = ? AND start >= ?', ('non vérifiable', since))))}")
    if "c_boosts" in have:
        out.append(f"Cotes boostées par jugement : {dict(Counter(str(r['verdict']) + (' sans match' if (r['legs'] or '[]') == '[]' else ' avec match') + (' réglée' if r['result'] is not None else '') for r in db.rows(con, 'SELECT verdict, legs, result FROM c_boosts WHERE start >= ?', (since,))))}")
    have = _tables(con)
    old = (now - timedelta(hours=LATE[1])).isoformat()
    for table, cond in (("c_statpicks", "settled_at IS NULL"), ("c_joueurs", "settled_at IS NULL AND value > 0"),
                        ("c_picks", "settled_at IS NULL AND result IS NULL")):
        if table in have:
            c = Counter(r["league"] for r in db.rows(con, f"SELECT league FROM {table} WHERE {cond} AND start < ? AND start >= ?",
                                                      (old, (now - timedelta(days=30)).isoformat())))
            if c:
                out.append(f"{table}, matchs de plus de 24 h sans résultat : {dict(c)}")
    return out or ["aucun pari passé"]


def calibration(con, now: datetime) -> list[str]:
    """Rendement réel des paris Stats (équipes) à mise égale, selon l'avis de Pinnacle et la solidité du modèle (totaux seulement)."""
    if "c_statpicks" not in _tables(con):
        return ["pas de paris Stats"]
    rows = db.rows(con, "SELECT * FROM c_statpicks WHERE result IS NOT NULL AND wild = 0 AND start >= ?", ((now - timedelta(days=30)).isoformat(),))
    def line(name, L):
        if not L:
            return f"{name} : 0"
        ret = sum((r["odds"] - 1) if r["result"] == 1 else 0 if r["result"] == 0.5 else -1 for r in L)
        return (f"{name} : {len(L)} paris, gagnés {sum(r['result'] == 1 for r in L)}, prévus {sum(r['prob'] for r in L):.1f}, "
                f"rendement {ret / len(L) * 100:+.1f} %, cote moyenne {sum(r['odds'] for r in L) / len(L):.2f}")
    out = [line("tous", rows)]
    pin = lambda r: r["odds"] * r["pinnacle"] if r["pinnacle"] else None
    for name, f in (("Pinnacle ≥ 1,00", lambda x: x is not None and x >= 1.0), ("Pinnacle 0,97 à 1,00", lambda x: x is not None and 0.97 <= x < 1.0),
                    ("Pinnacle 0,92 à 0,97", lambda x: x is not None and 0.92 <= x < 0.97), ("Pinnacle < 0,92", lambda x: x is not None and x < 0.92),
                    ("sans Pinnacle", lambda x: x is None)):
        out.append(line(name, [r for r in rows if f(pin(r))]))
    try:
        solid = [r for r in rows if r["prob"] and cloud._team_low(r)[2]]
        out.append(line("modèle sûr", solid))
        out.append(line("modèle moins sûr", [r for r in rows if r not in solid]))
    except Exception as e:
        out.append(f"sûr/moins sûr : {type(e).__name__}")
    fam = defaultdict(list)
    for r in rows:
        fam[str(r["market"])].append(r)
    out += [line(f"marché {k}", v) for k, v in sorted(fam.items(), key=lambda x: -len(x[1]))[:8]]
    return out


def notifications(con, now: datetime) -> list[str]:
    """Notifications des 12 dernières heures : type, heure de Paris, bookmaker, délai avant le match (sans le pari)."""
    from zoneinfo import ZoneInfo
    paris = lambda s: (_dt(s) or now).replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Paris")).strftime("%d/%m %H:%M")
    since, have, out = (now - timedelta(hours=12)).isoformat(), _tables(con), []
    if "c_picks" in have:
        for r in db.rows(con, "SELECT created_at, kind, book, start, notified FROM c_picks WHERE created_at >= ? ORDER BY created_at", (since,)):
            out.append(f"{paris(r['created_at'])} pari {r['kind']} {r['book']} (match dans {_age(_dt(r['start']) or now, r['created_at'])}, notifié {r['notified']})")
    if "c_boosts" in have:
        for r in db.rows(con, "SELECT sent_at, book, start, verdict, dropped, gone_at FROM c_boosts WHERE sent_at >= ? ORDER BY sent_at", (since,)):
            out.append(f"{paris(r['sent_at'])} cote boostée {r['book']} (match dans {_age(_dt(r['start']) or now, r['sent_at'])}, verdict {r['verdict']}, "
                       f"« trop tard » envoyé {r['dropped']}, retirée {'oui à ' + paris(r['gone_at']) if r['gone_at'] else 'non'})")
    if "c_subs" in have:
        for r in db.rows(con, "SELECT last_ok, fails FROM c_subs"):
            out.append(f"appareil abonné : dernière notification reçue par le service {paris(r['last_ok']) if r['last_ok'] else 'jamais'}, échecs {r['fails']}")
    return out or ["aucune notification"]


def today(con, now: datetime) -> list[str]:
    """Ce que donneraient Stats, « À jouer » et « À tenter » maintenant, sans notifier."""
    from valuebet import board_engine, implied, joueurs, learning, membres, stats_picks
    from valuebet.oddsmaker import service as om, stretch as om_stretch, tracker as om_tracker
    cloud.notify = lambda *a, **k: False
    if "c_subs" in _tables(con):
        con.execute("DELETE FROM c_subs")
        con.commit()
    idx = cloud.load_index(con)
    membres.purge(con, idx, now)
    res = cloud.compute(con, idx, learning.Learner(db.kv_get(con, "c_learning")))
    om_events, om_mps, om_quotes, om_imps = res.pop("_om")
    all_mps = res.pop("_mps")
    day_events, jour = stats_picks.match_day(om_events, now)
    nv_ps = board_engine.no_vig([q for q in om_quotes if q.book == board_engine.SHARP])
    sharp_ev = defaultdict(dict)
    for sel, b in nv_ps.items():
        sharp_ev[sel[0]][sel[1:]] = b[board_engine.SHARP]

    def sharp_ref(sel):
        p = nv_ps.get(sel, {}).get(board_engine.SHARP)
        if p is None and sharp_ev.get(sel[0]):
            p = implied.derived((om_imps or {}).get(sel[0]), sharp_ev[sel[0]], *sel[1:])
        return p

    s_fix = float((db.kv_get(con, "om_stretch") or {}).get("s") or 0.0)
    stat_mps = om_stretch.apply(con, om_events, s_fix, om_mps)
    sp = stats_picks.picks(om_quotes, day_events, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS),
                           now, sharp_ref)
    pl, _ = joueurs.run(con, om_quotes, day_events, om_imps, all_mps, now)
    top = stats_picks.top(sp, pl)
    play = [b for b in res["play"] if b.stake_pct >= cloud.PLAY_MIN_STAKE]
    tries, _ = cloud.tries(con, top, {(b.event, b.label) for b in play}, now)
    from valuebet import combines
    per_book = stats_picks.candidates(om_quotes, day_events, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS),
                                      now, sharp_ref, per_book=True)
    combos = combines.build(per_book, now)
    mm = combines.mymatch(day_events, om_imps, all_mps, om_quotes, now)
    combo_lines = [f"combinés : {len(combos)} ; sélections sûres par bookmaker {dict(Counter(c['book'] for c in per_book if c['solid'] and not c['wild']))}",
                   *(f"  {c['book']} : {len(c['legs'])} sélections, cote {c['odds']}, chance {c['prob']:.2f}, avantage prudent {c['value_low']:+.2f}, mise {c['stake_pct']:.4f}{' (grosse cote)' if c['big'] else ''}" for c in combos),
                   f"My Match : {len(mm)} idées, dont {sum(1 for x in mm if x['offer'])} vendues par un bookmaker"]
    return [f"jour de match {jour} : {len(day_events)} matchs {dict(Counter(e['league'] for e in day_events.values()))}",
            f"Stats, top du jour : {len(top)} paris dont {sum(c['solid'] for c in top)} sûrs, "
            f"types {dict(Counter(c['type'].split(' · ')[0] for c in top))}, sur {len({c['event'] for c in top})} matchs",
            f"détail des types : {dict(Counter(c['type'].split(' · ')[0] + ' / ' + str(c.get('market')) for c in top))}",
            f"joueurs : {dict(Counter(p['verdict'] for p in pl))}",
            f"À jouer : {len(play)} | À tenter : {len(tries)} | cotes boostées en cours : {len(res.get('boosts') or [])}", *combo_lines]


def combo_diag(con, now: datetime) -> list[str]:
    """Combinés : sélections sûres et combinés possibles selon l'horizon (jours de match) et l'âge maximal des cotes (totaux seulement)."""
    from zoneinfo import ZoneInfo
    from valuebet import board_engine, combines, implied, learning, membres, stats_picks
    from valuebet.oddsmaker import service as om, stretch as om_stretch, tracker as om_tracker
    out = []
    if "c_statpicks" in _tables(con):           # historique : jours avec au moins 2 paris sûrs sur 2 matchs différents
        rows = db.rows(con, "SELECT * FROM c_statpicks WHERE wild = 0 AND start >= ?", ((now - timedelta(days=30)).isoformat(),))
        per = defaultdict(lambda: defaultdict(set))
        for r in rows:
            try:
                if r["prob"] and cloud._team_low(r)[2]:
                    d = datetime.fromisoformat(r["start"]).replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Paris")).date().isoformat()
                    per[d][r["book"]].add(r["event"])
            except Exception:
                pass
        days = sorted({datetime.fromisoformat(r["start"]).replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Paris")).date().isoformat() for r in rows})
        out.append("historique, matchs avec un pari sûr par jour et par bookmaker : " +
                   " ; ".join(f"{d} {dict((b, len(v)) for b, v in per[d].items()) or '{}'}" for d in days))
        # combinés du jour même réglés : toutes les paires de paris sûrs d'un même jour chez un même bookmaker
        sol = [r for r in rows if r["result"] is not None and r["prob"] and cloud._team_low(r)[2]]
        by = defaultdict(list)
        for r in sol:
            d = datetime.fromisoformat(r["start"]).replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Paris")).date().isoformat()
            by[(d, r["book"])].append(r)
        import itertools, math
        for n in (2, 3):
            st, ret, prev, won = 0, 0.0, 0.0, 0
            for L in by.values():
                for legs in itertools.combinations(L, n):
                    if len({r["event"] for r in legs}) < n:
                        continue
                    st += 1
                    res = [r["result"] for r in legs]
                    pay = 0.0 if any(x == 0 for x in res) else math.prod(r["odds"] if x == 1 else 1.0 for r, x in zip(legs, res))
                    ret += pay - 1
                    won += pay > 0
                    prev += math.prod(r["prob"] for r in legs)
            out.append(f"combinés de {n} paris sûrs réglés (même jour, même bookmaker) : {st}, passés {won}, prévus {prev:.1f}, rendement {ret / st * 100 if st else 0:+.1f} %")
    cloud.notify = lambda *a, **k: False
    idx = cloud.load_index(con)
    res = cloud.compute(con, idx, learning.Learner(db.kv_get(con, "c_learning")))
    om_events, om_mps, om_quotes, om_imps = res.pop("_om")
    nv_ps = board_engine.no_vig([q for q in om_quotes if q.book == board_engine.SHARP])
    sharp_ev = defaultdict(dict)
    for sel, b in nv_ps.items():
        sharp_ev[sel[0]][sel[1:]] = b[board_engine.SHARP]

    def sharp_ref(sel):
        p = nv_ps.get(sel, {}).get(board_engine.SHARP)
        if p is None and sharp_ev.get(sel[0]):
            p = implied.derived((om_imps or {}).get(sel[0]), sharp_ev[sel[0]], *sel[1:])
        return p
    stat_mps = om_stretch.apply(con, om_events, float((db.kv_get(con, "om_stretch") or {}).get("s") or 0.0), om_mps)
    app = om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS)
    paris = ZoneInfo("Europe/Paris")
    day = lambda d: d.replace(tzinfo=timezone.utc).astimezone(paris).date()
    left = {k: e for k, e in om_events.items() if e["start"] > now + timedelta(minutes=5)}
    dl = sorted({day(e["start"]) for e in left.values()})
    out.append("matchs à venir par jour : " + " ; ".join(f"{d} {sum(1 for e in left.values() if day(e['start']) == d)} (avec stats {sum(1 for k, e in left.items() if day(e['start']) == d and k in stat_mps)})" for d in dl[:6]))
    # âge des cotes des bookmakers français par jour de match
    for d in dl[:4]:
        ages = defaultdict(list)
        for q in om_quotes:
            e = left.get(q.event)
            if e and day(e["start"]) == d and q.book in board_engine.TARGETS:
                try:
                    ages[q.book].append((now - datetime.fromisoformat(q.fetched_at)).total_seconds() / 3600)
                except Exception:
                    pass
        out.append(f"cotes du {d} : " + ", ".join(f"{b} {len(a)} cotes, âge médian {sorted(a)[len(a) // 2]:.0f} h, plus récente {min(a):.0f} h" for b, a in ages.items() if a))
    for n_days in (1, 2, 3):
        evs = {k: e for k, e in left.items() if day(e["start"]) in dl[:n_days]}
        for age in (24, 48, 72):
            old = stats_picks.MAX_AGE_H
            stats_picks.MAX_AGE_H = age
            try:
                pb = stats_picks.candidates(om_quotes, evs, stat_mps, app, now, sharp_ref, per_book=True)
            finally:
                stats_picks.MAX_AGE_H = old
            sol = [c for c in pb if c["solid"] and not c["wild"]]
            cb = combines.build(pb, now)
            out.append(f"horizon {n_days} jour(s), cotes de moins de {age} h : sûrs par bookmaker {dict(Counter(c['book'] for c in sol))}, "
                       f"matchs {len({c['event'] for c in sol})}, combinés {len(cb)} " +
                       str([(c['book'], len(c['legs']), c['odds'], round(c['value_low'], 3), c['stake_pct']) for c in cb]))
    return out


def report(con, now: datetime) -> list[str]:
    lines = []
    for title, part in (("Sources de cotes", sources), ("Matchs couverts", coverage), ("Paris passés", pending), ("Notifications", notifications), ("Rendement réel des paris Stats", calibration),
                        ("Paris du jour", today), ("Diagnostic combinés", combo_diag)):
        lines.append(f"== {title}")
        try:
            lines += part(con, now)
        except Exception as e:      # un bloc en panne ne doit pas masquer les autres
            lines.append(f"ERREUR {type(e).__name__} : {str(e)[:160]}")
    return lines


def main() -> None:
    from valuebet import coffre
    coffre.restore(Path("live"))
    con = db.connect("live/state.db")
    now = cloud.utcnow()
    if os.environ.get("LIVE_AT"):
        print(f"Dernière publication du site : il y a {_age(now, os.environ['LIVE_AT'])}")
    print("\n".join(report(con, now)))


if __name__ == "__main__":
    main()
