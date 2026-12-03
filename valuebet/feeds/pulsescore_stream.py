"""Connecteur temps réel PulseScore Stream API (WebSocket), offres PRO / MAX / ULTRA.

Une seule connexion pour le football, Betclic + Winamax + Unibet FR + PS3838 (Pinnacle), avant-match et live.
Le serveur envoie l'instantané de chaque tableau puis seulement les changements, environ chaque seconde.

Robustesse (règles de https://api.pulsescore.net/api/stream/doc) :
- reconnexion automatique, attente exponentielle 0,5 s → 30 s avec aléa, `retryAfterSec` respecté ;
- reprise sans perte : dernier `seq` mémorisé par flux, renvoyé en `since` (120 s de rattrapage côté serveur) ;
- `replaces=<conn>` pour reprendre sa place sans conflit, adresse de secours à partir du 3e échec ;
- arrêt (avec nouvel essai espacé) sur les codes définitifs : clé invalide, offre sans accès au flux… ;
- un tableau suspendu (1013) est marqué « périmé » jusqu'au prochain instantané.
La clé n'apparaît jamais dans les journaux ni dans les réponses du site.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import threading
import time
from datetime import datetime, timezone

from .. import db
from ..config import settings
from .board import Board
from .recorder import Recorder

log = logging.getLogger("valuebet.feeds.pulsescore")
DIRECT = "wss://stream.pulsescore.net/api/stream/ws"
FALLBACK = "wss://api.pulsescore.net/api/stream/ws"
BOOKS = {"betclic": "betclic_fr", "winamax": "winamax_fr", "unibet-fr": "unibet_fr", "ps3838": "pinnacle"}
KINDS = ("prematch", "live")
RECONNECT = {1012, 1006, 1001, 1011, 4029, 4429, 4030, 4036, 1009, 1000}
FATAL = {4001: "clé PulseScore invalide", 4003: "l'offre PulseScore actuelle ne donne pas accès au flux temps réel (PRO requis)",
         4010: "clé révoquée ou abonnement inactif", 4013: "clé bloquée ou abonnement inactif",
         4011: "offre rétrogradée", 4012: "une autre connexion a pris la place", 4032: "déclaration refusée",
         4034: "trop de sports pour l'offre", 4035: "trop de bookmakers pour l'offre"}
FATAL_RETRY_S = 3600       # un problème d'offre ou de clé se règle côté compte : on réessaie toutes les heures
FLUSH_S = 2.0              # écriture en base et analyse au plus toutes les 2 s


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()


class PulseScoreStream:
    name = "PulseScore Stream"

    def __init__(self, key: str | None = None, url: str = DIRECT, on_changes=None):
        self.key = key or settings.pulsescore_key
        self.url = url
        self.on_changes = on_changes          # fonction(con, matchs touchés) appelée après chaque écriture
        self.boards: dict[str, Board] = {}
        self.seq: dict[str, int] = {}
        self.ready: set[str] = set()          # flux dont l'instantané est complet (reprise possible)
        self.stale: set[str] = set()
        self.prev_ids: dict[str, set] = {}
        self.conn_id: str | None = None
        self.attempt = 0
        self.state = "arrêté"
        self.detail = ""
        self.last_frame: dict[str, str] = {}
        self.counters = {"messages": 0, "reconnexions": 0}
        self.recorder: Recorder | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ cycle de vie
    def start(self) -> None:
        if not self.key:
            self.state, self.detail = "désactivé", "clé PulseScore absente"
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._run_thread, name="pulsescore-stream", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run_thread(self) -> None:
        try:
            import websockets  # noqa: F401
        except ImportError:
            from ..system import ensure_requirements
            ensure_requirements()
        self.recorder = Recorder(BOOKS)
        asyncio.run(self.run())

    # ------------------------------------------------------------------ connexion
    def _declaration(self) -> dict:
        streams = []
        for slug in BOOKS:
            for kind in KINDS:
                s = {"bookmaker": slug, "kind": kind, "sport": "soccer"}
                name = f"{slug}/{kind}/soccer"
                if name in self.ready and self.seq.get(name):
                    s["since"] = self.seq[name]      # reprise : seulement les changements manqués
                streams.append(s)
        return {"streams": streams}

    def _address(self) -> str:
        base = self.url if (self.attempt < 3 or self.attempt % 2 == 0) else FALLBACK
        q = f"?key={self.key}" + (f"&replaces={self.conn_id}" if self.conn_id else "")
        return base + q

    async def run(self) -> None:
        import websockets
        backoff = 0.5
        while not self._stop.is_set():
            self.state, self.detail = "connexion", ""
            self._publish()
            retry_after, fatal = None, None
            try:
                async with websockets.connect(self._address(), open_timeout=10, ping_timeout=None,
                                              max_size=None, max_queue=4096, compression="deflate") as ws:
                    await ws.send(json.dumps(self._declaration()))
                    last_flush = time.monotonic()
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=FLUSH_S)
                        except asyncio.TimeoutError:
                            raw = None
                        if raw is not None:
                            r = self._handle(json.loads(raw))
                            if r:
                                retry_after, fatal = r
                            if self.state == "connecté":
                                backoff = 0.5
                        if time.monotonic() - last_flush >= FLUSH_S:
                            self._flush()
                            last_flush = time.monotonic()
            except Exception as e:  # coupure réseau, refus de connexion, fermeture par le serveur
                code = getattr(getattr(e, "rcvd", None), "code", None)
                status = getattr(getattr(e, "response", None), "status_code", None)
                if code in FATAL or status in (401, 402, 403):
                    fatal = FATAL.get(code) or ("clé refusée" if status == 401 else "accès refusé par l'offre actuelle")
                self.detail = fatal or f"connexion perdue ({code or status or type(e).__name__})"
            self._flush()
            self.attempt += 1
            self.counters["reconnexions"] += 1
            if fatal:
                self.state, self.detail = "indisponible", fatal
                self._publish()
                log.warning("Flux PulseScore indisponible : %s ; nouvel essai dans 1 h", fatal)
                self._stop.wait(FATAL_RETRY_S)
                backoff = 0.5
                continue
            self.state = "reconnexion"
            self._publish()
            wait = retry_after if retry_after else backoff * (0.8 + 0.4 * random.random())
            self._stop.wait(wait)
            backoff = min(30.0, backoff * 2)

    # ------------------------------------------------------------------ messages
    def _handle(self, f: dict):
        t, stream = f.get("t"), f.get("stream")
        self.counters["messages"] += 1
        slug = stream.split("/")[0] if stream else None
        if slug:
            self.last_frame[slug] = _now()
        if t == "connected":
            self.conn_id, self.attempt = f.get("conn"), 0
            self.state, self.detail = "connecté", f"offre {f.get('plan', '?')}, {len(f.get('streams') or [])} flux"
            for s in f.get("streams") or []:
                self.last_frame.setdefault(s.get("bookmaker"), _now())
            log.info("Flux PulseScore connecté (%s)", self.detail)
        elif t == "snapshot":
            b = self.boards.setdefault(stream, Board())
            if f.get("part") == 1:
                self.prev_ids[stream] = set(b.events)
                b.reset()
                self.ready.discard(stream)
            for ev in f.get("events") or []:
                e = b.upsert(ev)
                self.recorder.apply_event(slug, Board.as_document(e))
            self.seq[stream] = f.get("seq") or self.seq.get(stream, 0)
        elif t == "snapshot_end":
            # matchs présents avant le nouvel instantané mais plus dedans : retirés, leurs cotes ne valent plus
            b = self.boards.setdefault(stream, Board())
            for pid in self.prev_ids.pop(stream, set()) - set(b.events):
                self.recorder.remove_event(slug, pid)
            self.ready.add(stream)
            self.stale.discard(stream)
            self.seq[stream] = f.get("seq") or self.seq.get(stream, 0)
        elif t == "resumed":
            self.ready.add(stream)
        elif t == "delta":
            b = self.boards.setdefault(stream, Board())
            for ch in f.get("changes") or []:
                op, eid = ch.get("op"), ch.get("eventId")
                if op == "upsert":
                    e = b.upsert(ch["event"])
                elif op == "remove":
                    b.remove(eid)
                    self.recorder.remove_event(slug, eid)
                    continue
                else:
                    e = b.patch(eid, ch)
                if e is not None:
                    self.recorder.apply_event(slug, Board.as_document(e))
            self.seq[stream] = f.get("seq") or self.seq.get(stream, 0)
        elif t == "error":
            code = f.get("code")
            if code == 1013 and stream:
                self.stale.add(stream)
            if code in FATAL:
                return None, FATAL[code]
            if f.get("retryAfterSec"):
                return float(f["retryAfterSec"]), None
        return None

    def _flush(self) -> None:
        if self.recorder is None:
            return
        try:
            touched = self.recorder.flush()
            if touched and self.on_changes:
                self.on_changes(self.recorder.con, touched)
        except Exception:
            log.exception("Écriture ou analyse après réception de cotes en erreur")
        self._publish()

    # ------------------------------------------------------------------ état (sans la clé)
    def healthy_books(self) -> set[str]:
        """Bookmakers dont le flux est connecté, à jour (message < 60 s) et non périmé."""
        if self.state != "connecté":
            return set()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        out = set()
        for slug, book in BOOKS.items():
            t = self.last_frame.get(slug)
            stale = any(s.startswith(slug + "/") for s in self.stale)
            if t and not stale and (now - datetime.fromisoformat(t)).total_seconds() < 60:
                out.add(book)
        return out

    def status(self) -> dict:
        return {"fournisseur": self.name, "état": self.state, "détail": self.detail,
                "bookmakers à jour": sorted(self.healthy_books()), "dernier message": self.last_frame,
                **self.counters, **(self.recorder.stats if self.recorder else {})}

    def _publish(self) -> None:
        try:
            con = self.recorder.con if self.recorder else None
            if con is not None:
                st = self.status()
                st["at"] = _now()
                db.kv_set(con, "stream_status", st)
                con.commit()
        except Exception:
            pass
