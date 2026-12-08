"""Notifications de l'application ValueBet (Web Push), sans serveur et sans nouveau secret.

- Clés VAPID : dérivées de façon déterministe d'un secret déjà présent (VAPID_SEED, sinon NTFY_URL, sinon
  PULSESCORE_KEY). La clé privée n'est jamais écrite nulle part ; seule la clé publique est publiée dans
  data.json pour que l'application puisse s'abonner.
- Abonnements : l'application installée (téléphone, ordinateur) envoie son abonnement sur un canal ntfy dédié
  (relais public, les messages y restent 12 h). Chaque passage (15 min) les relève et les garde dans la base.
  Seuls les abonnements des services de notification officiels (Apple, Google, Mozilla, Microsoft) sont acceptés.
- Envoi : pywebpush. Un abonnement refusé par le service (appareil désinstallé : 404/410) est supprimé.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

from . import db

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS c_subs (endpoint TEXT PRIMARY KEY, sub TEXT, device TEXT, added_at TEXT,
  last_ok TEXT, fails INTEGER DEFAULT 0);
"""
# réglages d'un appareil, choisis dans l'application (bouton cloche). Rien de choisi : tout est envoyé.
DEFAULT = {"books": ["betclic", "winamax", "unibet-fr"], "min": 0.0, "from": 0, "to": 24, "daily": True, "drops": True}
PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com", "notify.windows.com",
              "push.services.mozilla.com", "android.googleapis.com")
MAX_SUBS = 30
NTFY = "https://ntfy.sh"


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _seed() -> bytes | None:
    for k in ("VAPID_SEED", "NTFY_URL", "PULSESCORE_KEY"):
        v = (os.environ.get(k) or "").strip()
        if v:
            return hashlib.sha256(b"valuebet-vapid-v1|" + v.encode()).digest()
    return None


def keys():
    """(clé privée cryptography, clé publique base64url) ou (None, None) sans secret."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    seed = _seed()
    if seed is None:
        return None, None
    n = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551   # ordre de la courbe P-256
    d = int.from_bytes(seed, "big") % (n - 1) + 1
    priv = ec.derive_private_key(d, ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return priv, _b64(pub)


def topic(public_key: str) -> str:
    """Canal ntfy où l'application dépose ses abonnements. Site verrouillé : le nom dépend aussi d'un secret, pour que
    personne d'autre ne puisse inscrire son appareil (la page ne le connaît qu'une fois le mot de passe donné)."""
    s = (os.environ.get("PULSESCORE_KEY") or "").strip() if (os.environ.get("SITE_PASSWORD") or "").strip() else ""
    return "valuebet-sub-" + hashlib.sha256((public_key + (f"|{s}" if s else "")).encode()).hexdigest()[:20]


def _valid(sub: dict) -> bool:
    try:
        u = urlparse(sub["endpoint"])
        return u.scheme == "https" and any(u.hostname == h or u.hostname.endswith("." + h) for h in PUSH_HOSTS) \
            and len(sub["keys"]["p256dh"]) > 40 and len(sub["keys"]["auth"]) > 10
    except Exception:
        return False


def prepare(con) -> None:
    con.executescript(SCHEMA)
    if "prefs" not in {r[1] for r in con.execute("PRAGMA table_info(c_subs)")}:
        con.execute("ALTER TABLE c_subs ADD COLUMN prefs TEXT")


def clean_prefs(p) -> dict | None:
    """Réglages reçus d'un appareil, ramenés à des valeurs permises. None s'ils sont absents ou illisibles."""
    if not isinstance(p, dict):
        return None
    try:
        books = [b for b in DEFAULT["books"] if b in (p.get("books") or [])]
        a, b = int(p.get("from", 0)), int(p.get("to", 24))
        return {"books": books, "min": min(0.025, max(0.0, float(p.get("min", 0)))), "from": a if 0 <= a <= 23 else 0, "to": b if 1 <= b <= 24 else 24,
                "daily": bool(p.get("daily", True)), "drops": bool(p.get("drops", True)), "pause": min(float(p.get("pause") or 0), time.time() + 366 * 86400)}
    except (TypeError, ValueError):
        return None


def wants(prefs: dict, kind: str, book: str | None, stake: float | None, hour: int) -> bool:
    """L'appareil veut-il cette notification ? `kind` : pari, boost, baisse, resume. Les autres (panne, test) passent toujours."""
    if kind not in ("pari", "boost", "baisse", "resume"):
        return True
    if (prefs.get("pause") or 0) > time.time():              # « pause » demandée dans Mes paris : plus rien qui donne envie de parier
        return False
    if kind == "resume":
        return prefs["daily"]
    a, b = prefs["from"], prefs["to"]
    awake = a <= hour < b if a < b else hour >= a or hour < b        # « de 9 h à 1 h » passe minuit
    return awake and (book is None or book in prefs["books"]) and (stake is None or stake >= prefs["min"]) and (kind != "baisse" or prefs["drops"])


def collect(con, public_key: str) -> int:
    """Relève les nouveaux abonnements déposés par l'application. Renvoie le nombre d'appareils ajoutés."""
    canal = topic(public_key)
    since = (db.kv_get(con, "push_since") if db.kv_get(con, "push_topic") == canal else None) or "13h"
    try:
        r = requests.get(f"{NTFY}/{canal}/json", params={"poll": "1", "since": since}, timeout=20)
        r.raise_for_status()
    except Exception as e:
        log.warning("Abonnements : relais injoignable (%s)", type(e).__name__)
        return 0
    added, tests, last = [], set(), None
    for line in r.text.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("event") != "message":
            continue
        last = m.get("id") or last
        try:
            payload = json.loads(m.get("message", ""))
        except ValueError:
            continue
        sub, device = payload.get("sub") or {}, str(payload.get("device", ""))[:60]
        if payload.get("action") == "remove" and isinstance(sub, dict):
            con.execute("DELETE FROM c_subs WHERE endpoint=?", (sub.get("endpoint"),))
            continue
        if not isinstance(sub, dict) or not _valid(sub):
            continue
        prefs = clean_prefs(payload.get("prefs"))
        if payload.get("action") == "test":
            tests.add(sub["endpoint"])
        n = db.rows(con, "SELECT COUNT(*) n FROM c_subs")[0]["n"]
        exists = db.rows(con, "SELECT 1 FROM c_subs WHERE endpoint=?", (sub["endpoint"],))
        if exists:
            con.execute("UPDATE c_subs SET sub=?, device=?, prefs=COALESCE(?, prefs) WHERE endpoint=?",
                        (json.dumps(sub), device, json.dumps(prefs) if prefs else None, sub["endpoint"]))
            continue
        if n >= MAX_SUBS:
            continue
        con.execute("INSERT INTO c_subs(endpoint, sub, device, added_at, prefs) VALUES(?,?,?,?,?)",
                    (sub["endpoint"], json.dumps(sub), device, datetime.now(timezone.utc).isoformat(), json.dumps(prefs) if prefs else None))
        added.append(sub)
    if last:
        db.kv_set(con, "push_since", last)
        db.kv_set(con, "push_topic", canal)
    con.commit()
    for sub in added:
        send(con, "ValueBet", "Notifications activées sur cet appareil. Tu seras prévenu dès qu'un pari mérite au moins 1 % de ta bankroll.",
             only=sub["endpoint"], tag="bienvenue")
    for e in tests - {s["endpoint"] for s in added}:
        send(con, "ValueBet", "Test réussi : cet appareil reçoit bien les notifications.", only=e, tag="test")
    return len(added)


def count(con) -> int:
    return db.rows(con, "SELECT COUNT(*) n FROM c_subs")[0]["n"]


def send(con, title: str, body: str, url: str | None = None, tag: str | None = None, only: str | None = None,
         kind: str = "info", book: str | None = None, stake: float | None = None) -> int:
    """Envoie une notification aux appareils abonnés qui la veulent. Renvoie le nombre d'appareils traités : servis, ou qui ont
    choisi de ne pas la recevoir (elle ne doit alors pas être renvoyée au passage suivant)."""
    from pywebpush import WebPushException, webpush
    from py_vapid import Vapid
    priv, _ = keys()
    if priv is None:
        return 0
    vapid = Vapid(private_key=priv)
    subs = db.rows(con, "SELECT * FROM c_subs" + (" WHERE endpoint=?" if only else ""), (only,) if only else ())
    data = json.dumps({"title": title, "body": body, "url": url or os.environ.get("SITE_URL", "./"), "tag": tag})
    ok, hour = 0, datetime.now(ZoneInfo("Europe/Paris")).hour
    for s in subs:
        if not wants({**DEFAULT, **(json.loads(s["prefs"]) if "prefs" in s.keys() and s["prefs"] else {})}, kind, book, stake, hour):
            ok += 1
            continue
        try:
            webpush(json.loads(s["sub"]), data, vapid_private_key=vapid, ttl=6 * 3600,
                    vapid_claims={"sub": "mailto:valuebet@users.noreply.github.com"}, headers={"Urgency": "high"},
                    timeout=20)
            con.execute("UPDATE c_subs SET last_ok=?, fails=0 WHERE endpoint=?",
                        (datetime.now(timezone.utc).isoformat(), s["endpoint"]))
            ok += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code in (404, 410):
                con.execute("DELETE FROM c_subs WHERE endpoint=?", (s["endpoint"],))
            else:
                con.execute("UPDATE c_subs SET fails=fails+1 WHERE endpoint=?", (s["endpoint"],))
                log.warning("Notification refusée (%s)", code)
        except Exception as e:
            con.execute("UPDATE c_subs SET fails=fails+1 WHERE endpoint=?", (s["endpoint"],))
            log.warning("Notification impossible : %s", type(e).__name__)
    con.execute("DELETE FROM c_subs WHERE fails >= 20")
    con.commit()
    return ok
