"""Fonctionnement 24 h/24 sur le Mac.

Le service tourne déjà sans le site ouvert et sans Claude (LaunchAgent macOS, relancé automatiquement).
Reste la mise en veille : tant que le serveur vit, `caffeinate` empêche la veille automatique
(-i : veille d'inactivité ; -s : veille système quand le Mac est sur secteur). L'assertion disparaît
d'elle-même à l'arrêt du serveur (-w <pid>). Rien n'est modifié dans les réglages du Mac.
Limite physique : un MacBook dont on ferme l'écran se met en veille quand même (sauf écran externe).
Désactivable avec KEEP_AWAKE=0.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys

log = logging.getLogger("valuebet.system")
_proc = None


def keep_awake() -> bool:
    global _proc
    if os.environ.get("KEEP_AWAKE", "1") == "0" or sys.platform != "darwin" or _proc is not None:
        return False
    exe = shutil.which("caffeinate") or "/usr/bin/caffeinate"
    if not os.path.exists(exe):
        return False
    _proc = subprocess.Popen([exe, "-i", "-s", "-w", str(os.getpid())],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log.info("Mise en veille automatique bloquée tant que le service tourne (caffeinate)")
    return True


def awake_status() -> str:
    if _proc is not None and _proc.poll() is None:
        return "veille automatique bloquée"
    if sys.platform != "darwin":
        return "non concerné (pas un Mac)"
    return "veille possible (KEEP_AWAKE=0 ou caffeinate indisponible)"


def ensure_requirements() -> None:
    """Installe en arrière-plan une dépendance ajoutée par une mise à jour (ex. websockets)."""
    try:
        import websockets  # noqa: F401
        return
    except ImportError:
        pass
    req = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "requirements.txt")
    log.info("Installation des dépendances manquantes…")
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", req], check=False, timeout=600)
