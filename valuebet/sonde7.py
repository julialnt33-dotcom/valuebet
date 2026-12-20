"""Sonde 7 (branche de travail) : un passage complet du nouveau code sur la copie en ligne. Aucun quota, aucune notification, rien de publié."""
import json, os, time
from collections import Counter
from pathlib import Path
from valuebet import cloud, coffre, db, prix, push

out = Path("live")
coffre.restore(out)
for k in ("PULSESCORE_KEY", "ODDS_API_KEY", "NTFY_URL", "APIFY_TOKEN"):      # pas de quota consommé par cet essai
    os.environ.pop(k, None)
cloud.notify = lambda *a, **k: False
push.send = lambda *a, **k: 0
con = db.connect(str(out / "state.db")); con.execute("DELETE FROM c_subs"); con.commit(); con.close()
print("taille", round((out / "state.db").stat().st_size / 1e6, 1), "Mo")
for i in range(3):
    t = time.time()
    st = cloud.run(out)
    print(f"== passage {i + 1} : {time.time() - t:.0f} s, durée annoncée {st.get('durée (s)')}")
    e = st["étapes"]
    for k in ("bourse", "matchs hors championnat écartés", "Unibet complet", "relevés directs", "prix de clôture gardés", "liste du jour", "combinés", "My Match", "à tenter", "relevés"):
        print("  ", k, ":", str(e.get(k))[:400])
    print("   erreurs", {k: str(v)[:120] for k, v in e.items() if "erreur" in str(v).lower()}, "directs", st.get("relevés directs"))
d = json.loads((out / "data.json").read_text())
con = db.connect(str(out / "state.db"))
now = cloud.utcnow()
from datetime import timedelta
E = db.rows(con, "SELECT * FROM c_events WHERE start > ? AND start < ?", (now.isoformat(), (now + timedelta(days=7)).isoformat()))
B = {r["event"] for r in db.rows(con, "SELECT event FROM c_bourse WHERE p IS NOT NULL")}
print("== couverture 7 jours", {k[7:]: f"{sum(e['id'] in B for e in E if e['league'] == k)}/{n}" for k, n in Counter(e["league"] for e in E).items()})
print("   sans bourse", [(e["league"][7:], e["home"], e["away"], e["start"][5:16]) for e in E if e["id"] not in B][:25])
con.close()
print("taille données", round(len((out / "data.json").read_text()) / 1e6, 2), "Mo ; base", round((out / "state.db").stat().st_size / 1e6, 1), "Mo")
print("== combinés", len(d["combines"]), d["combines_info"])
for c in d["combines"]:
    print("  ", c["book"], len(c["legs"]), "cote", c["odds"], "retour", c["ret"], "min", c["min_odds"], "mise", c["stake_pct"], "plaisir", c["fun"], "grosse", c["big"], [(l["market"], l["period"][:2], l["line"], l["outcome"], l["odds"], l["ret"], l["ref"], l["fetched_at"][11:16]) for l in c["legs"]])
print("== My Match", [(m["book"] if m.get("book") else "-", m.get("from_price"), m["prob"], m["fair"], m["min_odds"]) for m in d["mymatch"]])
print("== freebets", [(f["book"], f["market"], f["outcome"], f["odds"], f["prob"], f["free"], f["ref"]) for f in d["freebets"]])
print("== à jouer", len(d["play"]), "à tenter", len(d["tenter"]), "liste", len(d["top"]), d["liste"], "bilan", d["liste_bilan"])
print("== matchs", [(m["league"][7:], m["ref"], m["best"], m["n"]) for m in d["stats_matchs"]])
print("== boosts", Counter(b["verdict"] for b in d["boosts"]), Counter(b.get("source") for b in d["boosts"]))
P = d["passes"]
c = lambda L: (len(L), sum(x.get("c") is not None for x in L), round(100 * sum(x["c"] for x in L if x.get("c") is not None) / max(1, sum(x.get("c") is not None for x in L)), 1))
print("== prix de clôture", {t: c([x for x in P if x["t"] == t]) for t in ("play", "tenter", "stats")}, "combinés", c(d["passes_combines"]))
t = time.time()
print("== veille d'avant-match", cloud.quick_market(out), round(time.time() - t, 1), "s")
