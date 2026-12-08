"""Essai réel sur une copie : totaux seulement, rien de privé n'est affiché, rien n'est publié ni notifié."""
import json, os, sqlite3, sys, time
from collections import Counter
from pathlib import Path
step = sys.argv[1]
if step == "cles":
    import requests
    from valuebet import cloud, coffre, sauvegarde, db
    print("sauvegarde :", sum(sauvegarde.check(Path("live/state.enc")).values()), "lignes lisibles")
    print("rangement :", sauvegarde.store(Path("live/state.enc"), Path("copies"), __import__("datetime").date.today()))
    coffre.restore(Path("live"))
    con = sqlite3.connect("live/state.db"); con.execute("DELETE FROM c_subs"); con.commit(); con.close()      # aucun appareil dans la copie
    sys.exit()
    con = db.connect(":memory:")
    ps = cloud.PS(con, os.environ["PULSESCORE_KEY"])
    for book, names in cloud.LEAGUE_NAMES["soccer_uefa_europa_league"].items():
        try:
            ev = ps.events(book, names[0]); print("Europa", book, len(ev), "matchs", sum(len(e.get("markets") or []) for e in ev), "marchés")
        except Exception as e:
            print("Europa", book, type(e).__name__, getattr(getattr(e, "response", None), "status_code", ""))
    r = requests.get("https://api.the-odds-api.com/v4/sports/soccer_uefa_europa_league/events", params={"apiKey": os.environ["ODDS_API_KEY"]}, timeout=30)
    print("The Odds API Europa", r.status_code, len(r.json()) if r.ok else "", min((e["commence_time"] for e in r.json()), default="") if r.ok else "")
elif step == "sites":
    from valuebet.sources import direct
    try:
        L = direct.unibet("soccer_uefa_europa_league"); print("Unibet Europa :", len(L), "matchs")
    except Exception as e:
        print("Unibet Europa :", type(e).__name__, str(e)[:80])
    import requests
    for c in ("PL", "CL", "EL"):
        r = requests.get(f"https://api.football-data.org/v4/competitions/{c}/scorers?limit=500", headers={"X-Auth-Token": os.environ["FOOTBALL_DATA_KEY"].strip()}, timeout=40)
        print("football-data", c, r.status_code, len(r.json().get("scorers", [])) if r.ok else ""); time.sleep(7)
else:
    from valuebet import cloud, boosts, veille
    v = veille.Veille()
    live = {}
    for _ in range(12):
        v.look(); v.win.wait(5)
    live = v.fresh()
    print("veille état :", v.status())
    print("veille :", {k: len(x) for k, x in live.items()}, "avec ancienne cote :", {k: sum(bool(b.get("old")) for b in x) for k, x in live.items()})
    out = Path("live"); (out / "data.json").unlink(missing_ok=True)
    cloud.run(out, live)
    d = json.loads((out / "data.json").read_text())
    print("boosts :", Counter((b["book_name"], b["verdict"], b.get("source") or b.get("why")) for b in d["boosts"]).most_common())
    old = [b for b in d["boosts"] if b.get("source") == boosts.OLD]
    print("jugés sur l'ancienne cote : hausse médiane", sorted(round(b["odds"] / b["old"], 2) for b in old), "avantage", sorted(round(b["value"], 2) for b in old))
    print("familles :", {k: len(v) for k, v in d["boosts_detail"].items()}); print("résultats :", sum(map(len, d["resultats"]["paris"].values())), "paris,", len(d["resultats"]["boosts"]), "boosts")
    print("joueurs :", len(d["joueurs"]), "à jouer :", len(d["play"]), "stats :", len(d["statpicks"]), "proches :", len((d["proches"] or {}).get("liste", [])), "taille", (out / "data.json").stat().st_size)
    print("joueurs status", {k: v for k, v in (d["status"].get("joueurs") or {}).items()})
    con = sqlite3.connect(out / "state.db"); print("apprentissage ancienne cote :", {b: boosts.old_keep(cloud.db.connect(str(out / "state.db")), b) for b in ("winamax", "unibet-fr")})
    t = time.time(); ch = cloud.quick_boosts(out, live); print("passage rapide", round(time.time() - t, 2), "s", ch); v.close()
