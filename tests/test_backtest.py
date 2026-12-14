from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from threading import Event, Thread
import time

import pandas as pd
import pytest

from src.backtest import BacktestConfig, run_backtest
from src.db import get_connection, init_db
from src.portfolio import get_snapshot, list_trades
from src.portfolio import get_state, set_status
import src.backtest as backtest_module


def make_df():
    # rising then falling to test target reached and post-target behavior
    prices = [10, 11, 12, 13, 14, 15, 14, 13]
    return pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=len(prices), freq="D", tz="UTC"),
        "open": prices,
        "high": [p + 0.2 for p in prices],
        "low": [p - 0.2 for p in prices],
        "close": prices,
        "volume": [1000] * len(prices),
    })


def setup_db(tmp_path: Path):
    db = tmp_path / "t.db"
    init_db(db)
    return get_connection(db)


def test_backtest_executes_next_bar_and_applies_fees_and_slippage(tmp_path):
    conn = setup_db(tmp_path)
    df = make_df()
    cfg = BacktestConfig(
        symbol="TEST",
        strategy="buy_and_hold",
        start_index=0,
        max_position_pct=1.0,
        max_order_value=Decimal("1000"),
        fee_pct=0.01,
        slippage_pct=0.01,
        target_value=None,
    )
    result = run_backtest(conn, df, cfg, data_is_fresh=True)
    trades = list_trades(conn)
    assert result.trades_count >= 1
    assert len(trades) >= 1
    buy = [t for t in trades if t["side"] == "BUY"][0]
    # signal at bar 0 close 10, execution at bar 1 open 11
    assert buy["signal_time"].startswith("2024-01-01")
    assert buy["execution_time"].startswith("2024-01-02")
    assert Decimal(buy["price"]) == Decimal("11.00")
    assert Decimal(buy["fee"]) > 0
    assert Decimal(buy["slippage_cost"]) > 0
    conn.close()


def test_target_reached_stops_new_buys_but_allows_managed_sell(tmp_path):
    # Construct data where a buy happens, target is reached, then a downward crossover triggers a sell
    # while "manage_positions_only" prevents new buys.
    prices = [10, 9, 8, 9, 10, 11, 12, 11, 9, 8, 7]
    df = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=len(prices), freq="D", tz="UTC"),
        "open": prices,
        "high": [p + 1 for p in prices],
        "low": [p - 1 for p in prices],
        "close": prices,
        "volume": [1000] * len(prices),
    })
    conn = setup_db(tmp_path)
    cfg = BacktestConfig(
        symbol="TEST",
        strategy="sma_crossover",
        short_window=2,
        long_window=3,
        start_index=0,
        max_position_pct=1.0,
        max_order_value=Decimal("2000"),
        fee_pct=0.0,
        slippage_pct=0.0,
        target_mode="portfolio_value",
        target_value=Decimal("1005"),  # reached after the position gains value
        target_action="manage_positions_only",
    )
    run_backtest(conn, df, cfg, data_is_fresh=True)
    trades = pd.DataFrame(list_trades(conn))
    # should have at most one buy (no new buys after target) and may have a sell
    buys = trades[trades["side"] == "BUY"] if not trades.empty else pd.DataFrame()
    sells = trades[trades["side"] == "SELL"] if not trades.empty else pd.DataFrame()
    assert len(buys) <= 1
    # in manage mode sell is allowed; with this series a crossover down should happen
    assert len(sells) >= 1
    snap = get_snapshot(conn, "TEST", current_price=Decimal("7"))
    assert snap.position_qty == 0
    conn.close()


def test_sell_all_target_requires_explicit_confirmation(tmp_path):
    conn = setup_db(tmp_path)
    cfg = BacktestConfig(
        symbol="TEST",
        strategy="buy_and_hold",
        target_value=Decimal("100"),
        target_action="simulate_sell_all",
        allow_sell_all_on_target=False,
    )

    with pytest.raises(ValueError, match="ausdrueckliche Bestaetigung"):
        run_backtest(conn, make_df(), cfg)

    assert list_trades(conn) == []
    conn.close()


def test_live_execution_mode_is_rejected_before_any_order(tmp_path):
    conn = setup_db(tmp_path)
    cfg = BacktestConfig(symbol="TEST", strategy="buy_and_hold", execution_mode="live")

    with pytest.raises(ValueError, match="Wallet-/Live-Ausführung ist gesperrt"):
        run_backtest(conn, make_df(), cfg)

    assert list_trades(conn) == []
    conn.close()


def test_cash_reserve_is_preserved_after_simulated_buy(tmp_path):
    conn = setup_db(tmp_path)
    cfg = BacktestConfig(
        symbol="TEST",
        strategy="buy_and_hold",
        start_index=0,
        max_position_pct=1.0,
        max_order_value=Decimal("1000"),
        protect_amount=Decimal("995.00"),
        target_value=None,
    )

    run_backtest(conn, make_df(), cfg)

    assert get_snapshot(conn, "TEST", current_price=Decimal("11")).cash >= Decimal("995.00")
    conn.close()


def _long_df():
    df = pd.concat([make_df()] * 30, ignore_index=True)
    df["timestamp"] = pd.date_range("2024-01-01", periods=len(df), freq="D", tz="UTC")
    return df


def _start_controlled_run(db_path: Path, df: pd.DataFrame, monkeypatch):
    original_signal = backtest_module._strategy_signal

    def slower_signal(*args, **kwargs):
        Event().wait(0.01)
        return original_signal(*args, **kwargs)

    monkeypatch.setattr(backtest_module, "_strategy_signal", slower_signal)
    results = []
    errors = []

    def run():
        worker_conn = get_connection(db_path)
        try:
            results.append(run_backtest(worker_conn, df, BacktestConfig(strategy="buy_and_hold")))
        except Exception as exc:  # surfaced in the test thread
            errors.append(exc)
        finally:
            worker_conn.close()

    thread = Thread(target=run, daemon=True)
    thread.start()
    return thread, results, errors


def _wait_for_progress(conn, thread):
    deadline = time.monotonic() + 5
    while thread.is_alive() and time.monotonic() < deadline:
        if int(get_state(conn).get("progress_current", 0)) >= 2:
            return
        Event().wait(0.01)
    raise AssertionError("Simulation made no measurable progress")


def test_backtest_pause_and_resume_are_cooperative(tmp_path, monkeypatch):
    db_path = tmp_path / "pause.db"
    init_db(db_path)
    ui_conn = get_connection(db_path)
    thread, results, errors = _start_controlled_run(db_path, _long_df(), monkeypatch)
    _wait_for_progress(ui_conn, thread)

    set_status(ui_conn, "pausiert", "test pause", paused=True)
    ui_conn.commit()
    Event().wait(0.35)
    paused_progress = int(get_state(ui_conn)["progress_current"])
    Event().wait(0.25)
    assert int(get_state(ui_conn)["progress_current"]) == paused_progress

    set_status(ui_conn, "Simulation aktiv", "test resume", paused=False)
    ui_conn.commit()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert not errors
    assert results and results[0].final_status == "pausiert"
    ui_conn.close()


def test_backtest_stop_request_ends_the_worker(tmp_path, monkeypatch):
    db_path = tmp_path / "stop.db"
    init_db(db_path)
    ui_conn = get_connection(db_path)
    thread, results, errors = _start_controlled_run(db_path, _long_df(), monkeypatch)
    _wait_for_progress(ui_conn, thread)

    set_status(ui_conn, "gestoppt", "test stop", paused=True, stop_requested=True)
    ui_conn.commit()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert not errors
    assert results and results[0].final_status == "gestoppt"
    assert get_state(ui_conn)["stop_requested"] == 0
    ui_conn.close()
