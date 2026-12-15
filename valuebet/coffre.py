"""Verrou du site : tout ce qui est publié est chiffré, seul le mot de passe permet de le lire.

Le dépôt et la page sont publics (GitHub Pages et les tâches illimitées sont gratuits à cette condition). Ce sont donc
les données qui sont protégées, avant leur publication :

- `data.enc` : les données de la page. Chiffrées (AES-256-GCM) avec une clé tirée du mot de passe SITE_PASSWORD
  (PBKDF2, 600 000 tours). Le navigateur fait le calcul inverse, le mot de passe ne quitte jamais l'appareil.
      "VBD1" · sel (16) · iv (12) · données compressées et chiffrées
- `state.enc` : la base (apprentissage, appareils inscrits). Chiffrée avec une clé au hasard, elle-même rangée deux fois :
  sous PULSESCORE_KEY et sous ODDS_API_KEY. Changer le mot de passe, ou l'une des deux clés, ne perd donc rien.
      "VBS1" · 2 × [iv (12) · clé chiffrée (48)] · iv (12) · base compressée et chiffrée

Sans SITE_PASSWORD, le site reste public, comme avant. Une fois verrouillé, il ne redevient jamais public tout seul : si
le secret disparaît, les dernières données chiffrées restent en place.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import logging
import os
import sqlite3
import unicodedata
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ITER = 600_000              # même valeur dans web_cloud/index.html
DATA, STATE = b"VBD1", b"VBS1"
STATE_SECRETS = ("PULSESCORE_KEY", "ODDS_API_KEY")
log = logging.getLogger(__name__)


class Illisible(Exception):
    """La base chiffrée ne s'ouvre pas : surtout ne pas repartir d'une base vide, elle l'écraserait."""


def password() -> str:
    return unicodedata.normalize("NFC", os.environ.get("SITE_PASSWORD") or "").strip()


def locked(out: Path) -> bool:
    return bool(password()) or (out / "data.enc").exists()


def _secret(name: str) -> bytes | None:
    v = (os.environ.get(name) or "").strip()
    return v.encode() if v else None


def _wrap_key(name: str, secret: bytes) -> bytes:
    return hmac.new(secret, b"valuebet-base-v1|" + name.encode(), hashlib.sha256).digest()


def _salt() -> bytes:
    """Sel stable (l'appareil n'a le mot de passe à retravailler qu'une fois), différent pour chaque site."""
    s = next((v for v in map(_secret, STATE_SECRETS) if v), b"")
    return hmac.new(s, b"valuebet-sel-v1", hashlib.sha256).digest()[:16]


def _seal(key: bytes, clear: bytes, head: bytes) -> bytes:
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, clear, head)


def _unseal(key: bytes, box: bytes, head: bytes) -> bytes:
    return AESGCM(key).decrypt(box[:12], box[12:], head)


def seal_data(clear: bytes, pw: str, salt: bytes | None = None) -> bytes:
    salt = salt or _salt()
    key = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ITER)
    return DATA + salt + _seal(key, gzip.compress(clear, 6), DATA)


def open_data(box: bytes, pw: str) -> bytes:
    key = hashlib.pbkdf2_hmac("sha256", pw.encode(), box[4:20], ITER)
    return gzip.decompress(_unseal(key, box[20:], DATA))


def seal_state(clear: bytes) -> bytes:
    if not any(map(_secret, STATE_SECRETS)):
        raise Illisible("aucune clé pour protéger la base (PULSESCORE_KEY ou ODDS_API_KEY)")
    key, slots = AESGCM.generate_key(256), b""
    for name in STATE_SECRETS:
        s = _secret(name)
        slots += _seal(_wrap_key(name, s), key, STATE) if s else os.urandom(60)
    return STATE + slots + _seal(key, gzip.compress(clear, 6), STATE)


def open_state(box: bytes) -> bytes:
    if box[:4] != STATE:
        raise Illisible("format de base inconnu")
    for i, name in enumerate(STATE_SECRETS):
        s = _secret(name)
        try:
            if s:
                key = _unseal(_wrap_key(name, s), box[4 + 60 * i:64 + 60 * i], STATE)
                return gzip.decompress(_unseal(key, box[124:], STATE))
        except InvalidTag:
            continue
    raise Illisible("PULSESCORE_KEY et ODDS_API_KEY ne correspondent plus à la base enregistrée")


def restore(out: Path) -> None:
    """Au démarrage d'une tâche : rouvre la base du passage précédent."""
    if (out / "state.enc").exists():
        (out / "state.db").write_bytes(open_state((out / "state.enc").read_bytes()))


def _snapshot(path: Path) -> bytes:
    """Copie cohérente de la base, même si un passage interrompu a laissé un journal à côté."""
    tmp = path.with_suffix(".copie")
    tmp.unlink(missing_ok=True)
    src, dst = sqlite3.connect(path), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    b = tmp.read_bytes()
    tmp.unlink()
    return b


def lock(out: Path) -> list[Path]:
    """Chiffre données et base dans `out`. Renvoie les seuls fichiers à publier avec la page."""
    pw = password()
    if pw and (out / "data.json").exists():
        (out / "data.enc").write_bytes(seal_data((out / "data.json").read_bytes(), pw))
        from valuebet import comptes
        if comptes.stale(hashlib.pbkdf2_hmac("sha256", pw.encode(), _salt(), ITER)):
            log.warning("Les comptes en plus (web_cloud/comptes.json) ne s'ouvrent plus : SITE_PASSWORD ou "
                        "PULSESCORE_KEY a changé, refaire ces comptes avec python -m valuebet.comptes")
    if (out / "state.db").exists():
        (out / "state.enc").write_bytes(seal_state(_snapshot(out / "state.db")))
    return [p for p in (out / "data.enc", out / "state.enc") if p.exists()]
