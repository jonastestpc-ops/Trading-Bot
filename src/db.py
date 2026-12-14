from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any, Iterable

from .utils import utc_now_iso

DEFAULT_DB_PATH = Path("data/paper_trading.db")


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS portfolio_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    start_cash TEXT NOT NULL,
    cash TEXT NOT NULL,
    realized_pnl TEXT NOT NULL,
    fees_paid TEXT NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0,
    stop_requested INTEGER NOT NULL DEFAULT 0,
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    bot_status TEXT NOT NULL DEFAULT 'Simulation aktiv',
    status_reason TEXT NOT NULL DEFAULT '',
    target_mode TEXT NOT NULL DEFAULT 'portfolio_value',
    target_value TEXT,
    target_action TEXT NOT NULL DEFAULT 'pause_new_buys',
    protect_amount TEXT,
    last_price TEXT,
    last_price_ts TEXT,
    last_update_ts TEXT
);

CREATE TABLE IF NOT EXISTS deposits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL, -- deposit | withdrawal
    amount TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT PRIMARY KEY,
    quantity TEXT NOT NULL,
    avg_cost TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL, -- BUY | SELL
    quantity TEXT NOT NULL,
    price TEXT NOT NULL,
    gross_value TEXT NOT NULL,
    fee TEXT NOT NULL,
    slippage_cost TEXT NOT NULL,
    cash_after TEXT NOT NULL,
    position_qty_after TEXT NOT NULL,
    realized_pnl_after TEXT NOT NULL,
    strategy TEXT NOT NULL,
    reason TEXT NOT NULL,
    signal_time TEXT,
    execution_time TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    details TEXT
);

CREATE TABLE IF NOT EXISTS equity_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price TEXT NOT NULL,
    cash TEXT NOT NULL,
    position_value TEXT NOT NULL,
    total_value TEXT NOT NULL,
    drawdown_pct REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS release_gate_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    reasons TEXT NOT NULL,
    report TEXT NOT NULL,
    fingerprint TEXT NOT NULL
);
"""


def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path_or_conn: Path | str | sqlite3.Connection = DEFAULT_DB_PATH) -> None:
    """Initializes schema/state. Accepts a DB path or an existing sqlite3 connection."""
    if isinstance(db_path_or_conn, sqlite3.Connection):
        conn = db_path_or_conn
        conn.executescript(SCHEMA_SQL)
        _migrate_portfolio_state(conn)
        cur = conn.execute("SELECT COUNT(*) AS c FROM portfolio_state WHERE id = 1")
        if cur.fetchone()["c"] == 0:
            conn.execute(
                """
                INSERT INTO portfolio_state (
                    id, start_cash, cash, realized_pnl, fees_paid, paused, bot_status, status_reason,
                    target_mode, target_value, target_action, protect_amount, last_price, last_price_ts, last_update_ts
                ) VALUES (1, '1000.00', '1000.00', '0.00', '0.00', 1, 'pausiert', 'Initialzustand (Simulation).',
                          'portfolio_value', NULL, 'pause_new_buys', NULL, NULL, NULL, ?)
                """,
                (utc_now_iso(),),
            )
        conn.commit()
        return

    db_path = Path(db_path_or_conn)
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_portfolio_state(conn)
        cur = conn.execute("SELECT COUNT(*) AS c FROM portfolio_state WHERE id = 1")
        if cur.fetchone()["c"] == 0:
            conn.execute(
                """
                INSERT INTO portfolio_state (
                    id, start_cash, cash, realized_pnl, fees_paid, paused, bot_status, status_reason,
                    target_mode, target_value, target_action, protect_amount, last_price, last_price_ts, last_update_ts
                ) VALUES (1, '1000.00', '1000.00', '0.00', '0.00', 1, 'pausiert', 'Initialzustand (Simulation).',
                          'portfolio_value', NULL, 'pause_new_buys', NULL, NULL, NULL, ?)
                """,
                (utc_now_iso(),),
            )
        conn.commit()


def _migrate_portfolio_state(conn: sqlite3.Connection) -> None:
    """Add safe run-control columns to existing local databases."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(portfolio_state)")}
    migrations = {
        "stop_requested": "INTEGER NOT NULL DEFAULT 0",
        "progress_current": "INTEGER NOT NULL DEFAULT 0",
        "progress_total": "INTEGER NOT NULL DEFAULT 0",
    }
    for name, declaration in migrations.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE portfolio_state ADD COLUMN {name} {declaration}")


def fetch_one(conn: sqlite3.Connection, query: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
    row = conn.execute(query, tuple(params)).fetchone()
    return dict(row) if row else None


def fetch_all(conn: sqlite3.Connection, query: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    rows = conn.execute(query, tuple(params)).fetchall()
    return [dict(r) for r in rows]


def log_event(
    conn: sqlite3.Connection,
    event_type: str,
    message: str,
    *,
    level: str = "INFO",
    details: str | None = None,
    ts: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (ts, level, event_type, message, details) VALUES (?, ?, ?, ?, ?)",
        (ts or utc_now_iso(), level, event_type, message, details),
    )


def reset_portfolio(conn: sqlite3.Connection, start_cash: str = "1000.00") -> None:
    # Keep the reset inside the caller's transaction. executescript() commits
    # pending SQLite work implicitly, which could leave a partial reset if a
    # later statement fails.
    for table in ("deposits", "positions", "trades", "events", "equity_history"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute(
        """
        UPDATE portfolio_state
        SET start_cash=?, cash=?, realized_pnl='0.00', fees_paid='0.00', paused=1,
            stop_requested=0, progress_current=0, progress_total=0,
            bot_status='pausiert', status_reason='Paper-Portfolio wurde zurueckgesetzt.',
            target_mode='portfolio_value', target_value=NULL, target_action='pause_new_buys',
            protect_amount=NULL, last_price=NULL, last_price_ts=NULL, last_update_ts=?
        WHERE id=1
        """,
        (start_cash, start_cash, utc_now_iso()),
    )
    log_event(conn, "reset", "Paper-Portfolio wurde zurueckgesetzt (virtuell).", level="WARN")
