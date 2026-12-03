"""Flux de cotes en continu, indépendants du fournisseur.

Un flux (« feed ») reçoit les changements de cotes au fil de l'eau et les remet au `Recorder`, qui :
- traduit les sélections au format interne (SelKey) ;
- rattache chaque match du fournisseur à un match connu (équipes + heure) ;
- n'écrit en base que ce qui a réellement changé (pas de doublon) ;
- enregistre la suspension d'un marché (cote retirée) pour qu'elle ne soit plus jamais utilisée ;
- déclenche l'analyse immédiate des matchs touchés.

Pour changer de fournisseur, il suffit d'écrire une nouvelle classe qui alimente `Recorder.apply_event`
et `Recorder.remove_event`, et de l'ajouter à FEEDS. Choix par la variable ODDS_FEED.
"""
from __future__ import annotations

import os

FEEDS = {"pulsescore": "valuebet.feeds.pulsescore_stream:PulseScoreStream"}


def make_feed(name: str | None = None):
    name = name or os.environ.get("ODDS_FEED", "pulsescore")
    if name in ("", "none", "off"):
        return None
    mod, cls = FEEDS[name].split(":")
    import importlib
    return getattr(importlib.import_module(mod), cls)()


_current = None


def start(on_changes=None):
    """Démarre le flux configuré (une seule fois par processus)."""
    global _current
    if _current is None:
        _current = make_feed()
        if _current is not None:
            _current.on_changes = on_changes
            _current.start()
    return _current


def current():
    return _current


def healthy_books() -> set[str]:
    """Bookmakers dont les cotes arrivent en direct en ce moment : leurs cotes connues sont à jour même si
    elles n'ont pas bougé depuis longtemps (le flux n'envoie que les changements)."""
    return _current.healthy_books() if _current is not None else set()
