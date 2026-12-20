"""Sonde 5 (branche de travail) : où les bookmakers français paient-ils le mieux ? Combinés, freebets. Totaux seulement."""
import math, statistics as st, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np, requests
from valuebet import cloud, coffre, db, implied
from valuebet.boards import PLAYER_MARKETS
from valuebet.learning import UNSETTLEABLE
from valuebet.oddsmaker.tracker import group
from valuebet.reference import canon
from valuebet.sources import smarkets as S
from valuebet.stats_track import paris_day

coffre.restore(Path("live"))
con = db.connect("live/state.db")
now = cloud.utcnow()
ev = {r["id"]: r for r in db.rows(con, "SELECT * FROM c_events")}
O, pin = defaultdict(dict), defaultdict(dict)
for r in db.rows(con, "SELECT * FROM c_open"):
    if r["event"] not in ev:
        continue
    if r["book"] == "pin":
        pin[r["event"]][canon(r["market"], r["period"], r["line"], r["outcome"])] = r["p"]
    elif r["book"] != "ps3838":
        O[(r["event"], *canon(r["market"], r["period"], r["line"], r["outcome"]))][r["book"]] = (r["odds"], r["at"])
print("== 0", len(O), "paris,", len({k[0] for k in O}), "matchs,", len(pin), "avec Pinnacle d'ouverture, du", min(paris_day(e["start"]) for e in ev.values()), "au", max(paris_day(e["start"]) for e in ev.values()))
t0 = time.time()
fits = {e: implied.fit(p) for e, p in pin.items()}
print("lois", sum(f is not None for f in fits.values()), "/", len(fits), round(time.time() - t0, 1), "s")
pin_at = {}
for r in db.rows(con, "SELECT event, MIN(at) a, MAX(at) b FROM c_open WHERE book='pin' GROUP BY event"):
    pin_at[r["event"]] = r["a"]
rows = []
for (e, *k), b in O.items():
    k = tuple(k)
    if e not in pin or k[0] in PLAYER_MARKETS or k[0] in UNSETTLEABLE:
        continue
    p = pin[e].get(k)
    direct = p is not None
    if p is None:
        p = implied.derived(fits[e], pin[e], *k)
    if not p or not 0.005 < p < 0.995:
        continue
    for bk, (o, at) in b.items():
        gap = abs((datetime.fromisoformat(at) - datetime.fromisoformat(pin_at[e])).total_seconds()) / 3600
        if gap <= 2 and o * p < 1.15:
            rows.append((e, k, bk, o, p, direct))
print("== 1 cotes d'ouverture comparées :", len(rows))


def show(title, key, minn=150):
    g = defaultdict(list)
    for r in rows:
        if 1.2 <= r[3] <= 8:
            g[key(r)].append(r[3] * r[4])
    print("--", title)
    for k, v in sorted(g.items(), key=lambda kv: -st.mean(kv[1])):
        if len(v) >= minn:
            print(f"   {k} : retour moyen {st.mean(v):.3f}, n {len(v)}, >=0.95 {100 * np.mean(np.array(v) >= .95):.1f} %, >=0.97 {100 * np.mean(np.array(v) >= .97):.1f} %, >=1 {100 * np.mean(np.array(v) >= 1):.2f} %")


band = lambda o: "1,2-1,5" if o < 1.5 else "1,5-2" if o < 2 else "2-3" if o < 3 else "3-5" if o < 5 else "5-8"
show("bookmaker", lambda r: r[2])
show("type", lambda r: group(r[1][0], r[1][1]))
show("bookmaker et type", lambda r: (r[2], group(r[1][0], r[1][1])))
show("cote", lambda r: band(r[3]))
show("marché (prix direct)", lambda r: (r[1][0], r[1][1][:2]) if r[5] else "dérivé", 100)
show("compétition", lambda r: ev[r[0]]["league"][7:], 300)
show("1N2 par issue et cote", lambda r: (r[2], r[1][3], band(r[3])) if r[1][0] == "MATCH_RESULT" and r[1][1] == "FULL_TIME" else "autre", 40)

print("== 2 meilleur prix des 3 par pari, puis meilleur pari par match (cote 1,2 à 4)")
bm = defaultdict(list)
for e, k, bk, o, p, d in rows:
    if 1.2 <= o <= 4:
        bm[(e, k)].append((o * p, o, bk))
B = {x: max(v) for x, v in bm.items()}
per = defaultdict(list)
for (e, k), v in B.items():
    per[e].append(v[0])
top = [max(v) for v in per.values()]
print(f"   {len(B)} paris, retour moyen au meilleur prix {st.mean(v[0] for v in B.values()):.3f}, >=0.97 {sum(v[0] >= .97 for v in B.values())}, >=1 {sum(v[0] >= 1 for v in B.values())} ; meilleur pari par match : médiane {st.median(top):.3f}, >=0.97 {sum(t >= .97 for t in top)}/{len(top)}, >=1 {sum(t >= 1 for t in top)}")
days = defaultdict(lambda: defaultdict(list))
for e, k, bk, o, p, d in rows:
    days[paris_day(ev[e]["start"])][bk].append((o * p, o, p, e))
print("== 3 combinés par jour et bookmaker : produit des retours des meilleures sélections (matchs différents, cote 1,3 à 4)")
C = {2: [], 3: [], 4: []}
for d, bks in sorted(days.items()):
    line = []
    for bk, L in bks.items():
        sel, seen = [], set()
        for x in sorted(L, key=lambda x: -x[0]):
            if x[3] not in seen and 1.3 <= x[1] <= 4 and x[0] < 1.1:
                seen.add(x[3]); sel.append(x)
            if len(sel) == 4:
                break
        for n in C:
            if len(sel) >= n:
                C[n].append((math.prod(x[0] for x in sel[:n]), math.prod(x[1] for x in sel[:n]), d))
        if len(sel) >= 2:
            line.append(f"{bk} {math.prod(x[0] for x in sel[:2]):.3f}" + (f"/{math.prod(x[0] for x in sel[:3]):.3f}" if len(sel) > 2 else ""))
    print("  ", d, "matchs", len({x[3] for L in bks.values() for x in L}), ";", " ; ".join(line))
for n, v in C.items():
    if v:
        best = defaultdict(float)
        for r, o, d in v:
            best[d] = max(best[d], r)
        print(f"   {n} sélections : médiane {st.median(x[0] for x in v):.3f}, meilleur du jour médian {st.median(best.values()):.3f}, jours >=0.95 {sum(b >= .95 for b in best.values())}/{len(best)}, >=0.9 {sum(b >= .9 for b in best.values())}, cote médiane {st.median(x[1] for x in v):.2f}")
print("== 4 freebet (mise non rendue) : part récupérée en moyenne = (cote - 1) x chance")
for lo, hi in ((1.5, 2), (2, 3), (3, 4), (4, 6), (6, 9), (9, 15)):
    v = [((o - 1) * p, bk, ev[e]["start"][:10]) for e, k, bk, o, p, d in rows if lo <= o < hi]
    best = defaultdict(float)
    for x, bk, d in v:
        best[(bk, d)] = max(best[(bk, d)], x)
    if v:
        print(f"   cote {lo}-{hi} : moyenne {st.mean(x[0] for x in v):.2f}, meilleur du jour par bookmaker médian {st.median(best.values()):.2f}, n {len(v)}")
print("== 5 bourse : compétitions à 7 jours et taille des paquets")
ses = requests.Session()
t = time.time()
F = S.events(now, 168, ses)
idx = cloud.load_index(con)
near = {k: e for k, e in idx.events.items() if now < e["start"] < now + timedelta(hours=168)}
P = S.pair(F, near)
tot, ok = Counter(e["league"] for e in near.values()), Counter(near[k]["league"] for k in P)
print(f"   {len(F)} matchs en {time.time() - t:.1f} s ; rapprochés", {k[7:]: f"{ok[k]}/{v}" for k, v in sorted(tot.items())})
print("   sans bourse", [(e["league"][7:], e["home"], e["away"], str(e["start"])[5:16]) for k, e in near.items() if k not in P][:30])
big = Counter("/".join(x["slug"].split("/")[3:4]) for x in F)
print("   slugs", dict(big.most_common(70)))
m = []
for x in list(P.values())[:6]:
    m += list(S.book_map(x["id"], ses))
    time.sleep(.2)
for n in (80, 120, 160, 200, 300):
    if len(m) >= n:
        t = time.time()
        r = ses.get(S.BASE + f"/markets/{','.join(m[:n])}/quotes/", headers=S.UA, timeout=30)
        print(f"   paquet de {n} : code {r.status_code}, {time.time() - t:.2f} s, issues {len(r.json()) if r.ok else None}", {k: v for k, v in r.headers.items() if "limit" in k.lower() or "retry" in k.lower()})
        time.sleep(.5)
