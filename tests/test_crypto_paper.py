from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd
import pytest

from src.crypto_paper import CryptoPaperConfig, run_crypto_paper_backtest, save_crypto_paper_result
import src.crypto_paper as paper_module


def make_market(*, gap_day: int | None = None, length: int = 90) -> pd.DataFrame:
    close = 100.0 + np.arange(length) * 0.01
    open_price = close.copy()
    high = close + 0.1
    low = close - 0.1
    if gap_day is not None:
        open_price[gap_day] = close[gap_day] = 80.0
        high[gap_day] = 80.1
        low[gap_day] = 79.9
    return pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=length, freq="D", tz="UTC"),
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "volume": np.full(length, 10_000.0),
    })


def signals_on_day_60(monkeypatch):
    signal_day = pd.Timestamp("2025-03-02", tz="UTC")  # index 60
    monkeypatch.setattr(paper_module, "_entry_signal", lambda row: pd.Timestamp(row["timestamp"]) == signal_day)
    monkeypatch.setattr(paper_module, "_exit_signal", lambda row: False)
    return signal_day


def test_entry_uses_next_open_and_stays_within_position_cap(monkeypatch):
    signal_day = signals_on_day_60(monkeypatch)
    candles = make_market()
    result = run_crypto_paper_backtest(
        {"bitcoin": ("BTCUSDT", candles)},
        liquidity_usd={"bitcoin": 2_000_000},
        config=CryptoPaperConfig(fee_pct=0, slippage_pct=0),
    )

    buy = result.trades.iloc[0]
    assert buy["side"] == "BUY"
    assert pd.Timestamp(buy["signal_timestamp_utc"]) == signal_day
    assert pd.Timestamp(buy["execution_timestamp_utc"]) == candles.iloc[61]["timestamp"]
    assert buy["price_quote"] == candles.iloc[61]["open"]
    assert buy["gross_value_quote"] <= 35.0
    assert result.metrics["open_positions"] == 1


def test_top_three_position_limit_and_minimum_liquidity(monkeypatch):
    signal_day = signals_on_day_60(monkeypatch)
    del signal_day
    candles = make_market()
    markets = {f"coin{i}": (f"COIN{i}USDT", candles) for i in range(4)}
    liquidity = {f"coin{i}": 2_000_000 for i in range(3)} | {"coin3": 999_999}
    result = run_crypto_paper_backtest(markets, liquidity_usd=liquidity)

    buys = result.trades[result.trades["side"] == "BUY"]
    assert len(buys) <= 3
    assert buys["pair"].nunique() <= 3
    assert result.metrics["open_positions"] <= 3
    assert "COIN3USDT" not in set(buys["pair"])


def test_gap_through_stop_is_recorded_and_trips_daily_kill_switch(monkeypatch):
    signals_on_day_60(monkeypatch)
    candles = make_market(gap_day=62)
    markets = {f"coin{i}": (f"COIN{i}USDT", candles) for i in range(3)}
    liquidity = {key: 2_000_000 for key in markets}
    result = run_crypto_paper_backtest(markets, liquidity_usd=liquidity)

    sells = result.trades[result.trades["side"] == "SELL"]
    assert len(sells) == 3
    assert all("Kurslücke" in note for note in sells["note"])
    assert result.metrics["kill_switch_triggered"]
    assert "Tagesverlustlimit" in result.kill_switch_reason
    assert result.metrics["trades_count"] == 6


def test_appreciated_position_is_trimmed_to_coin_allocation_cap(monkeypatch):
    signals_on_day_60(monkeypatch)
    candles = make_market()
    candles.loc[62, ["open", "high", "low", "close"]] = [200.0, 200.1, 199.9, 200.0]
    result = run_crypto_paper_backtest(
        {"bitcoin": ("BTCUSDT", candles)},
        liquidity_usd={"bitcoin": 2_000_000},
        config=CryptoPaperConfig(fee_pct=0, slippage_pct=0),
    )
    trims = result.trades[result.trades["note"].str.startswith("Positionslimit")]

    assert len(trims) == 1
    assert trims.iloc[0]["side"] == "SELL"
    assert result.metrics["open_positions"] == 1
    last_equity = result.equity.iloc[-1]
    assert last_equity["exposure_quote"] <= last_equity["total_equity_quote"] * 0.35 + 1e-6


def test_invalid_ohlc_and_unsafe_risk_configuration_are_rejected(monkeypatch):
    signals_on_day_60(monkeypatch)
    candles = make_market()
    candles.loc[5, "high"] = candles.loc[5, "low"] - 1
    with pytest.raises(ValueError, match="widersprüchlich"):
        run_crypto_paper_backtest({"btc": ("BTCUSDT", candles)}, liquidity_usd={"btc": 2_000_000})

    with pytest.raises(ValueError, match="höchstens 1 %"):
        run_crypto_paper_backtest(
            {"btc": ("BTCUSDT", make_market())},
            liquidity_usd={"btc": 2_000_000},
            config=CryptoPaperConfig(risk_per_trade_pct=0.02),
        )


def test_stale_signal_after_candle_gap_does_not_open_position(monkeypatch):
    signals_on_day_60(monkeypatch)
    candles = make_market().drop(index=61).reset_index(drop=True)
    result = run_crypto_paper_backtest(
        {"bitcoin": ("BTCUSDT", candles)},
        liquidity_usd={"bitcoin": 2_000_000},
        config=CryptoPaperConfig(fee_pct=0, slippage_pct=0),
    )
    assert result.trades.empty


def test_run_trade_and_equity_audit_are_persisted_locally(monkeypatch):
    signals_on_day_60(monkeypatch)
    result = run_crypto_paper_backtest(
        {"bitcoin": ("BTCUSDT", make_market())},
        liquidity_usd={"bitcoin": 2_000_000},
    )
    conn = sqlite3.connect(":memory:")
    save_crypto_paper_result(conn, result)
    run = conn.execute("SELECT run_id, quote_currency, trade_count FROM crypto_paper_runs").fetchone()
    trade_count = conn.execute("SELECT COUNT(*) FROM crypto_paper_trades WHERE mode='paper'").fetchone()[0]
    order_ids = conn.execute("SELECT order_id FROM crypto_paper_trades").fetchall()
    equity_count = conn.execute("SELECT COUNT(*) FROM crypto_paper_equity").fetchone()[0]
    assert run == (result.run_id, "USDT", result.metrics["trades_count"])
    assert trade_count == result.metrics["trades_count"]
    assert len({row[0] for row in order_ids}) == trade_count
    assert equity_count == len(result.equity)
    conn.close()
