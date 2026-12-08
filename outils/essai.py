import sys, os; sys.path.insert(0, ".")
from valuebet import cloud, db
from valuebet.sources import direct
t = os.environ.get("APIFY_TOKEN", "")
print("R clé présente :", bool(t), "| espaces parasites :", t != t.strip())
con = db.connect("live/state.db"); con.executescript(cloud.SCHEMA); idx = cloud.load_index(con)
for b, n, last in con.execute("SELECT book, COUNT(*), MAX(fetched_at) FROM c_quotes GROUP BY book").fetchall(): print("R base", b, n, "cotes, dernier relevé UTC", last)
if t:
    import requests
    raw = []
    class S:
        @staticmethod
        def post(*a, **k):
            r = requests.post(*a, **k); print("R HTTP Apify", r.status_code)
            try:
                j = r.json()
                if isinstance(j, list): raw.extend(j)
                else: print("R type d'erreur", (j.get("error") or {}).get("type"))
            except Exception: pass
            return r
    try:
        got = direct.winamax(t, ['soccer_uefa_champs_league'], session=S)
    except Exception as e:
        print("R échec", type(e).__name__, str(e)[:40] if isinstance(e, direct.Refused) else ""); got = {}
    print("R lignes", len(raw), "| compétitions", sorted({(str(x.get("competition")), str(x.get("country"))) for x in raw})[:25])
    if raw: print("R exemple", {k: raw[0].get(k) for k in ("sport","competition","homeTeam","awayTeam","startTime","marketType","outcome","oddsDecimal","isLive")})
    for lg, evs in got.items():
        ok = [(e, idx.resolve(e, lg, create=False)) for e in evs]
        print("R", lg, len(evs), "matchs,", sum(i is not None for _, i in ok), "rattachés ; non rattachés", [(e["home"], e["away"]) for e, i in ok if i is None][:5])
        for e, i in ok[:20]:
            if i:
                st = {r["outcome"]: r["odds"] for r in db.rows(con, "SELECT outcome, odds FROM c_quotes WHERE event=? AND book='winamax' AND market='MATCH_RESULT' AND period='FULL_TIME'", (i,))}
                print("R   ", e["home"], "-", e["away"], e["odds"], "| en base", [st.get(k) for k in ("HOME", "DRAW", "AWAY")])
