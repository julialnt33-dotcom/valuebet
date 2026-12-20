"""Sonde 11 (branche de travail) : bilan de santé de la nouvelle version, puis veille d'avant-match forcée. Rien de publié ni notifié."""
import json, os, time
from datetime import timedelta
from pathlib import Path
from valuebet import bourse, cloud, coffre, db, push, sante
out = Path("live")
coffre.restore(out)
for k in ("PULSESCORE_KEY", "ODDS_API_KEY", "NTFY_URL", "APIFY_TOKEN"):
    os.environ.pop(k, None)
cloud.notify = lambda *a, **k: False
push.send = lambda *a, **k: 0
con = db.connect(str(out / "state.db")); con.execute("DELETE FROM c_subs"); con.commit(); con.close()
t = time.time(); st = cloud.run(out); print("passage", round(time.time() - t), "s", st["étapes"].get("bourse"), st["étapes"].get("Unibet complet"))
con = db.connect(str(out / "state.db")); now = cloud.utcnow()
print("\n".join(sante.exchange(con, now) + sante.today(con, now)))
con.close()
# veille d'avant-match : on fait comme si la bourse avait bougé de 4 points depuis la dernière lecture, pour les matchs à moins de 30 h
cloud.QUICK_MIN = 30 * 60
con = db.connect(str(out / "state.db"))
old = lambda h: (now - timedelta(hours=h)).isoformat()
rows = db.rows(con, "SELECT event, h, d, a, g FROM c_bourse_h GROUP BY event HAVING at = MAX(at)")
con.execute("DELETE FROM c_bourse_h")
con.executemany("INSERT INTO c_bourse_h VALUES(?,?,?,?,?,?)", [(r["event"], old(3), r["h"] + 0.04, r["d"], r["a"], r["g"]) for r in rows])
con.execute("UPDATE c_quotes SET fetched_at=? WHERE book IN ('unibet-fr', 'winamax')", (old(2),))
con.execute("DELETE FROM kv WHERE key LIKE 'ub_full:%'"); n = len(rows); con.commit(); con.close()
t = time.time()
import logging; logging.basicConfig(level=logging.INFO, format="%(message)s")
print("== veille forcée", n, "lignes ;", cloud.quick_market(out), round(time.time() - t, 1), "s")
con = db.connect(str(out / "state.db"))
print("cotes Unibet relues", con.execute("SELECT COUNT(*) FROM c_quotes WHERE book='unibet-fr' AND fetched_at > ?", (now.isoformat(),)).fetchone()[0], "matchs", con.execute("SELECT COUNT(DISTINCT event) FROM c_quotes WHERE book='unibet-fr' AND fetched_at > ?", (now.isoformat(),)).fetchone()[0])
