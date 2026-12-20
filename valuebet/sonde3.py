"""Sonde 3 (branche de travail) : la bourse Smarkets contre Pinnacle et contre les cotes françaises, sur la base en ligne."""
import math, time, statistics as st
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
import requests
from valuebet import cloud, coffre, db, implied, reference, board_engine
from valuebet.boards import Quote
from valuebet.reference import Reference, canon, _hours
from valuebet.sources import smarkets as S

coffre.restore(Path("live"))
con = db.connect("live/state.db")
now = cloud.utcnow()
idx = cloud.load_index(con)
H = 96
ev = {k: e for k, e in idx.events.items() if now + timedelta(minutes=5) < e["start"] < now + timedelta(hours=H)}
quotes = [Quote(*(r[c] for c in ("event", "book", "market", "period", "line", "outcome", "label", "odds", "fetched_at")))
          for r in db.rows(con, "SELECT * FROM c_quotes") if r["event"] in ev]
ses = requests.Session()
n_calls = [0]
_g = ses.get
def counted(*a, **k):
    n_calls[0] += 1
    return _g(*a, **k)
ses.get = counted
t0 = time.time()
found = S.events(now, H, ses)
print(f"== 1 matchs Smarkets {len(found)} en {time.time() - t0:.1f} s, {n_calls[0]} appels ; matchs ValueBet {len(ev)}")
pairs = S.pair(found, ev)
tot, ok = Counter(e["league"] for e in ev.values()), Counter(ev[k]["league"] for k in pairs)
print("   trouvés par compétition", {k: f"{ok[k]}/{v}" for k, v in sorted(tot.items())})
used = {x["id"] for x in pairs.values()}
print("   slugs Smarkets non utilisés", dict(Counter(x["slug"].split("/")[3] if x["slug"].count("/") > 3 else "?" for x in found if x["id"] not in used).most_common(25)))
miss = [e for k, e in ev.items() if k not in pairs]
print("   sans Smarkets", [(e["league"][7:], e["home"], e["away"], str(e["start"])[5:16]) for e in miss][:25])
t1, c1 = time.time(), n_calls[0]
maps = {}
for eid, x in pairs.items():
    try:
        maps[eid] = S.book_map(x["id"], ses)
    except Exception as e:
        print("   carte", type(e).__name__)
print(f"== 2 cartes : {len(maps)} en {time.time() - t1:.1f} s, {n_calls[0] - c1} appels, marchés suivis par match {st.median(len(m) for m in maps.values()) if maps else 0}")
t2, c2 = time.time(), n_calls[0]
allm = [m for mp in maps.values() for m in mp]
Q = {}
try:
    Q = S.books(allm, ses)
except Exception as e:
    print("   carnets", type(e).__name__)
at = cloud.utcnow().isoformat()
ex = {eid: {"at": at, "p": S.chances(m, Q)} for eid, m in maps.items()}
ex = {k: v for k, v in ex.items() if v["p"]}
print(f"== 3 carnets : {len(allm)} marchés en {time.time() - t2:.1f} s, {n_calls[0] - c2} appels ; matchs avec prix {len(ex)}")
sp, nsel = defaultdict(list), Counter()
for x in ex.values():
    for k, (p, w) in x["p"].items():
        sp[(k[0], k[1])].append(w)
print("   écart achat/vente médian par type (points) :", {f"{a}|{b[:2]}": (round(st.median(v) * 100, 1), len(v)) for (a, b), v in sorted(sp.items(), key=lambda kv: -len(kv[1]))})
main = [x["p"][("MATCH_RESULT", "FULL_TIME", "", "HOME")][1] for x in ex.values() if ("MATCH_RESULT", "FULL_TIME", "", "HOME") in x["p"]]
print("   écart 1N2 par compétition", {lg[7:]: round(100 * st.median([ex[k]["p"][("MATCH_RESULT", "FULL_TIME", "", "HOME")][1] for k in ex if ev[k]["league"] == lg and ("MATCH_RESULT", "FULL_TIME", "", "HOME") in ex[k]["p"]] or [0]), 1) for lg in sorted({ev[k]["league"] for k in ex})})
# ---- contre Pinnacle
R = Reference(quotes, ex)
gap = defaultdict(list); ages = []
for eid in ex:
    for k, p in R.pin.get(eid, {}).items():
        h = _hours(at, R.pin_at[(eid, k)])
        hit = ex[eid]["p"].get(k)
        if hit:
            gap[(k[0], "récent" if h <= 2 else "2-8 h" if h <= 8 else "vieux")].append((hit[0] - p, hit[1]))
            ages.append(h)
print("== 4 bourse moins Pinnacle (points) : type, âge de Pinnacle : biais, écart moyen absolu, n ; puis seulement écart achat/vente <= 3 points")
for k, v in sorted(gap.items()):
    t = [d for d, w in v if w <= .03]
    print("  ", k, round(100 * st.mean(d for d, _ in v), 2), round(100 * st.mean(abs(d) for d, _ in v), 2), len(v), "| serrés", round(100 * st.mean(abs(d) for d in t), 2) if t else None, len(t))
# ---- loi des scores sur la bourse
t3 = time.time()
fits = {e: R.fit("bourse", e) for e in ex}
good = [f for f in fits.values() if f]
print(f"== 5 lois des scores sur la bourse : {len(good)}/{len(ex)} en {time.time() - t3:.1f} s, erreur médiane {st.median([f.fit_error for f in good]) if good else None}, cibles médianes {st.median([f.n_targets for f in good]) if good else None}")
d = defaultdict(list)
for e, f in fits.items():
    if not f:
        continue
    r = {a: v[0] for a, v in ex[e]["p"].items() if a[0] == "MATCH_RESULT"}
    for k, (p, w) in ex[e]["p"].items():
        q = implied.derived(f, r, *k)
        if q is not None:
            d[(k[0], k[1], w <= .03)].append((q - p, w))
for k, v in sorted(d.items(), key=lambda kv: str(kv[0])):
    print("  ", k, "loi - carnet : biais", round(100 * st.mean(x for x, _ in v), 2), "absolu", round(100 * st.mean(abs(x) for x, _ in v), 2), "écart a/v moyen", round(100 * st.mean(w for _, w in v), 2), len(v))
# ---- les cotes françaises
fr = [q for q in quotes if q.book in ("betclic", "winamax", "unibet-fr")]
print("== 6 âge des cotes françaises (h) :", {b: (round(st.median([_hours(at, q.fetched_at) for q in fr if q.book == b] or [99]), 1), sum(q.book == b for q in fr)) for b in ("betclic", "winamax", "unibet-fr")})
ret = defaultdict(list); best = defaultdict(list); src = Counter()
t4 = time.time()
from valuebet.boards import PLAYER_MARKETS
for q in fr:
    if q.market in PLAYER_MARKETS or q.event not in ex or not 1.2 <= q.odds <= 6:
        continue
    r = R.look(q.sel, q.fetched_at)
    if not r:
        continue
    h = _hours(at, q.fetched_at)
    src[r.src] += 1
    if h <= 2:
        ret[(q.book, canon(*q.sel[1:])[0], q.period[:2])].append((q.odds * r.p, q.odds * r.low, r.err, r.src))
        best[(q.event, canon(*q.sel[1:]))].append((q.odds * r.p, q.odds * r.low, q.odds, q.book, r))
print(f"   {time.time() - t4:.1f} s ; sources {dict(src)} ; cotes de moins de 2 h {sum(map(len, ret.values()))}")
for k, v in sorted(ret.items(), key=lambda kv: -st.mean(x[0] for x in kv[1])):
    if len(v) >= 12:
        print("  ", k, "retour moyen", round(st.mean(x[0] for x in v), 3), "imprécision", round(st.mean(x[2] for x in v), 4), "n", len(v), ">=0.97", sum(x[0] >= .97 for x in v), ">=1", sum(x[0] >= 1 for x in v), "prudent >=0.97", sum(x[1] >= .97 for x in v), ">=1", sum(x[1] >= 1 for x in v))
B = [max(v, key=lambda x: x[0]) for v in best.values()]
print("== 7 meilleure cote par pari :", len(B), "paris ; >=0.97", sum(b[0] >= .97 for b in B), ">=1", sum(b[0] >= 1 for b in B), ">=1.05", sum(b[0] >= 1.05 for b in B), "; prudent >=0.97", sum(b[1] >= .97 for b in B), ">=1", sum(b[1] >= 1 for b in B))
top = sorted(((k, max(v, key=lambda x: x[0])) for k, v in best.items()), key=lambda kv: -kv[1][0])[:40]
for (e, k), b in top:
    print("  ", ev[e]["league"][7:], k, b[3], b[2], "retour", round(b[0], 3), "prudent", round(b[1], 3), "chance", round(b[4].p, 3), "±", round(b[4].err, 4), b[4].src, "direct" if b[4].direct else "loi", "pin", b[4].pinnacle, "bourse", b[4].bourse)
print("appels", n_calls[0], "durée totale", round(time.time() - t0, 1))
