"""Comptes du site : plusieurs identifiants, chacun avec son mot de passe, pour ouvrir les mêmes données.

`data.enc` reste chiffré avec la clé tirée de SITE_PASSWORD (voir `coffre.py`). Pour chaque compte en plus,
`web_cloud/comptes.json` range cette clé chiffrée sous le mot de passe du compte (PBKDF2, 600 000 tours, sel propre
au compte). Le fichier est public : il ne contient ni identifiant en clair (seulement une empreinte), ni mot de passe.

Le compte principal (SITE_PASSWORD) est marqué `direct` : le navigateur tire la clé de son mot de passe, comme avant.

Ajouter ou changer un compte (sur un ordinateur qui connaît SITE_PASSWORD, la clé PULSESCORE_KEY n'est pas utile) :
    SITE_PASSWORD=… python -m valuebet.comptes ajouter IDENTIFIANT        (le mot de passe est demandé)
    python -m valuebet.comptes retirer IDENTIFIANT
Le sel de la clé principale est lu dans la dernière copie publiée de data.enc (`--data chemin/data.enc`).

Si SITE_PASSWORD ou PULSESCORE_KEY change, la clé principale change : les comptes en plus ne s'ouvrent plus et sont
à refaire avec cet outil (la tâche le signale dans son journal). Retirer un compte n'efface pas la clé déjà gardée sur
ses appareils : pour couper un accès tout de suite, changer aussi SITE_PASSWORD puis refaire les autres comptes.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import sys
import unicodedata
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ITER = 600_000                      # même valeur dans web_cloud/index.html
WRAP = b"VBC1"
FILE = Path(__file__).resolve().parent.parent / "web_cloud" / "comptes.json"


def ident(user: str) -> str:
    """Empreinte de l'identifiant (sans majuscules ni espaces autour), la seule chose publiée."""
    u = unicodedata.normalize("NFC", user).strip().lower()
    return hashlib.sha256(("valuebet-compte-v1|" + u).encode()).hexdigest()


def _pw(pw: str) -> bytes:
    return unicodedata.normalize("NFC", pw).strip().encode()


def main_key(site_password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", _pw(site_password), salt, ITER)


def check(key: bytes) -> str:
    """Témoin de la clé principale : permet à la tâche de voir que les comptes ne s'ouvrent plus."""
    return hmac.new(key, b"valuebet-comptes-v1", hashlib.sha256).hexdigest()[:16]


def wrap(key: bytes, pw: str) -> dict:
    salt, iv = os.urandom(16), os.urandom(12)
    kek = hashlib.pbkdf2_hmac("sha256", _pw(pw), salt, ITER)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"s": b64(salt), "w": b64(iv + AESGCM(kek).encrypt(iv, key, WRAP))}


def unwrap(entry: dict, pw: str) -> bytes:
    salt, box = base64.b64decode(entry["s"]), base64.b64decode(entry["w"])
    kek = hashlib.pbkdf2_hmac("sha256", _pw(pw), salt, ITER)
    return AESGCM(kek).decrypt(box[:12], box[12:], WRAP)


def load(path: Path = FILE) -> dict:
    return json.loads(path.read_text()) if path.exists() else {"v": 1, "comptes": {}}


def save(d: dict, path: Path = FILE) -> None:
    path.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")


def add(d: dict, key: bytes, user: str, pw: str | None) -> dict:
    """`pw=None` : compte principal (le mot de passe est SITE_PASSWORD lui-même)."""
    d["k"] = check(key)
    d.setdefault("comptes", {})[ident(user)] = {"direct": True} if pw is None else wrap(key, pw)
    return d


def stale(key: bytes, path: Path = FILE) -> bool:
    """Vrai si des comptes en plus existent mais ne correspondent plus à la clé principale."""
    d = load(path)
    extra = any(not e.get("direct") for e in d.get("comptes", {}).values())
    return extra and d.get("k") != check(key)


def _cli() -> None:
    p = argparse.ArgumentParser(prog="python -m valuebet.comptes")
    p.add_argument("action", choices=["ajouter", "principal", "retirer"])
    p.add_argument("identifiant")
    p.add_argument("--data", default="data.enc", help="dernière copie publiée de data.enc (pour le sel)")
    a = p.parse_args()
    d = load()
    if a.action == "retirer":
        d.get("comptes", {}).pop(ident(a.identifiant), None)
        return save(d)
    site = os.environ.get("SITE_PASSWORD") or getpass.getpass("SITE_PASSWORD : ")
    box = Path(a.data).read_bytes()
    key = main_key(site, box[4:20])
    from valuebet import coffre
    coffre.open_data(box, site)                     # s'arrête si SITE_PASSWORD n'est pas le bon
    pw = None if a.action == "principal" else getpass.getpass(f"Mot de passe de {a.identifiant} : ")
    save(add(d, key, a.identifiant, pw))
    print(f"Compte {a.identifiant} enregistré dans {FILE.name}.", file=sys.stderr)


if __name__ == "__main__":
    _cli()
