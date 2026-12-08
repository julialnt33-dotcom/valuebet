import sys, json, base64, gzip; sys.path.insert(0, ".")
from pathlib import Path
from valuebet import cloud, push
cloud.notify = lambda *a, **k: False          # essai : aucune notification
push.collect = lambda *a, **k: 0
st = cloud.run(Path("live"))
print("R", json.dumps({k: st.get(k) for k in ("cotes boostées", "relevés directs", "durée (s)")}, ensure_ascii=False), json.dumps(st["étapes"], ensure_ascii=False, default=str)[:900])
d = json.loads(Path("live/data.json").read_text())
for b in d["boosts"]: print("B", b["verdict"], b["book_name"], b["odds"], b["old"], b["max"], b["prob"], b["value"], b["stake_pct"], "|", b["title"], ":", b["text"], "|", b["why"], b.get("others"))
keep = {k: d[k] for k in ("boosts", "boosts_bilan")}
z = base64.b64encode(gzip.compress(json.dumps(keep, ensure_ascii=False).encode())).decode()
for i in range(0, len(z), 3000): print("Z", z[i:i + 3000])
