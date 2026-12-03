"""Installation et alimentation du MCP `football-data-mcp` (serveur « soccer-mcp ») sur le Mac.

Demandé par l'utilisateur : source complémentaire (Understat xG, ClubElo, SofaScore, Transfermarkt, Capology),
collectée par ScraperFC. Tout est isolé du site :
- environnement Python séparé : ~/ValueBet/mcp/soccer-venv (aucune dépendance du site n'est modifiée) ;
- données dans l'environnement séparé (site-packages/data, format parquet) ;
- journal : ~/ValueBet/data/soccer_mcp.log ; état : ~/ValueBet/data/soccer_mcp_state.json.

Étapes (lancées en arrière-plan, elles survivent à un redémarrage du site) :
  1. installation du paquet (version figée 0.3.0, relue avant installation) ;
  2. collecte rapide : statistiques de saison Understat (xG/xA), tableaux Understat, ClubElo ;
  3. déclaration du serveur « soccer-mcp » dans claude_desktop_config.json (copie de sauvegarde avant) ;
  4. collecte longue : SofaScore par match, positions, Transfermarkt, Capology (plusieurs heures).
     EA FC est ignoré : il exige un compte Kaggle.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
VENV = ROOT / "mcp" / "soccer-venv"
LOG = ROOT / "data" / "soccer_mcp.log"
STATE = ROOT / "data" / "soccer_mcp_state.json"
PACKAGE = "football-data-mcp==0.3.0"
SERVER_NAME = "soccer-mcp"
CLAUDE_CONFIG = Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def _bin(name: str) -> Path:
    return VENV / "bin" / name


def state() -> dict:
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        st = {}
    try:
        st["journal (fin)"] = LOG.read_text(errors="replace").splitlines()[-25:]
    except OSError:
        st["journal (fin)"] = []
    st["installé"] = _bin("soccer-mcp").exists()
    data = data_dir()
    st["fichiers de données"] = sorted(p.name for p in (data / "raw").glob("*.parquet"))[:80] if data else []
    return st


def data_dir() -> Path | None:
    hits = list((VENV / "lib").glob("python*/site-packages/data"))
    return hits[0] if hits else None


def _set(**kw) -> None:
    st = {}
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        pass
    st.update(kw, mis_a_jour=datetime.now().isoformat(timespec="seconds"))
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1))


def register_claude_desktop() -> str:
    """Ajoute « soccer-mcp » aux serveurs MCP de Claude Desktop, sans toucher aux autres entrées."""
    cfg = {}
    if CLAUDE_CONFIG.exists():
        backup = CLAUDE_CONFIG.with_name("claude_desktop_config.json.bak-valuebet")
        if not backup.exists():
            shutil.copy2(CLAUDE_CONFIG, backup)
        try:
            cfg = json.loads(CLAUDE_CONFIG.read_text() or "{}")
        except ValueError:
            return "fichier de configuration illisible : non modifié"
    servers = cfg.setdefault("mcpServers", {})
    servers[SERVER_NAME] = {"command": str(_bin("soccer-mcp"))}
    CLAUDE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CLAUDE_CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    tmp.replace(CLAUDE_CONFIG)
    return f"déclaré dans {CLAUDE_CONFIG} (sauvegarde : claude_desktop_config.json.bak-valuebet)"


def selftest() -> dict:
    """Démarre le serveur MCP et demande la liste de ses outils (protocole stdio)."""
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "valuebet", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    try:
        p = subprocess.run([str(_bin("soccer-mcp"))], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, timeout=120)
    except Exception as e:
        return {"ok": False, "erreur": str(e)}
    tools = []
    for line in p.stdout.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("id") == 2:
            tools = [t["name"] for t in m.get("result", {}).get("tools", [])]
    return {"ok": bool(tools), "outils": tools, "erreur": None if tools else p.stderr[-800:]}


def run_all() -> None:
    """Exécuté dans un processus séparé : python -m valuebet.extras.soccer_mcp."""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as log:
        def step(name, cmd, timeout=None):
            _set(etape=name, statut="en cours")
            log.write(f"\n===== {datetime.now():%d/%m %H:%M} {name} : {' '.join(map(str, cmd))}\n")
            log.flush()
            try:
                r = subprocess.run(list(map(str, cmd)), stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
                ok = r.returncode == 0
            except subprocess.TimeoutExpired:
                ok = False
                log.write("délai dépassé\n")
            log.write(f"----- {name} : {'OK' if ok else 'ÉCHEC'}\n")
            log.flush()
            _set(**{f"resultat:{name}": "OK" if ok else "échec"})
            return ok

        base = getattr(sys, "_base_executable", sys.executable)
        if not _bin("python").exists():
            step("1. environnement séparé", [base, "-m", "venv", VENV], timeout=600)
        if not step("1. installation du paquet", [_bin("python"), "-m", "pip", "install", "-q", PACKAGE], timeout=1800):
            _set(statut="échec de l'installation")
            return
        step("2a. Understat saison (xG/xA)", [_bin("collect-data"), "--understat-only"], timeout=4 * 3600)
        step("2b. Understat tableaux (xG, PPDA)", [_bin("collect-data"), "--understat-tables-only"], timeout=3600)
        step("2c. ClubElo", [_bin("collect-data"), "--clubelo-only"], timeout=3600)
        st = selftest()
        _set(**{"test du serveur MCP": st})
        log.write(f"test du serveur MCP : {st}\n")
        if st.get("ok"):
            msg = register_claude_desktop()
            _set(**{"déclaration Claude Desktop": msg})
            log.write(msg + "\n")
        step("4. collecte longue (SofaScore, Understat matchs, Transfermarkt, Capology)",
             [_bin("collect-data"), "--no-eafc", "--no-understat"], timeout=24 * 3600)
        step("5. reconstruction de la table unifiée", [_bin("collect-data"), "--rebuild-only"], timeout=3600)
        st = selftest()
        _set(**{"test du serveur MCP": st}, statut="terminé" if st.get("ok") else "terminé avec erreurs", etape="fin")


def start() -> dict:
    """Lance l'installation complète en arrière-plan (processus détaché)."""
    st = state()
    if st.get("statut") == "en cours" and st.get("pid") and _alive(st["pid"]):
        return {"déjà en cours": True, **st}
    p = subprocess.Popen([sys.executable, "-m", "valuebet.extras.soccer_mcp"], cwd=str(ROOT),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    _set(statut="en cours", pid=p.pid, debut=datetime.now().isoformat(timespec="seconds"))
    return {"lancé": True, "pid": p.pid}


def stop() -> dict:
    """Arrête la collecte en cours (le processus et ses enfants : même groupe de processus)."""
    import signal
    st = state()
    pid = st.get("pid")
    if not pid or not _alive(pid):
        return {"arrêté": False, "raison": "aucune collecte en cours"}
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except OSError as e:
        return {"arrêté": False, "raison": str(e)}
    _set(statut="arrêté à la demande", etape="arrêt")
    return {"arrêté": True}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    run_all()
