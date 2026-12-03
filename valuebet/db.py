"""Stockage SQLite (aucun serveur à installer). Le schéma est compatible PostgreSQL/TimescaleDB :
la table odds_snapshots est une série temporelle en ajout seul, prête à devenir une hypertable."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, commence_time TEXT,
  completed INTEGER DEFAULT 0, home_score INTEGER, away_score INTEGER,
  source TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS odds_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, bookmaker TEXT, market TEXT,
  selection TEXT, line REAL, price REAL, fetched_at TEXT, source TEXT
);
CREATE INDEX IF NOT EXISTS ix_snap ON odds_snapshots(event_id, bookmaker, market, selection, line, fetched_at);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, started_at TEXT, finished_at TEXT,
  n_events INTEGER, n_candidates INTEGER, n_selected INTEGER, quota_remaining INTEGER, notes TEXT
);
CREATE TABLE IF NOT EXISTS predictions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, created_at TEXT, event_id TEXT, league TEXT,
  market TEXT, selection TEXT, line REAL, label TEXT, odds REAL, odds_initial REAL, odds_fetched_at TEXT,
  prob REAL, prob_model REAL, prob_sharp REAL, prob_book_norm REAL, fair_odds REAL, value REAL,
  value_low REAL, score REAL, confidence TEXT, data_quality TEXT, n_matches INTEGER, exploitable INTEGER,
  rank_errors INTEGER, rank_value INTEGER, recommended INTEGER DEFAULT 0, stake REAL,
  model_version TEXT, details TEXT,
  closing_odds REAL, closing_fair_prob REAL, clv REAL, result REAL, pnl REAL, unit_pnl REAL, settled_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_pred_run ON predictions(run_id);
CREATE INDEX IF NOT EXISTS ix_pred_event ON predictions(event_id);
CREATE TABLE IF NOT EXISTS models (
  league TEXT, version TEXT, created_at TEXT, params TEXT, metrics TEXT, active INTEGER DEFAULT 1,
  PRIMARY KEY (league, version, created_at)
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS odds_moves (
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, market TEXT, selection TEXT, line REAL,
  kind TEXT, price_from REAL, price_to REAL, detected_at TEXT, detail TEXT,
  UNIQUE(event_id, market, selection, line, kind, price_to)
);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, kind TEXT, event_id TEXT, label TEXT,
  message TEXT, dedupe TEXT UNIQUE, sent INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS real_bets (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, prediction_id INTEGER, event_id TEXT,
  market TEXT, selection TEXT, line REAL, label TEXT, odds_taken REAL, stake REAL,
  result REAL, pnl REAL, settled_at TEXT, note TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).replace(microsecond=0).isoformat()


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or settings.db_path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    # WAL : le flux temps réel écrit pendant que le site et le planificateur lisent, sans blocage
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def _migrate(con) -> None:
    """Ajoute les colonnes apparues après la création de la base (sans perte de données)."""
    for table, col, typ in (("predictions", "bookmaker", "TEXT"), ("predictions", "stake_pct", "REAL"),
                            ("real_bets", "bookmaker", "TEXT"), ("alerts", "title", "TEXT")):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            if col == "bookmaker":
                con.execute(f"UPDATE {table} SET bookmaker='betclic_fr' WHERE bookmaker IS NULL")
    con.commit()


@contextmanager
def session(path: str | None = None):
    con = connect(path)
    try:
        yield con
        con.commit()
    finally:
        con.close()


def kv_get(con, key: str, default=None):
    row = con.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def kv_set(con, key: str, value) -> None:
    con.execute("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)))


def rows(con, sql: str, params=()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, params).fetchall()]
