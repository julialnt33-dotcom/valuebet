"""Surveillance en continu dans une seule tâche GitHub Actions.

Les déclenchements programmés de GitHub (« cron ») ne sont pas fiables : sur un petit dépôt, ils peuvent être
retardés de une à deux heures. Ce module fait donc tourner les passages lui-même, toutes les `every` minutes,
pendant `minutes` minutes (une tâche GitHub dure au plus 6 h), publie le site après chaque passage, et le
workflow relance la tâche suivante à la fin. Le « cron » ne sert plus que de secours si la chaîne s'interrompt.

    python -m valuebet.loop --out live --minutes 340 --every 15
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

log = logging.getLogger("valuebet.loop")
ROOT = Path(__file__).resolve().parent.parent


def publish(out: Path) -> bool:
    """Copie l'application dans `out` et la pousse en un seul commit sur la branche `live`."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    for f in (ROOT / "web_cloud").iterdir():
        if f.is_file():
            shutil.copy2(f, out / f.name)
    (out / ".nojekyll").touch()
    if not token or not repo:
        return False
    shutil.rmtree(out / ".git", ignore_errors=True)
    run = lambda *a: subprocess.run(["git", *a], cwd=out, check=True, capture_output=True, text=True)
    try:
        run("init", "-q", "-b", "live")
        run("config", "user.name", "valuebet-bot")
        run("config", "user.email", "valuebet-bot@users.noreply.github.com")
        run("add", "-A")
        run("commit", "-qm", f"Mise à jour {time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime())}")
        run("push", "-q", "--force", f"https://x-access-token:{token}@github.com/{repo}.git", "live")
        return True
    except subprocess.CalledProcessError as e:
        log.warning("Publication impossible : %s", (e.stderr or "").replace(token, "***")[-300:])
        return False


def main() -> None:
    from .cloud import run as one_pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="live")
    ap.add_argument("--minutes", type=float, default=340)
    ap.add_argument("--every", type=float, default=15)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    end = time.time() + a.minutes * 60
    n = 0
    while True:
        t0 = time.time()
        n += 1
        try:
            status = one_pass(out)
            log.info("Passage %d : %s", n, json.dumps(status, ensure_ascii=False, default=str)[:600])
        except Exception:
            log.exception("Passage %d en échec, on continue", n)
        publish(out)
        nxt = t0 + a.every * 60
        if nxt + 4 * 60 > end:          # plus le temps pour un passage complet : la tâche suivante prend le relais
            break
        time.sleep(max(0, nxt - time.time()))
    log.info("Fin de la tâche après %d passages", n)


if __name__ == "__main__":
    main()
