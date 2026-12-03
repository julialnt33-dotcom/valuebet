"""Connecteur temps réel testé contre un faux serveur qui suit le protocole PulseScore Stream v2."""
import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

websockets = pytest.importorskip("websockets")

KO = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
KO_S = KO.strftime("%Y-%m-%dT%H:%M:%SZ")


def h2h(prefix, h, d, a, active=True):
    return {"marketId": f"{prefix}-1x2", "canonicalMarket": "MATCH_RESULT", "period": "FULL_TIME", "isActive": active,
            "selections": [{"selectionId": f"{prefix}-h", "canonicalOutcome": "HOME", "odds": h, "isActive": True},
                           {"selectionId": f"{prefix}-d", "canonicalOutcome": "DRAW", "odds": d, "isActive": True},
                           {"selectionId": f"{prefix}-a", "canonicalOutcome": "AWAY", "odds": a, "isActive": True}]}


def event(eid, league, prefix, odds, home="Lens", away="Nice"):
    return {"eventId": eid, "home": home, "away": away, "startTime": KO_S, "league": league, "markets": [h2h(prefix, *odds)]}


class FakeServer:
    def __init__(self, close_code=None):
        self.decls, self.urls, self.close_code, self.port = [], [], close_code, None
        self.ready = threading.Event()

    async def handler(self, ws):
        self.urls.append(ws.request.path)
        decl = json.loads(await ws.recv())
        self.decls.append(decl)
        n = len(self.decls)
        if self.close_code:
            await ws.send(json.dumps({"t": "error", "code": self.close_code, "message": "no stream on plan"}))
            await ws.close(self.close_code, "plan")
            return
        await ws.send(json.dumps({"t": "connected", "plan": "pro", "protocol": 2, "conn": f"c{n}", "streams": decl["streams"]}))
        if n == 1:
            for slug, league, prefix, odds in (("betclic", "Ligue 1 McDonald's", "bc", (2.10, 3.30, 3.60)),
                                               ("ps3838", "France - Ligue 1", "ps", (2.15, 3.50, 3.70)),
                                               ("winamax", "Ligue 1 McDonald's", "wx", (2.12, 3.30, 3.55)),
                                               ("betclic", "Algérie Ligue 1", "zz", (1.5, 3.0, 6.0))):
                st = f"{slug}/prematch/soccer"
                eid = "E9" if prefix == "zz" else f"E-{slug}"
                await ws.send(json.dumps({"t": "snapshot", "stream": st, "seq": 10, "part": 1, "of": 1,
                                          "events": [event(eid, league, prefix, odds)]}))
                await ws.send(json.dumps({"t": "snapshot_end", "stream": st, "seq": 10, "count": 1}))
            patch = {"t": "delta", "stream": "winamax/prematch/soccer", "seq": 11, "ts": "x", "changes": [
                {"eventId": "E-winamax", "op": "patch", "sel": [{"m": "wx-1x2", "k": "wx-h", "selectionId": "wx-h",
                                                                 "canonicalOutcome": "HOME", "odds": 2.30, "isActive": True}]}]}
            await ws.send(json.dumps(patch))
            await ws.send(json.dumps(patch))                  # doublon : ne doit rien écrire de plus
            await ws.send(json.dumps({"t": "delta", "stream": "betclic/prematch/soccer", "seq": 12, "ts": "x", "changes": [
                {"eventId": "E-betclic", "op": "patch", "mSet": [{"k": "bc-1x2", "isActive": False}]}]}))
            await ws.send(json.dumps({"t": "hb"}))
            await asyncio.sleep(2.6)                           # laisse le client écrire et analyser
            await ws.send(json.dumps({"t": "error", "code": 1012, "message": "Service restarting, reconnect with since="}))
            await ws.close(1012, "restart")
        else:
            for s in decl["streams"]:
                if "since" in s:
                    await ws.send(json.dumps({"t": "resumed", "stream": f"{s['bookmaker']}/{s['kind']}/soccer", "seq": s["since"]}))
            await ws.send(json.dumps({"t": "delta", "stream": "betclic/prematch/soccer", "seq": 13, "ts": "x", "changes": [
                {"eventId": "E-betclic", "op": "upsert", "event": event("E-betclic", "Ligue 1 McDonald's", "bc", (2.25, 3.30, 3.40))}]}))
            await asyncio.sleep(4)

    def run(self):
        async def main():
            async with websockets.serve(self.handler, "127.0.0.1", 0) as srv:
                self.port = srv.sockets[0].getsockname()[1]
                self.ready.set()
                await asyncio.sleep(15)
        asyncio.run(main())


def _wait(cond, timeout=12):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.1)
    return False


def test_stream_snapshot_delta_suspend_dedupe_resume(tmp_path, monkeypatch):
    from valuebet import db, feeds
    from valuebet.config import settings
    from valuebet.feeds import pulsescore_stream as ps
    from valuebet.markets import SelKey
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "s.db"))
    monkeypatch.setattr(ps, "FLUSH_S", 0.3)
    srv = FakeServer()
    threading.Thread(target=srv.run, daemon=True).start()
    assert srv.ready.wait(5)
    seen = []
    feed = ps.PulseScoreStream(key="SECRETKEY", url=f"ws://127.0.0.1:{srv.port}/api/stream/ws",
                               on_changes=lambda con, ids: seen.append(set(ids)))
    monkeypatch.setattr(feeds, "_current", feed)
    feed.start()
    assert _wait(lambda: len(srv.decls) >= 2 and feed.state == "connecté" and feed.counters["messages"] > 14)
    time.sleep(1.0)
    con = db.connect()
    rows = db.rows(con, "SELECT bookmaker, selection, price, source FROM odds_snapshots ORDER BY id")
    ev = db.rows(con, "SELECT * FROM events")
    # 1 seul match créé (Ligue 1), l'Algérie Ligue 1 est ignorée ; Pinnacle et Winamax rattachés au même match
    assert len(ev) == 1 and ev[0]["home"] == "Lens" and ev[0]["league"] == "soccer_france_ligue_one"
    wx_home = [r["price"] for r in rows if r["bookmaker"] == "winamax_fr" and r["selection"] == "home"]
    assert wx_home == [2.12, 2.30]                                       # changement écrit une fois (doublon ignoré)
    bc_home = [r["price"] for r in rows if r["bookmaker"] == "betclic_fr" and r["selection"] == "home"]
    assert bc_home == [2.10, None, 2.25]                                 # cote, suspension, retour après reprise
    # reprise : 2e connexion avec replaces=c1 et since pour les flux complets
    assert "replaces=c1" in srv.urls[1] and "key=SECRETKEY" in srv.urls[1]
    assert any(s.get("since") == 12 for s in srv.decls[1]["streams"] if s["bookmaker"] == "betclic")
    assert seen and ev[0]["id"] in set().union(*seen)
    # le moteur voit les cotes fraîches du flux, et la suspension retire bien la cote
    from valuebet.pipeline import load_books
    books, _ = load_books(con, ev[0]["id"])
    assert books["winamax_fr"][SelKey("h2h", "home")][0] == 2.30
    assert books["betclic_fr"][SelKey("h2h", "home")][0] == 2.25
    assert "pinnacle" in feed.healthy_books()
    st = json.dumps(feed.status())
    assert "SECRETKEY" not in st                                         # la clé n'apparaît jamais
    feed.stop()


def test_stream_plan_without_access(tmp_path, monkeypatch):
    from valuebet.config import settings
    from valuebet.feeds import pulsescore_stream as ps
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "s2.db"))
    srv = FakeServer(close_code=4003)
    threading.Thread(target=srv.run, daemon=True).start()
    assert srv.ready.wait(5)
    feed = ps.PulseScoreStream(key="K", url=f"ws://127.0.0.1:{srv.port}/api/stream/ws")
    feed.start()
    assert _wait(lambda: feed.state == "indisponible")
    assert "PRO" in feed.detail and feed.healthy_books() == set()
    feed.stop()
