"""Gardien : vérifie chaque heure que la surveillance publie encore, la relance sinon, et prévient une fois.

La surveillance publie toutes les 15 min. Sans publication depuis 50 min, quelque chose ne va pas :
  - aucune tâche en cours : on en lance une ;
  - une tâche en cours mais muette depuis 90 min : elle est bloquée, on l'arrête puis on en lance une.
Lancé par `.github/workflows/garde.yml`, indépendant de la surveillance.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

LATE, STUCK, TOLD = 50, 90, 115           # minutes


def decide(age: float, running: bool) -> list[str]:
    """Actions à faire selon l'âge (en minutes) de la dernière publication."""
    if age < LATE:
        return []
    act = (["arrêter"] if running and age >= STUCK else []) + (["relancer"] if not running or age >= STUCK else [])
    return act + (["prévenir"] if age < TOLD else [])      # au-delà, l'alerte de l'heure précédente est déjà partie


def _gh(*a: str) -> str:
    return subprocess.run(["gh", *a], check=True, capture_output=True, text=True).stdout.strip()


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    last = datetime.fromisoformat(_gh("api", f"repos/{repo}/commits?sha=live&per_page=1", "--jq", ".[0].commit.committer.date").replace("Z", "+00:00"))
    runs = json.loads(_gh("api", f"repos/{repo}/actions/workflows/surveillance.yml/runs?status=in_progress&per_page=5", "--jq", "[.workflow_runs[].id]") or "[]")
    age = (datetime.now(timezone.utc) - last).total_seconds() / 60
    act = decide(age, bool(runs))
    print(f"Dernière publication il y a {age:.0f} min, tâches en cours : {len(runs)}, actions : {act or 'aucune'}")
    if "arrêter" in act:
        for r in runs:
            _gh("run", "cancel", str(r), "-R", repo)
    if "relancer" in act:
        _gh("workflow", "run", "surveillance.yml", "-R", repo, "--ref", "main")
    if "prévenir" in act:
        from . import coffre, push
        coffre.restore(Path("live"))
        con = sqlite3.connect("live/state.db")
        con.row_factory = sqlite3.Row
        push.prepare(con)
        n = push.send(con, "ValueBet est à l'arrêt", f"Plus de mise à jour depuis {age:.0f} minutes. Je relance la surveillance. En attendant, ne te fie pas aux cotes du site.",
                      tag="panne", kind="panne")
        print("Appareils prévenus :", n)


if __name__ == "__main__":
    main()
