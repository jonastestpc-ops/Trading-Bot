from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import sqlite3

import pytest

from src.db import get_connection, init_db, reset_portfolio
from src.portfolio import execute_buy, execute_sell, get_snapshot, list_deposits, record_deposit


def setup_db(tmp_path: Path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    conn = get_connection(db_path)
    return conn


def test_deposit_withdraw_and_snapshot(tmp_path):
    conn = setup_db(tmp_path)
    snap0 = get_snapshot(conn, "TEST", current_price=Decimal("100"))
    assert snap0.cash == Decimal("1000.00")

    dep = record_deposit(conn, Decimal("10.00"), kind="deposit")
    assert dep["cash_before"] == Decimal("1000.00")
    assert dep["cash_after"] == Decimal("1010.00")

    wd = record_deposit(conn, Decimal("5.00"), kind="withdrawal")
    assert wd["cash_after"] == Decimal("1005.00")

    snap = get_snapshot(conn, "TEST", current_price=Decimal("100"))
    assert snap.cash == Decimal("1005.00")
    conn.close()


def test_buy_sell_updates_cash_position_and_realized_pnl(tmp_path):
    conn = setup_db(tmp_path)
    # buy 1 unit at 100 with fee 1 and slippage 0.5
    execute_buy(conn, symbol="TEST", ts="2024-01-01T00:00:00+00:00", price=Decimal("100"), quantity=Decimal("1"),
                fee=Decimal("1"), slippage_cost=Decimal("0.5"), strategy="test", reason="buy")
    snap = get_snapshot(conn, "TEST", current_price=Decimal("110"))
    assert snap.cash == Decimal("898.50")
    assert snap.position_qty == Decimal("1.000000")
    assert snap.position_value == Decimal("110")
    assert snap.unrealized_pnl == Decimal("8.50")  # 110 - (100 + 1 + 0.5)

    execute_sell(conn, symbol="TEST", ts="2024-01-02T00:00:00+00:00", price=Decimal("120"), quantity=Decimal("1"),
                 fee=Decimal("1"), slippage_cost=Decimal("0.5"), strategy="test", reason="sell")
    snap2 = get_snapshot(conn, "TEST", current_price=Decimal("120"))
    assert snap2.position_qty == Decimal("0")
    # cash: 898.5 + 120 - 1 - 0.5 = 1017.0
    assert snap2.cash == Decimal("1017.00")
    # realized: net proceeds 118.5 - cost basis 101.5 = 17.0
    assert snap2.realized_pnl == Decimal("17.00")
    conn.close()


def test_cannot_buy_or_withdraw_beyond_cash(tmp_path):
    conn = setup_db(tmp_path)
    try:
        execute_buy(conn, symbol="TEST", ts="2024-01-01T00:00:00+00:00", price=Decimal("2000"), quantity=Decimal("1"),
                    fee=Decimal("0"), slippage_cost=Decimal("0"), strategy="test", reason="buy")
        assert False, "Expected ValueError"
    except ValueError as e:
        assert "Unzureichendes" in str(e)

    try:
        record_deposit(conn, Decimal("5000"), kind="withdrawal")
        assert False, "Expected ValueError"
    except ValueError as e:
        assert "nicht genuegend" in str(e)
    conn.close()


def test_reset_can_be_rolled_back_as_one_transaction(tmp_path):
    conn = setup_db(tmp_path)
    record_deposit(conn, Decimal("10.00"), kind="deposit")
    conn.commit()

    conn.execute("BEGIN")
    reset_portfolio(conn)
    conn.rollback()

    snap = get_snapshot(conn, "TEST", current_price=Decimal("100"))
    assert snap.cash == Decimal("1010.00")
    assert len(list_deposits(conn)) == 1
    conn.close()


def test_existing_database_is_migrated_without_losing_cash(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE portfolio_state (
            id INTEGER PRIMARY KEY, start_cash TEXT NOT NULL, cash TEXT NOT NULL,
            realized_pnl TEXT NOT NULL, fees_paid TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0,
            bot_status TEXT NOT NULL, status_reason TEXT NOT NULL, target_mode TEXT NOT NULL,
            target_value TEXT, target_action TEXT NOT NULL, protect_amount TEXT,
            last_price TEXT, last_price_ts TEXT, last_update_ts TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO portfolio_state VALUES
        (1, '1000.00', '1234.56', '0.00', '0.00', 1, 'pausiert', 'legacy',
         'portfolio_value', NULL, 'pause_new_buys', NULL, NULL, NULL, NULL)"""
    )
    conn.commit()

    init_db(conn)

    state = conn.execute("SELECT * FROM portfolio_state WHERE id=1").fetchone()
    assert state["cash"] == "1234.56"
    assert state["stop_requested"] == 0
    assert state["progress_total"] == 0
    conn.close()


def test_buy_rejects_negative_costs_and_zero_rounded_quantity(tmp_path):
    conn = setup_db(tmp_path)
    with pytest.raises(ValueError, match="nicht negativ"):
        execute_buy(
            conn, symbol="TEST", ts="2024-01-01T00:00:00+00:00", price=Decimal("10"),
            quantity=Decimal("1"), fee=Decimal("-1"), slippage_cost=Decimal("0"),
            strategy="test", reason="invalid fee",
        )
    with pytest.raises(ValueError, match="Kaufmenge"):
        execute_buy(
            conn, symbol="TEST", ts="2024-01-01T00:00:00+00:00", price=Decimal("10"),
            quantity=Decimal("0.0000004"), fee=Decimal("0"), slippage_cost=Decimal("0"),
            strategy="test", reason="too small",
        )
    assert get_snapshot(conn, "TEST", current_price=Decimal("10")).cash == Decimal("1000.00")
    conn.close()
