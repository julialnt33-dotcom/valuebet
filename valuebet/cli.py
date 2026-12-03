"""Ligne de commande.

  python -m valuebet.cli demo                 # base de démonstration (données fictives)
  python -m valuebet.cli prepare              # historique + entraînement des modèles
  python -m valuebet.cli odds                 # cotes Betclic + Pinnacle
  python -m valuebet.cli select               # calcul des 3 volets
  python -m valuebet.cli post                 # résultats, règlement, apprentissage
  python -m valuebet.cli all                  # prepare + odds + select + post
  python -m valuebet.cli daily                # cycle quotidien complet + rapport du jour
  python -m valuebet.cli extended             # explorer les petites compétitions maintenant
  python -m valuebet.cli backtest F1 E0       # backtest sur Ligue 1 et Premier League
  python -m valuebet.cli rollback soccer_epl  # revenir à la version précédente du modèle
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

from . import db, pipeline
from .api import apply_user_settings
from .config import settings


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not argv:
        print(__doc__)
        return
    cmd, args = argv[0], argv[1:]
    if cmd == "demo":
        p = Path(settings.db_path)
        if p.exists():
            p.unlink()
        from .demo import seed
        with db.session() as con:
            print(json.dumps(seed(con), indent=2, ensure_ascii=False))
        return
    if cmd == "backtest":
        from .backtest import BTParams, run
        from .sources import football_data
        for code in args or ["F1"]:
            football_data.download(code)
            r = run(football_data.load(code), BTParams(league_codes=[code]))
            if "error" in r:
                print(code, r["error"]); continue
            s = r["summary"]; s.pop("curve")
            print(f"\n=== {code} ===\n" + json.dumps({"résumé": s, "qualité": r["quality"]}, indent=2, ensure_ascii=False))
        return
    with db.session() as con:
        apply_user_settings(con)
        api = None
        if cmd in ("odds", "post", "all", "daily", "extended") and settings.odds_api_key:
            from .sources.odds_api import OddsAPI
            api = OddsAPI()
        if cmd in ("prepare", "all"):
            print("prepare", pipeline.cycle_prepare(con))
        if cmd in ("odds", "all"):
            if api is None:
                sys.exit("ODDS_API_KEY manquante dans .env")
            print("odds", pipeline.cycle_odds(con, api))
        if cmd in ("select", "all"):
            print("select", pipeline.cycle_select(con))
        if cmd in ("post", "all"):
            print("post", pipeline.cycle_post(con, api))
        if cmd == "daily":
            print(json.dumps(pipeline.run_daily(con, api), indent=2, ensure_ascii=False, default=str))
        if cmd == "extended":
            print("extended", pipeline.cycle_extended(con, api, force=True))
        if cmd == "rollback":
            print("rollback", pipeline.rollback_model(con, args[0]))


if __name__ == "__main__":
    main(sys.argv[1:])
