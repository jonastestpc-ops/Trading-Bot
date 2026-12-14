"""Phase 5: strict, stored release gate and no live-order authorization by itself."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import tempfile

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.backtest import BacktestConfig
import src.app as app_module
import src.ui_common as ui_common
import src.ui_historical as ui_historical
from src.db import get_connection, init_db
from src.execution import LiveTradingBlocked, create_execution_adapter
from src.live.config import LIVE_CONFIRMATION_PHRASE, LiveConfig
from src.live.gates import evaluate_gates
from src.live.release_gate import (
    ReleaseEvidence,
    ReleaseGateResult,
    evaluate_release_gate,
    evaluate_release_gate_from_backtest,
)
from src.live.release_gate_store import load_latest_release_gate_report, save_release_gate_report

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "app.py"


def _trades(*, pnl: float = 10.0) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for index in range(100):
        rows.append(
            {
                "side": "SELL",
                "execution_time": f"2026-02-{index + 1:02d}T00:00:00+00:00",
                "realized_pnl_after": -5.0 if index == 50 else pnl * (index + 1),
                "fee": 0.1,
                "slippage_cost": 0.05,
            }
        )
        rows.append(
            {
                "side": "BUY",
                "execution_time": f"2026-02-{index + 1:02d}T01:00:00+00:00",
                "realized_pnl_after": 0.0,
                "fee": 0.1,
                "slippage_cost": 0.05,
            }
        )
    return rows


def _evidence(**overrides: object) -> ReleaseEvidence:
    curve = pd.DataFrame(
        {
            "ts": [f"2026-02-{day:02d}T00:00:00+00:00" for day in range(1, 29)],
            "total_value": [1000.0 + day * 2 for day in range(1, 29)],
        }
    )
    base = ReleaseEvidence(
        start_cash=Decimal("1000"),
        train_rows=200,
        test_rows=120,
        split_ts="2026-02-01T00:00:00+00:00",
        parameters_locked_before_test=True,
        execution_lag_bars=1,
        fee_pct=Decimal("0.001"),
        slippage_pct=Decimal("0.0005"),
        config_fingerprint="abc123",
        strategy="sma_crossover",
        equity_curve=curve,
        trades=_trades(),
    )
    return replace(base, **overrides)


def test_release_gate_uses_strict_oos_criteria() -> None:
    passed = evaluate_release_gate(_evidence())
    assert passed.passed, passed.reasons
    assert passed.report["metrics"]["completed_sells"] == 100

    missing = evaluate_release_gate(
        _evidence(train_rows=10, test_rows=10, execution_lag_bars=0, config_fingerprint="")
    )
    assert not missing.passed
    joined = " ".join(missing.reasons)
    assert "Trainingszeilen" in joined
    assert "Look-ahead" in joined
    assert "Fingerabdruck" in joined

    declining = pd.DataFrame(
        {
            "ts": [f"2026-02-{day:02d}T00:00:00+00:00" for day in range(1, 29)],
            "total_value": [1000.0 - day * 2 for day in range(1, 29)],
        }
    )
    bad_economics = evaluate_release_gate(
        _evidence(
            trades=_trades(pnl=-1),
            equity_curve=declining,
            parameters_locked_before_test=False,
        )
    )
    assert not bad_economics.passed
    joined = " ".join(bad_economics.reasons)
    assert "Nettogewinn" in joined
    assert "fixiert" in joined

    no_costs = evaluate_release_gate(
        _evidence(fee_pct=Decimal("0"), slippage_pct=Decimal("0"))
    )
    assert not no_costs.passed
    assert any("Gebuehren" in reason for reason in no_costs.reasons)

    assert not evaluate_release_gate(None).passed


def test_gate_reads_latest_stored_report_and_never_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "gate.db"
        conn = get_connection(db_path)
        init_db(conn)
        monkeypatch.setenv("PAPER_TRADING_DB_PATH", str(db_path))
        live_cfg = LiveConfig(
            mode="live",
            capital_limit_eur=Decimal("50"),
            confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
        )
        assert not evaluate_gates(live_cfg).allowed

        failed = evaluate_release_gate(None)
        save_release_gate_report(conn, failed)
        stored = load_latest_release_gate_report()
        assert stored is not None and not stored.passed

        passed = evaluate_release_gate(_evidence())
        save_release_gate_report(conn, passed)
        stored = load_latest_release_gate_report()
        assert stored is not None and stored.passed

        monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
        assert evaluate_gates(live_cfg).allowed
        monkeypatch.delenv("LIVE_TRADING_ENABLED")
        conn.close()
        import gc

        gc.collect()


def test_isolated_oos_evaluation_does_not_touch_paper_database() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        main_path = root / "paper.db"
        main = get_connection(main_path)
        init_db(main)
        before = main.execute("SELECT COUNT(*) FROM trades").fetchone()[0]

        timestamps = pd.date_range("2026-01-01", periods=220, freq="D", tz="UTC")
        prices = [100.0 + (index % 30) for index in range(len(timestamps))]
        df = pd.DataFrame(
            {
                "timestamp": [ts.isoformat() for ts in timestamps],
                "open": prices,
                "high": [price + 1 for price in prices],
                "low": [price - 1 for price in prices],
                "close": prices,
                "volume": [1_000_000] * len(prices),
            }
        )
        config = BacktestConfig(symbol="TEST", strategy="sma_crossover", short_window=5, long_window=15)

        result = evaluate_release_gate_from_backtest(
            main,
            df,
            config,
            split_index=80,
            parameters_locked_before_test=True,
            start_cash=Decimal("1000"),
        )
        after = main.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        assert isinstance(result, ReleaseGateResult)
        assert after == before
        assert result.report["evidence"]["test_rows"] == 139
        main.close()


def test_passed_gate_alone_does_not_enable_live_orders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    monkeypatch.setattr(
        "src.live.gates.evaluate_release_gate",
        lambda: ReleaseGateResult(True, (), {"status": "bestanden"}),
    )
    cfg = LiveConfig(
        mode="live",
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
    )
    with pytest.raises(LiveTradingBlocked, match="Phase-6|UI-Bestaetigung|Phase 6"):
        create_execution_adapter("live", object(), config=cfg)


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db_path = root / "paper_trading.db"
        monkeypatch.setenv("PAPER_TRADING_DB_PATH", str(db_path))
        for module in (app_module, ui_common, ui_historical):
            monkeypatch.setattr(module, "DB_PATH", db_path, raising=False)
        conn = get_connection(db_path)
        init_db(conn)
        conn.close()
        yield AppTest.from_file(str(APP_PATH), default_timeout=30)


def test_dashboard_shows_release_gate_without_live_controls(at: AppTest) -> None:
    at.run()
    assert not at.exception
    assert not at.error
    keys = {
        str(getattr(widget, "key", "") or "")
        for widget in list(at.button) + list(at.text_input) + list(at.checkbox)
    }
    assert "gate_evaluate_button" in keys
    banned = ("live_trading", "enable_live", "api_key", "api_secret", "wallet", "seed")
    assert not [key for key in keys if any(term in key.lower() for term in banned)]
