"""Sonde (branche de travail, jamais fusionnée) : sources gratuites utilisables depuis GitHub. Journal public : aucun secret."""
from __future__ import annotations

import json
import os
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

UA = {"User-Agent": "valuebet (personal project; github.com/julialnt33-dotcom/valuebet)", "Accept": "application/json"}
now = datetime.now(timezone.utc)


def get(url, **params):
    t = time.time()
    try:
        r = requests.get(url, params=params or None, headers=UA, timeout=25)
        try:
            j = r.json()
        except Exception:
            j = None
        return r.status_code, j, round(time.time() - t, 2), len(r.content)
    except Exception as e:
        return type(e).__name__, None, round(time.time() - t, 2), 0


def short(x, n=260):
    return json.dumps(x, ensure_ascii=False, default=str)[:n]


def polymarket():
    print("== Polymarket")
    G = "https://gamma-api.polymarket.com"
    st, j, dt, n = get(f"{G}/sports")
    print("sports", st, dt, n, len(j or []))
    if not j:
        return
    print("codes :", " ".join(str(x.get("sport")) for x in j)[:1500])
    soc = {x["sport"]: x for x in j}
    for code in ("epl", "lal", "sea", "fl1", "bun", "ucl", "uel", "fr2", "elc", "cdr", "itc", "nba", "euroleague", "atp"):
        x = soc.get(code)
        if not x:
            print("  absent", code)
            continue
        sid = str(x.get("series") or "").split(",")[0]
        st, ev, dt, n = get(f"{G}/events", series_id=sid, active="true", closed="false", limit=60)
        ev = ev if isinstance(ev, list) else []
        fut = [e for e in ev if (e.get("startTime") or e.get("endDate") or "") > now.isoformat()[:19]]
        types = Counter(m.get("sportsMarketType") for e in fut for m in e.get("markets") or [])
        print(f"  {code} série {sid} : {st} {dt}s {n // 1000} ko, {len(ev)} événements, {len(fut)} à venir, types {dict(types.most_common(12))}")
        if fut and code in ("epl", "nba", "lal"):
            e = min(fut, key=lambda e: e.get("startTime") or "9")
            print("   ", e.get("title"), e.get("slug"), e.get("startTime"), "liq", e.get("liquidity"), "vol", e.get("volume"))
            for m in (e.get("markets") or [])[:8]:
                print("     ", m.get("sportsMarketType"), "|", m.get("groupItemTitle"), "|", m.get("question"), "|", m.get("line"), m.get("outcomes"), m.get("outcomePrices"), "bid/ask", m.get("bestBid"), m.get("bestAsk"), "liq", m.get("liquidityNum"))


def smarkets():
    print("== Smarkets")
    S = "https://api.smarkets.com/v3"
    st, j, dt, n = get(f"{S}/events/", state="upcoming", type="football_match", sort="start_datetime,id", limit=30)
    E = (j or {}).get("events") or []
    print("events", st, dt, n, len(E), short(E[0]) if E else short(j))
    if not E:
        return
    ids = ",".join(str(e["id"]) for e in E[:5])
    st, j, dt, n = get(f"{S}/events/{ids}/markets/")
    M = (j or {}).get("markets") or []
    print("markets", st, dt, n, len(M), Counter((m.get("market_type") or {}).get("name") for m in M).most_common(15))
    win = [m for m in M if (m.get("market_type") or {}).get("name") in ("WINNER_3_WAY", "MATCH_ODDS")][:3]
    for m in win:
        st, q, dt, n = get(f"{S}/markets/{m['id']}/quotes/")
        print("quotes", st, dt, short(q, 400))


def sx():
    print("== SX Bet")
    X = "https://api.sx.bet"
    st, j, dt, n = get(f"{X}/leagues/active", sportId=5)
    L = (j or {}).get("data") or []
    print("leagues", st, dt, len(L), [(x.get("leagueId"), x.get("label")) for x in L][:40])
    for lid in [x["leagueId"] for x in L if any(k in (x.get("label") or "") for k in ("English Premier", "La Liga", "Serie A"))][:2]:
        st, j, dt, n = get(f"{X}/markets/active", leagueId=lid, onlyMainLine="true", pageSize=50)
        M = ((j or {}).get("data") or {}).get("markets") or []
        print("markets", lid, st, dt, len(M), Counter(m.get("type") for m in M).most_common(8), short(M[0]) if M else "")
        if M:
            st, o, dt, n = get(f"{X}/orders/odds/best", marketHashes=",".join(m["marketHash"] for m in M[:3]), baseToken="0x6629Ce1Cf35Cc1329ebB4F63202F3f197b3F050B")
            print("best", st, dt, short(o, 500))


def kalshi():
    print("== Kalshi")
    K = "https://api.elections.kalshi.com/trade-api/v2"
    for s in ("KXEPLGAME", "KXLALIGAGAME", "KXSERIEAGAME", "KXLIGUE1GAME", "KXBUNDESLIGAGAME", "KXUCLGAME", "KXNBAGAME"):
        st, j, dt, n = get(f"{K}/events", series_ticker=s, status="open", with_nested_markets="true", limit=20)
        E = (j or {}).get("events") or []
        m = (E[0].get("markets") or [{}])[0] if E else {}
        print(s, st, dt, len(E), E[0].get("title") if E else short(j, 120), {k: m.get(k) for k in ("yes_sub_title", "yes_bid_dollars", "yes_ask_dollars", "yes_bid", "yes_ask", "volume", "liquidity", "open_interest")} if m else "")


def matchbook():
    print("== Matchbook")
    st, j, dt, n = get("https://api.matchbook.com/edge/rest/events", **{"sport-ids": 15, "states": "open", "per-page": 20, "include-prices": "true", "odds-type": "DECIMAL", "price-depth": 1})
    E = (j or {}).get("events") or [] if isinstance(j, dict) else []
    print(st, dt, n, len(E), short(E[0], 300) if E else short(j, 200))


def oddsapi():
    print("== The Odds API")
    key = os.environ.get("ODDS_API_KEY", "")
    B = "https://api.the-odds-api.com/v4"
    st, j, dt, n = get(f"{B}/sports", apiKey=key)
    print("sports actifs :", st, [x["key"] for x in j or [] if not x["key"].startswith("soccer") and not x.get("has_outrights")][:40])
    print("foot actifs :", [x["key"][7:] for x in j or [] if x["key"].startswith("soccer") and not x.get("has_outrights")])
    books = "pinnacle,betfair_ex_eu,matchbook,smarkets,marathonbet,betclic_fr,winamax_fr,unibet_fr,pmu_fr,netbet_fr"
    from valuebet.oddsmaker.tune import _nv
    for sp in ("soccer_epl", "basketball_nba"):
        try:
            r = requests.get(f"{B}/sports/{sp}/odds", params={"apiKey": key, "bookmakers": books, "markets": "h2h", "oddsFormat": "decimal", "dateFormat": "iso"}, timeout=30)
        except Exception as e:
            print(sp, type(e).__name__)
            continue
        E = r.json() if r.status_code == 200 else []
        print(sp, r.status_code, "matchs", len(E), "crédits : appel", r.headers.get("x-requests-last"), "restants", r.headers.get("x-requests-remaining"))
        seen, marg, best3, best5, sharpd = Counter(), defaultdict(list), [], [], defaultdict(list)
        for e in E:
            P = {}
            for b in e.get("bookmakers") or []:
                for m in b.get("markets") or []:
                    if m["key"] == "h2h":
                        P[b["key"]] = {o["name"]: o["price"] for o in m["outcomes"]}
            for b, o in P.items():
                seen[b] += 1
                marg[b].append(sum(1 / x for x in o.values()) - 1)
            if "pinnacle" not in P:
                continue
            names = list(P["pinnacle"])
            nv = dict(zip(names, _nv(*[P["pinnacle"][k] for k in names]) or []))
            for b in ("betfair_ex_eu", "matchbook", "smarkets"):
                if b in P and set(P[b]) == set(names):
                    q = dict(zip(names, _nv(*[P[b][k] for k in names]) or [P[b][k] and 1 / P[b][k] for k in names]))
                    sharpd[b].append(sum(abs(q[k] - nv[k]) for k in names) / len(names))
            for k in names:
                a3 = [P[b][k] for b in ("betclic_fr", "winamax_fr", "unibet_fr") if b in P and k in P[b]]
                a5 = a3 + [P[b][k] for b in ("pmu_fr", "netbet_fr") if b in P and k in P[b]]
                if a3 and nv.get(k) and max(a5) <= 5:
                    best3.append(max(a3) * nv[k])
                    best5.append(max(a5) * nv[k])
        print("  présents", dict(seen))
        print("  marges", {b: round(sum(v) / len(v), 4) for b, v in marg.items()})
        print("  écart moyen avec Pinnacle", {b: round(sum(v) / len(v), 4) for b, v in sharpd.items()})
        f = lambda L: f"moyenne {sum(L) / len(L):.4f}, ≥0,97 {sum(x >= .97 for x in L)}, ≥1 {sum(x >= 1 for x in L)} sur {len(L)}" if L else "rien"
        print("  meilleur prix / juste prix, 3 bookmakers :", f(best3), "| 5 bookmakers :", f(best5))


def base():
    print("== Base en ligne")
    from valuebet import board_engine, cloud, coffre, db
    coffre.restore(Path("live"))
    con = db.connect("live/state.db")
    t = cloud.utcnow()
    print("PulseScore utilisées ce mois :", db.kv_get(con, f"ps_used:{t:%Y-%m}", 0), "| Odds API restants :", db.kv_get(con, "oddsapi_remaining"), "| aujourd'hui :", db.kv_get(con, f"oa_day:{t:%Y-%m-%d}", 0), "taille", os.path.getsize("live/state.db") // 1000, "ko")
    for r in db.rows(con, "SELECT market, period, COUNT(*) n, COUNT(DISTINCT event) e, GROUP_CONCAT(DISTINCT book) b FROM c_quotes GROUP BY market, period ORDER BY n DESC LIMIT 60"):
        print("  ", r["market"], r["period"], r["n"], "cotes", r["e"], "matchs", r["b"])


if __name__ == "__main__":
    for f in (polymarket, smarkets, sx, kalshi, matchbook, oddsapi, base):
        try:
            f()
        except Exception as e:
            print("ERREUR", f.__name__, type(e).__name__)
