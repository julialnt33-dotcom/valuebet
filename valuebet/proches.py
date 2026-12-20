"""« Les plus proches » : les cotes les mieux payées du moment face au juste prix du marché (bourse Smarkets et Pinnacle).

Pour information seulement, dans l'onglet À jouer : ni mise conseillée, ni notification. La liste montre ce qui
s'approche du seuil, et souvent qu'aucune cote ne paie plus que le risque. Comparaison directe : meilleure cote entre Betclic,
Winamax et Unibet contre ce prix sans marge, sur le même pari, relevées à moins de 30 minutes d'écart, ou sans que le marché
ait bougé depuis (`bourse.fresh`).
Les paris affichés sont suivis jusqu'au résultat seulement pour régler « Mes paris » si l'un d'eux a été joué.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import board_engine, db, learning

BOOKS = {"betclic": "Betclic", "winamax": "Winamax", "unibet-fr": "Unibet"}
GAP, AGE = timedelta(minutes=30), timedelta(hours=12)
SCHEMA = """CREATE TABLE IF NOT EXISTS c_proches (event TEXT, label TEXT, start TEXT, market TEXT, period TEXT, line TEXT, outcome TEXT, result REAL,
  settled_at TEXT, PRIMARY KEY (event, label));"""
MIN_ODDS, MAX_ODDS, SUSPECT = 1.15, 15.0, 0.12        # au-delà de +12 % : presque toujours un pari défini autrement


MODEL_FLOOR = -0.05        # nos statistiques jugent ce pari nettement trop cher : il ne figure pas parmi les 5


def clash(r: dict, stats: list) -> bool:
    """L'onglet Stats conseille, sur le même match et le même type de pari, une autre issue (ex. : Porto gagnant contre
    Liverpool gagnant). Montrer les deux serait incohérent (remarque de l'utilisateur, 9 décembre 2026)."""
    return any(s["event"] == r["event"] and s["market"] == r["market"] and s["period"] == r["period"]
               and (s["line"], s["outcome"]) != (r["line"], r["outcome"]) for s in stats)


def nearest(quotes: list, events: dict, now: datetime, skip: set = frozenset(), limit: int = 5, players: list = (),
            model=None, stats: list = ()) -> dict:
    """{"liste": [...], "comparés": n, "positifs": n}. Un pari par match ; `skip` : (match, pari) déjà dans « À jouer ».
    `players` : classement Joueurs. Un pari joueur qui paie plus que le risque (verdict rentable ou limite) peut y entrer ;
    sa chance vient de ses statistiques et des cotes sans marge, bien moins sûres que Pinnacle. Il est donc classé sur son
    avantage prudent (le bas de sa fourchette) : il ne passe devant un pari comparé à Pinnacle que s'il reste meilleur
    même quand ses statistiques se trompent un peu (constat du 9 décembre : sinon, les 5 n'étaient que des buteurs « limite »)."""
    live = [q for q in quotes if q.event in events and events[q.event]["start"] > now]
    key = lambda q: (q.event, q.market, q.period, q.line, q.outcome)
    sharp = [q for q in live if q.book == board_engine.SHARP]
    fair, at, by = board_engine.no_vig(sharp), {key(q): datetime.fromisoformat(q.fetched_at) for q in sharp}, {}
    for q in live:
        k = key(q)
        if q.book in BOOKS and k in fair and MIN_ODDS <= q.odds <= MAX_ODDS:
            t = datetime.fromisoformat(q.fetched_at)
            if (q.still or abs(t - at[k]) <= GAP) and now - t <= AGE:
                by.setdefault(k, {})[q.book] = q
    rows = []
    for k, O in by.items():
        q, e, p = max(O.values(), key=lambda x: x.odds), events[k[0]], fair[k][board_engine.SHARP]
        v = q.odds * p - 1
        if v <= SUSPECT:
            rows.append({"event": k[0], "match": f"{e['home']} – {e['away']}", "league": e["league"], "start": e["start"].isoformat(), "label": q.label,
                         "market": k[1], "period": k[2], "line": k[3], "outcome": k[4], "book_name": BOOKS[q.book], "odds": q.odds, "fair_odds": round(1 / p, 2), "prob": round(p, 4), "value": round(v, 4),
                         "others": {BOOKS[b]: x.odds for b, x in O.items() if b != q.book}, "fetched_at": q.fetched_at})
    for c in players or ():
        if c["verdict"] in ("rentable", "limite") and MIN_ODDS <= c["odds"] <= MAX_ODDS and datetime.fromisoformat(c["start"]) > now:
            rows.append({"kind": "joueur", "event": c["event"], "match": c["match"], "league": c["league"], "start": c["start"],
                         "label": f"{c['player']}, {c['label'].lower()}", "market": c["market"], "period": "FULL_TIME", "line": "", "outcome": c["outcome"],
                         "book_name": c["book_name"], "odds": c["odds"], "fair_odds": c["fair"], "prob": c["prob"], "value": c["value"],
                         "p_stats": c["p_stats"], "p_cotes": c["p_cotes"], "verdict": c["verdict"], "others": c["others"], "value_low": c["value_low"]})
    keep, n0 = [], len([r for r in rows if r.get("kind") != "joueur"])
    for r in rows:              # cohérence avec l'onglet Stats : nos statistiques ne doivent pas contredire le pari
        pm = model(r) if model and r.get("kind") != "joueur" else None
        if pm:
            r["p_model"] = round(pm, 4)
        if clash(r, stats) or (pm and r["odds"] * pm - 1 < MODEL_FLOOR):
            continue
        keep.append(r)
    rows = keep
    rows.sort(key=lambda r: -r.get("value_low", r["value"]))
    out, seen = [], set()
    for r in rows:
        if r["event"] not in seen and (r["event"], r["label"]) not in skip and len(out) < limit:
            seen.add(r["event"])
            out.append(r)
    pin = [r for r in rows if r.get("kind") != "joueur"]
    return {"liste": out, "comparés": len(pin), "positifs": sum(r["value"] > 0 for r in pin), "joueurs": len(rows) - len(pin), "écartés": n0 - len(pin)}


def prepare(con) -> None:
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(c_proches)")}
    for col in ("match TEXT", "league TEXT", "book TEXT", "odds REAL", "prob REAL"):     # pour revoir la liste une fois les matchs joués
        if col.split()[0] not in have:
            con.execute(f"ALTER TABLE c_proches ADD COLUMN {col}")


def record(con, rows: list[dict]) -> None:
    prepare(con)
    con.executemany("INSERT OR IGNORE INTO c_proches(event, label, start, market, period, line, outcome, match, league, book, odds, prob)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(r["event"], r["label"], r["start"], r["market"], r["period"], r["line"], r["outcome"], r.get("match"), r.get("league"),
                      r.get("book_name"), r.get("odds"), r.get("prob")) for r in rows])     # paris joueurs : réglés avec le classement Joueurs
    con.commit()


def settle(con, scores: dict, now: datetime) -> int:
    prepare(con)
    n = 0
    for r in db.rows(con, "SELECT * FROM c_proches WHERE result IS NULL AND start < ? AND outcome NOT LIKE 'p:%'", ((now - timedelta(hours=2)).isoformat(),)):
        sc = scores.get(r["event"])
        res = learning.outcome_result(r["market"], r["period"] or "FULL_TIME", r["line"] or "", r["outcome"] or "", sc) if sc else None
        if res is not None:
            con.execute("UPDATE c_proches SET result=?, settled_at=? WHERE event=? AND label=?", (res, now.isoformat(), r["event"], r["label"]))
            n += 1
    con.execute("DELETE FROM c_proches WHERE start < ?", ((now - timedelta(days=30)).isoformat(),))
    con.commit()
    return n
