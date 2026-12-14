from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from src.db import get_connection, init_db
from src.portfolio import get_snapshot
from src.risk_rules import target_reached


def setup_db(tmp_path: Path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    return get_connection(db_path)


def test_target_reached_for_cash_after_profit(tmp_path):
    # simple scenario: cash exceeds target (e.g. after sell/profit) should be detected
    conn = setup_db(tmp_path)
    # simulate cash increase directly via deposit for deterministic check
    conn.execute("UPDATE portfolio_state SET cash='120.00' WHERE id=1")
    snap = get_snapshot(conn, "TEST", current_price=Decimal("100"))
    assert target_reached("cash_value", Decimal("100"), total_value=snap.total_value, cash=snap.cash)
    conn.close()
