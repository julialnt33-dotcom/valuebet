"""Sauvegarde hebdomadaire de la base (ce que l'outil a appris, appareils inscrits), chiffrée comme en ligne.

Chaque copie est d'abord rouverte et contrôlée : une sauvegarde illisible ne sert à rien. Les 4 dernières sont gardées sur la
branche `sauvegarde`. Elles s'ouvrent avec PULSESCORE_KEY ou ODDS_API_KEY, comme `state.enc`.

    python -m valuebet.sauvegarde verifier live/state.enc
    python -m valuebet.sauvegarde ranger live/state.enc copies
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from datetime import date
from pathlib import Path

from . import coffre

KEEP, TABLES = 4, ("c_track", "om_pred", "c_statpicks", "c_boosts", "c_picks", "c_joueurs", "c_subs")


def check(path: Path) -> dict:
    """Rouvre la copie et compte ce qu'elle contient. Lève une erreur si elle est illisible, abîmée ou vide."""
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "state.db"
        f.write_bytes(coffre.open_state(path.read_bytes()))
        con = sqlite3.connect(f)
        try:
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise coffre.Illisible("base abîmée")
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            out = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES if t in have}
        finally:
            con.close()
    if not out.get("c_track"):
        raise coffre.Illisible("base vide")
    return out


def store(path: Path, folder: Path, day: date) -> list[str]:
    """Range la copie du jour et ne garde que les plus récentes."""
    check(path)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"valuebet-{day.isoformat()}.enc").write_bytes(path.read_bytes())
    L = sorted(folder.glob("valuebet-*.enc"))
    for old in L[:-KEEP]:
        old.unlink()
    return [p.name for p in sorted(folder.glob("valuebet-*.enc"))]


if __name__ == "__main__":
    if sys.argv[1] == "ranger":
        print("Copies gardées :", store(Path(sys.argv[2]), Path(sys.argv[3]), date.today()))
    else:
        print("Copie lisible :", sum(check(Path(sys.argv[2])).values()), "lignes suivies")
