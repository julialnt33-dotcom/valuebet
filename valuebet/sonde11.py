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
print("\n".join(sante.report(con, now)))
con.close()
# veille d'avant-match : on fait comme si la bourse avait bougé de 4 points depuis la dernière lecture, pour les matchs à moins de 30 h
cloud.QUICK_MIN = 30 * 60
con = db.connect(str(out / "state.db"))
n = con.execute("UPDATE c_bourse_h SET h = h + 0.04").rowcount
con.execute("DELETE FROM kv WHERE key LIKE 'ub_full:%'"); con.commit(); con.close()
t = time.time()
import logging; logging.basicConfig(level=logging.INFO, format="%(message)s")
print("== veille forcée", n, "lignes ;", cloud.quick_market(out), round(time.time() - t, 1), "s")
