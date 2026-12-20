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
import tempfile
import time
from pathlib import Path

from . import coffre

log = logging.getLogger("valuebet.loop")
ROOT = Path(__file__).resolve().parent.parent


def publish(out: Path) -> bool:
    """Publie l'application et les données en un seul commit sur la branche `live`."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    with tempfile.TemporaryDirectory() as d:
        site = Path(d)
        try:
            prepare(out, site)
        except Exception as e:          # rien n'est publié : la version en ligne reste la dernière bonne
            log.error("Préparation du site impossible : %s %s", type(e).__name__, e if isinstance(e, coffre.Illisible) else "")
            return False
        return bool(token and repo) and push_live(site, token, repo)


def new_version() -> str | None:
    """Nouvelle version du code sur main depuis le début de la tâche : son identifiant, sinon None.
    La tâche s'arrête alors après le passage en cours ; la suivante repart sur la nouvelle version (au plus 15 min)."""
    sha, repo, token = os.environ.get("GITHUB_SHA"), os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not sha or not repo:
        return None
    auth = f"x-access-token:{token}@" if token else ""
    try:
        r = subprocess.run(["git", "ls-remote", f"https://{auth}github.com/{repo}.git", "refs/heads/main"],
                           capture_output=True, text=True, timeout=30)
        head = (r.stdout.split() or [""])[0]
    except Exception:
        return None
    return head if len(head) == 40 and head != sha else None


def prepare(out: Path, site: Path) -> None:
    """Met dans `site` exactement ce qui sera public : la page, et les données (chiffrées si le site est verrouillé)."""
    for f in (ROOT / "web_cloud").iterdir():
        if f.is_file():
            shutil.copy2(f, site / f.name)
    (site / ".nojekyll").touch()
    files = coffre.lock(out) if coffre.locked(out) else [p for p in out.glob("*") if p.name in ("data.json", "state.db", "state.db-wal")]
    for p in files:
        shutil.copy2(p, site / p.name)


def push_live(site: Path, token: str, repo: str) -> bool:
    run = lambda *a: subprocess.run(["git", *a], cwd=site, check=True, capture_output=True, text=True)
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


def watch(eye, out: Path, until: float, extra: list) -> None:
    """Jusqu'au prochain passage : suit les cotes boostées en direct, et le marché des matchs à moins de 2 h. La notification part
    aussitôt ; le site n'est republié que si « À jouer » change, 5 fois par heure au plus (GitHub Pages demande de rester sous
    10 publications par heure)."""
    from . import cloud
    todo, market_at = False, time.time() + cloud.QUICK_S
    while (left := until - time.time()) > 0:
        try:
            eye.look()
            if eye.changed():
                t0, live = time.time(), eye.fresh()
                todo |= cloud.quick_boosts(out, live)
                eye.mark(live)
                log.info("Cotes boostées relues en %.1f s", time.time() - t0)
        except Exception:
            log.exception("Veille des cotes boostées en échec, on continue")
            time.sleep(min(30, max(0, until - time.time())))
        if time.time() >= market_at:
            market_at = time.time() + cloud.QUICK_S
            try:
                todo |= cloud.quick_market(out)
            except Exception:
                log.exception("Veille du marché en échec, on continue")
        extra[:] = [t for t in extra if t > time.time() - 3600]
        if todo and len(extra) < 5:
            publish(out)
            extra.append(time.time())
            todo = False
        eye.win.wait(min(5, max(0.1, left)))


def main() -> None:
    from . import cloud
    from .veille import Veille
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="live")
    ap.add_argument("--minutes", type=float, default=340)
    ap.add_argument("--every", type=float, default=15)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        coffre.restore(out)
    except coffre.Illisible as e:       # on s'arrête sans rien écraser et sans relancer en boucle
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("stop=1\n")
        raise SystemExit(f"Base chiffrée illisible : {e}")
    end = time.time() + a.minutes * 60
    n, eye, extra = 0, Veille(), []
    cloud.BROWSER = eye.win             # navigateur de la veille, prêté aux relevés complets de Winamax
    while True:
        t0 = time.time()
        n += 1
        try:
            eye.look()
            live = eye.fresh()
            status = cloud.run(out, live)
            eye.mark(live)
            # les journaux GitHub d'un dépôt public sont publics : rien du contenu une fois le site verrouillé
            log.info("Passage %d : %s", n, f"{status.get('durée (s)')} s" if coffre.locked(out)
                     else json.dumps(status, ensure_ascii=False, default=str)[:600])
        except Exception:
            log.exception("Passage %d en échec, on continue", n)
        publish(out)
        nxt = t0 + a.every * 60
        if nxt + 4 * 60 > end:          # plus le temps pour un passage complet : la tâche suivante prend le relais
            break
        v = new_version()
        if v:
            log.info("Nouvelle version %s sur main : la tâche s'arrête, la suivante repart avec elle", v[:7])
            break
        watch(eye, out, nxt, extra)
    eye.close()
    log.info("Fin de la tâche après %d passages", n)


if __name__ == "__main__":
    main()
