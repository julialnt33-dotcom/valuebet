"""Bilan de santé de ValueBet (workflow « Bilan de santé », lancé à la main).

Lit la copie en ligne de la base sans rien publier ni notifier. N'affiche que des totaux, des âges et des noms de
championnats : les journaux GitHub sont publics.
"""
from __future__ import annotations

import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from valuebet import cloud, combines, db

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


def exchange(con, now: datetime) -> list[str]:
    """Bourse Smarkets : matchs dont le juste prix est connu en direct, par compétition, et marchés en mouvement."""
    from valuebet import bourse
    books = bourse.load(con)
    ev = {r["id"]: r for r in db.rows(con, "SELECT id, league, start FROM c_events WHERE start > ? AND start < ?",
                                          (now.isoformat(), (now + timedelta(days=7)).isoformat()))}
    per, have = Counter(e["league"] for e in ev.values()), Counter(ev[k]["league"] for k in books if k in ev)
    last = max((b.at for b in books.values()), default=None)
    idx = cloud.load_index(con)
    moved = bourse.moved(con, bourse.load(con, now), idx.events, now)
    return [f"dernier relevé il y a {_age(now, last)} ; " + ", ".join(f"{lg[7:]} {have[lg]}/{n}" for lg, n in sorted(per.items())),
            f"marché en mouvement depuis la dernière lecture d'un bookmaker : {len(moved)} match(s)"]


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
    from valuebet.learning import has_results
    soon = Counter(r["league"] for r in db.rows(con, "SELECT league FROM c_events WHERE start > ? AND start < ?",
                                                ((now - timedelta(days=3)).isoformat(), (now + timedelta(days=7)).isoformat())))
    out.append(f"compétitions proposées sans source de résultats (à brancher) : {({k: v for k, v in soon.items() if not has_results(k)}) or 'aucune'}")
    stuck = cloud.stuck(con, now)
    out.append(f"paris montrés sans résultat 24 h après le match (devrait être vide) : {stuck or 'aucun'}")
    # essai des sources de résultats sur les matchs dont un pari attend encore (copie locale de la base, rien n'est publié)
    wait = {r["event"] for r in db.rows(con, "SELECT event FROM c_statpicks WHERE settled_at IS NULL AND start < ? UNION "
                                             "SELECT event FROM c_picks WHERE result IS NULL AND start < ?",
                                        ((now - timedelta(hours=3)).isoformat(),) * 2)} | combines.pending(con, now)
    if wait:
        from valuebet.sources import espn
        got = cloud.final_scores(con, wait)
        lg = Counter(r["league"] for r in db.rows(con, f"SELECT league FROM c_events WHERE id IN ({','.join('?' * len(wait))})", tuple(wait)))
        esp = sum(1 for k in db.rows(con, "SELECT key FROM kv WHERE key LIKE 'espn:%'"))
        out.append(f"matchs en attente d'un score : {len(wait)} {dict(lg)} ; scores trouvés maintenant : {len(got)} "
                   f"(dont mi-temps {sum(1 for v in got.values() if len(v) > 2 and v[2] is not None)}) ; pages ESPN lues : {esp}")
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


def players(con, now: datetime) -> list[str]:
    """Paris joueurs réglés (60 derniers jours) : gagnés contre prévus, rendement à mise égale, par tranche de cote et selon
    qu'ils étaient dans le Top de Stats (totaux seulement, aucun nom)."""
    if "c_joueurs" not in _tables(con):
        return ["pas de paris joueurs"]
    rows = db.rows(con, "SELECT * FROM c_joueurs WHERE result IS NOT NULL AND start >= ?", ((now - timedelta(days=60)).isoformat(),))
    shown = set()
    if "c_top" in _tables(con):
        shown = {(r["event"], r["market"], r["outcome"]) for r in db.rows(con, "SELECT event, market, outcome FROM c_top WHERE of = 'player'")}

    def line(name, L):
        if not L:
            return f"{name} : 0"
        ret = sum((r["odds"] - 1) if r["result"] == 1 else 0 if r["result"] == 0.5 else -1 for r in L)
        return (f"{name} : {len(L)} paris, gagnés {sum(r['result'] == 1 for r in L)}, prévus {sum(r['prob'] for r in L):.1f} "
                f"(stats {sum(r['p_stats'] or 0 for r in L):.1f}, cotes {sum(r['p_cotes'] or 0 for r in L):.1f}, "
                f"1/cote {sum(1 / r['odds'] for r in L):.1f}), rendement {ret / len(L) * 100:+.1f} %, "
                f"cote moyenne {sum(r['odds'] for r in L) / len(L):.2f}")
    pos = [r for r in rows if r["value"] > 0]
    out = [line("tous (y compris trop chers)", rows), line("avantage annoncé", pos),
           line("dans le Top de Stats", [r for r in rows if (r["event"], r["market"], r["outcome"]) in shown])]
    for lo, hi in ((1, 2), (2, 3), (3, 4.5), (4.5, 6.5), (6.5, 99)):
        out.append(line(f"tous, cote {lo} à {hi}", [r for r in rows if lo <= r["odds"] < hi]))
    for k in sorted({str(r["market"]) for r in rows}):
        out.append(line(f"tous, marché {k}", [r for r in rows if r["market"] == k]))
    for lo, hi in ((1, 2), (2, 3), (3, 4.5), (4.5, 6.5), (6.5, 99)):
        out.append(line(f"avantage annoncé, cote {lo} à {hi}", [r for r in pos if lo <= r["odds"] < hi]))
    for k in sorted({str(r["market"]) for r in rows}):
        out.append(line(f"marché {k}", [r for r in pos if r["market"] == k]))
    # ce qu'aurait laissé passer dans Stats la règle actuelle (chances recalées, avantage prudent suffisant, cote 5 au plus)
    from valuebet import joueurs as J, stats_picks as S
    cal = J.calibration(con, now)

    def passes(r):
        c = cal.get(r["market"])
        if not c or not r["p_stats"] or not r["p_cotes"] or r["odds"] > S.PLAYER_MAX_ODDS:
            return False
        own, pm = min(0.97, r["p_stats"] * c["stats"]), r["p_cotes"] / 0.82 * c["keep"]
        w = J.W_STATS.get(r["src"], 0.25)
        pr = J._sig(w * J._logit(own) + (1 - w) * J._logit(pm))
        low = J._sig(J._logit(pr) - J.SIGMA.get(r["src"], 0.22) - min(0.2, 0.25 * abs(J._logit(own) - J._logit(pm))))
        return low * r["odds"] - 1 >= S.need(r["odds"])
    out.append(f"recalage actuel : {cal}")
    out.append(line("retenus par la règle actuelle (sur les paris passés)", [r for r in rows if passes(r)]))
    for k in sorted({str(r["src"]) for r in rows}):
        out.append(line(f"source {k}", [r for r in pos if r["src"] == k]))
    return out


def coverage_gaps(con, now: datetime) -> list[str]:
    """Compétitions importantes : matchs annoncés par ESPN dans les 30 h et absents de ValueBet (devrait être vide)."""
    from valuebet import couverture
    gaps = couverture.check(con, now, force=True)
    return [f"{lg} : {g}" for lg, g in gaps.items()] or ["aucune : toutes les compétitions importantes sont couvertes"]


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
    from valuebet import prix
    top, liste = prix.daily(con, om_events, om_quotes, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS), om_imps, pl, now)
    best = sorted((v["best"] for v in liste["info"].values() if v["best"]), reverse=True)
    demain = {k: e for k, e in om_events.items() if e["start"] < now + timedelta(hours=40)}
    proches_, vus = prix.candidates(om_quotes, demain, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS), om_imps, now)
    essai = prix.choose(proches_, [], stat_mps, 99)
    kept_ = prix.stats_track.frozen(con, prix._local(now).date().isoformat())
    for hrs in (12, 36):
        ev_ = {k: e for k, e in om_events.items() if now + timedelta(hours=hrs - 24 if hrs > 12 else 0) <= e["start"] < now + timedelta(hours=hrs)}
        for fl in (0.95, 0.94, 0.93, 0.92, 0.91, 0.90, 0.88, 0.85):
            cs, _ = prix.candidates(om_quotes, ev_, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS), om_imps, now, floor=fl)
            for pm in (2, 3):
                prix.PER_MATCH = pm
                c25 = prix.choose(cs, [], stat_mps, 25)
                print(f"SONDE {hrs}h {len(ev_)} matchs seuil {fl} max/match {pm} : {len(cs)} paris, {len(c25)} retenus, moyenne {sum(c['ret'] for c in c25) / max(1, len(c25)):.4f}, moyenne des 15 premiers {sum(c['ret'] for c in c25[:15]) / max(1, len(c25[:15])):.4f}, le 15e {c25[14]['ret'] if len(c25) > 14 else None}, dernier {c25[-1]['ret'] if c25 else None}")
    prix.PER_MATCH = 3
    play = [b for b in res["play"] if b.stake_pct >= cloud.PLAY_MIN_STAKE]
    tries, _ = cloud.tries(con, [dict(c, of="team") for c in sp if not c.get("wild")], {(b.event, b.label) for b in play}, now)
    from valuebet import combines
    import time
    t0 = time.time()
    cb = combines.daily(om_events, om_quotes, stat_mps, om_tracker.Applier(db.kv_get(con, "om_learn"), om.PRIOR_WEIGHTS),
                        om_imps, all_mps, now)
    combos, mm, info = cb["combines"], cb["mymatch"], cb["combines_info"]
    combo_lines = [f"combinés ({time.time() - t0:.1f} s) : {len(combos)} ; horizon {info}",
                   *(f"  {c['book']} : {len(c['legs'])} sélections sur {len({l['event'] for l in c['legs']})} matchs, cote {c['odds']}, chance {c['prob']:.2f}, "
                     f"avantage prudent {c['value_low']:+.2f}, mise {c['stake_pct']:.4f}, cotes vieilles de {[_age(now, l['fetched_at']) for l in c['legs']]}, "
                     f"aussi chez {[a['book'] for a in c['also']]}{' (grosse cote)' if c['big'] else ''}" for c in combos),
                   f"My Match : {len(mm)}, dont {sum(1 for x in mm if x.get('from_price'))} faits avec des paris bien payés, "
                   f"{sum(1 for x in mm if x.get('offer'))} vendus par un bookmaker",
                   *(f"  {x.get('book', '-')} : {len(x['legs']) if x.get('legs') else 2} paris, types {[l['market'] for l in x.get('legs') or []]}, chance {x['prob']:.2f}, "
                     f"cote juste {x['fair']}, à jouer dès {x['min_odds']}, cotes séparées {x.get('singles')}, lien {x['lift']}" for x in mm)]
    return [f"jour de match {jour} : {len(day_events)} matchs {dict(Counter(e['league'] for e in day_events.values()))}",
            f"Stats, liste figée : {len(top)} paris {dict(Counter(c['added'] for c in top))}, dont {sum(c['solid'] for c in top)} au-dessus du juste prix, "
            f"sur {len({c['event'] for c in top})} matchs ; ouverte {liste['ouverte']} à {liste['heure']}, matchs restants {liste['matchs']}, meilleurs retours {best[:6]}",
            f"Stats, bilan de la liste figée : {prix.bilan(con)}",
            f"Stats, bilan des plus intéressants (juste sous le seuil) : {prix.bilan(con, ('proche',))}",
            f"Stats, essai sur les 40 prochaines heures : {len(demain)} matchs, référence {dict(Counter(v['ref'] for v in vus.values()))}, "
            f"{len(proches_)} paris au bon prix, {len(essai)} retenus, types {dict(Counter(c['type'].split(' · ')[0] for c in essai))}, "
            f"références {dict(Counter(c['ref'] for c in essai))}, retours {[c['ret'] for c in essai]}, cotes {[c['odds'] for c in essai]}",
            f"joueurs : {dict(Counter(p['verdict'] for p in pl))}",
            f"À jouer : {len(play)} | À tenter : {len(tries)} | cotes boostées en cours : {len(res.get('boosts') or [])}", *combo_lines]


def report(con, now: datetime) -> list[str]:
    lines = []
    for title, part in (("Sources de cotes", sources), ("Bourse (juste prix en direct)", exchange), ("Matchs couverts", coverage), ("Paris passés", pending), ("Notifications", notifications), ("Rendement réel des paris Stats", calibration),
                        ("Paris joueurs réglés", players),
                        ("Compétitions importantes mal couvertes", coverage_gaps),
                        ("Paris du jour", today)):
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
