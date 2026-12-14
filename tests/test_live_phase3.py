"""Phase 3: independent deterministic risk layer and file-based kill switch."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import src.app as app_module
import src.ui_common as ui_common
import src.ui_crypto as ui_crypto
import src.ui_historical as ui_historical
import src.ui_risk as ui_risk
from src.execution import ExecutionOrder, LiveTradingBlocked, create_execution_adapter
from src.live.adapter import create_ccxt_adapter, create_guarded_ccxt_adapter
from src.live.config import LIVE_CONFIRMATION_PHRASE, LiveConfig
from src.live.kill_switch import (
    KILL_RESET_PHRASE,
    activate_kill_switch,
    is_kill_active,
    reset_kill_switch,
)
from src.live.risk import (
    LiveRiskConfig,
    LiveRiskGuard,
    MarketSnapshot,
    Position,
    RiskState,
    evaluate_order,
)
from tests.test_live_phase2 import RobustExchange, _adapter

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "app.py"


def _order(*, quantity: Decimal = Decimal("0.1"), price: Decimal = Decimal("100")) -> ExecutionOrder:
    return ExecutionOrder(
        symbol="BTC/USDT",
        side="BUY",
        ts="2026-01-01T00:00:00+00:00",
        price=price,
        quantity=quantity,
        fee=Decimal("0"),
        slippage_cost=Decimal("0"),
        strategy="test",
        reason="phase-3",
    )


def _market(
    *,
    price: Decimal = Decimal("100"),
    stop: Decimal = Decimal("98"),
    volume: Decimal = Decimal("2000000"),
    spread: Decimal = Decimal("0.001"),
) -> MarketSnapshot:
    return MarketSnapshot(
        symbol="BTC/USDT",
        price=price,
        volume_quote_24h=volume,
        spread_pct=spread,
        stop_price=stop,
    )


def _state(
    *,
    equity: Decimal = Decimal("1000"),
    peak: Decimal | None = None,
    pnl_today: Decimal = Decimal("0"),
    positions: tuple[Position, ...] = (),
) -> RiskState:
    return RiskState(
        equity=equity,
        peak_equity=peak if peak is not None else equity,
        realized_pnl_today=pnl_today,
        open_positions=positions,
    )


def test_conservative_defaults_are_exact() -> None:
    cfg = LiveRiskConfig()
    assert cfg.max_allocation_per_coin_pct == Decimal("0.15")
    assert cfg.max_open_positions == 3
    assert cfg.max_trade_risk_pct == Decimal("0.01")
    assert cfg.max_daily_loss_pct == Decimal("0.03")
    assert cfg.max_drawdown_pct == Decimal("0.08")
    assert cfg.min_24h_volume_quote == Decimal("1000000")
    assert cfg.max_spread_pct == Decimal("0.005")


def test_buy_is_blocked_when_coin_allocation_is_exceeded() -> None:
    decision = evaluate_order(
        order=_order(quantity=Decimal("2")),
        state=_state(),
        market=_market(),
    )
    assert not decision.allowed
    assert any("Risikomaximum" in reason for reason in decision.reasons)


def test_one_percent_trade_risk_is_enforced_independently_of_allocation() -> None:
    state = _state(equity=Decimal("10000"))
    market = _market(price=Decimal("10"), stop=Decimal("9"))

    assert evaluate_order(
        order=_order(quantity=Decimal("90"), price=Decimal("10")),
        state=state,
        market=market,
    ).allowed
    blocked = evaluate_order(
        order=_order(quantity=Decimal("120"), price=Decimal("10")),
        state=state,
        market=market,
    )
    assert not blocked.allowed
    assert blocked.max_quantity == Decimal("100")


def test_third_new_position_is_blocked() -> None:
    positions = tuple(
        Position(symbol=symbol, quantity=Decimal("0.1"), avg_price=Decimal("100"))
        for symbol in ("ETH/USDT", "SOL/USDT", "ADA/USDT")
    )
    decision = evaluate_order(
        order=_order(),
        state=_state(positions=positions),
        market=_market(),
    )
    assert not decision.allowed
    assert any("Positionen" in reason for reason in decision.reasons)


def test_low_volume_and_wide_spread_are_blocked() -> None:
    low_volume = evaluate_order(
        order=_order(),
        state=_state(),
        market=_market(volume=Decimal("500000")),
    )
    assert not low_volume.allowed
    assert any("24h-Volumen" in reason for reason in low_volume.reasons)

    wide_spread = evaluate_order(
        order=_order(),
        state=_state(),
        market=_market(spread=Decimal("0.01")),
    )
    assert not wide_spread.allowed
    assert any("Spread" in reason for reason in wide_spread.reasons)


def test_daily_loss_and_drawdown_limits_are_blocked() -> None:
    daily = evaluate_order(
        order=_order(),
        state=_state(pnl_today=Decimal("-30")),
        market=_market(),
    )
    assert not daily.allowed
    assert any("Tagesverlustlimit" in reason for reason in daily.reasons)

    drawdown = evaluate_order(
        order=_order(),
        state=_state(equity=Decimal("900"), peak=Decimal("1000")),
        market=_market(),
    )
    assert not drawdown.allowed
    assert any("Drawdown" in reason for reason in drawdown.reasons)


def test_missing_stop_or_market_data_fails_closed() -> None:
    no_stop = evaluate_order(
        order=_order(),
        state=_state(),
        market=MarketSnapshot(
            symbol="BTC/USDT",
            price=Decimal("100"),
            volume_quote_24h=Decimal("2000000"),
            spread_pct=Decimal("0.001"),
        ),
    )
    assert not no_stop.allowed

    no_volume = evaluate_order(
        order=_order(),
        state=_state(),
        market=MarketSnapshot(
            symbol="BTC/USDT",
            price=Decimal("100"),
            spread_pct=Decimal("0.001"),
            stop_price=Decimal("98"),
        ),
    )
    assert not no_volume.allowed


def test_sell_is_reduce_only() -> None:
    position = (Position(symbol="BTC/USDT", quantity=Decimal("0.5"), avg_price=Decimal("100")),)
    sell = _order()
    sell = ExecutionOrder(**{**sell.__dict__, "side": "SELL"})

    allowed = evaluate_order(
        order=sell,
        state=_state(positions=position),
        market=_market(),
    )
    assert allowed.allowed

    oversell = evaluate_order(
        order=ExecutionOrder(**{**sell.__dict__, "quantity": Decimal("0.6")}),
        state=_state(positions=position),
        market=_market(),
    )
    assert not oversell.allowed

    no_position = evaluate_order(
        order=sell,
        state=_state(),
        market=_market(),
    )
    assert not no_position.allowed


def test_kill_switch_accepts_both_paths_and_exact_reset_phrase(tmp_path: Path) -> None:
    paths = (tmp_path / "KILL", tmp_path / "data" / "LIVE_KILL")
    activate_kill_switch(paths)

    assert all(path.is_file() for path in paths)
    assert is_kill_active(paths)

    ok, _remaining, _message = reset_kill_switch("fast falsch", paths)
    assert not ok
    assert all(path.is_file() for path in paths)

    ok, remaining, _message = reset_kill_switch(KILL_RESET_PHRASE, paths)
    assert ok
    assert remaining == ()
    assert not is_kill_active(paths)


def test_guard_blocks_every_adapter_order(monkeypatch: pytest.MonkeyPatch) -> None:
    class DenyGuard:
        @staticmethod
        def authorize(_order: Any) -> dict[str, Any]:
            return {"allowed": False, "reason": "KI-Entscheidung nicht freigegeben"}

    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange, guard=DenyGuard())

    with pytest.raises(LiveTradingBlocked, match="Risiko-Schicht"):
        adapter.place_order(_order(), client_order_id="CID-P3-DENY")

    assert not [call for call in exchange.calls if call[0] == "createLimitOrder"]


def test_kill_switch_blocks_adapter_even_without_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = (tmp_path / "KILL", tmp_path / "data" / "LIVE_KILL")
    activate_kill_switch(paths)
    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange, kill_paths=paths)

    with pytest.raises(LiveTradingBlocked, match="NOT-AUS"):
        adapter.place_order(_order(), client_order_id="CID-P3-KILL")

    assert not [call for call in exchange.calls if call[0] == "createLimitOrder"]


def test_kill_switch_blocks_protective_stop_orders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = (tmp_path / "KILL", tmp_path / "data" / "LIVE_KILL")
    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange, kill_paths=paths)

    adapter.place_order(_order(), client_order_id="CID-P3-STOP")
    assert [call for call in exchange.calls if call[0] == "createLimitOrder"]

    activate_kill_switch(paths)
    filled = dict(exchange.orders["CID-P3-STOP"])
    filled.update(
        status="filled",
        filled=0.1,
        remaining=0.0,
        average=100.0,
    )
    exchange.fetch_behavior = lambda *_args: filled

    adapter.get_order_status("O-1")

    assert not [call for call in exchange.calls if call[0] == "createOrder"]


def test_live_risk_guard_is_integrated_in_adapter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    holder: dict[str, RiskState] = {"state": _state()}
    paths = (tmp_path / "KILL", tmp_path / "data" / "LIVE_KILL")
    guard = LiveRiskGuard(
        state_provider=lambda: holder["state"],
        market_provider=lambda _symbol: _market(),
        kill_paths=paths,
    )
    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange, guard=guard, kill_paths=paths)

    result = adapter.place_order(_order(), client_order_id="CID-P3-ALLOW")
    assert result["status"] == "submitted"

    holder["state"] = _state(pnl_today=Decimal("-30"))
    with pytest.raises(LiveTradingBlocked, match="Tagesverlustlimit"):
        adapter.place_order(_order(), client_order_id="CID-P3-RISK")

    assert len([call for call in exchange.calls if call[0] == "createLimitOrder"]) == 1


def test_guarded_factories_require_an_independent_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(LiveTradingBlocked, match="Risiko-Schicht"):
        create_guarded_ccxt_adapter(guard=None, sandbox=True)

    monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
    cfg = LiveConfig(
        mode="sandbox",
        exchange_id="binance",
        sandbox=True,
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
    )
    with pytest.raises(LiveTradingBlocked, match="Risiko-Schicht"):
        create_execution_adapter("sandbox", None, config=cfg)


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch):
    """AppTest with isolated DB and isolated emergency-stop files."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = (root / "KILL", root / "data" / "LIVE_KILL")
        monkeypatch.setattr(ui_risk, "KILL_PATHS", paths)
        db_path = root / "paper_trading.db"
        monkeypatch.setenv("PAPER_TRADING_DB_PATH", str(db_path))
        for module in (app_module, ui_common, ui_historical, ui_crypto):
            monkeypatch.setattr(module, "DB_PATH", db_path, raising=False)
        yield AppTest.from_file(str(APP_PATH), default_timeout=30)


def _button(at: AppTest, *, key: str):
    for button in at.button:
        if button.key == key:
            return button
    raise AssertionError(f"Button not found: {key!r}")


def test_dashboard_kill_button_and_reset_phrase(at: AppTest) -> None:
    at.run()
    assert not at.exception
    assert not at.error

    _button(at, key="live_kill_button").click().run()
    paths = ui_risk.KILL_PATHS
    assert all(path.is_file() for path in paths)
    assert any("NOT-AUS AKTIV" in element.value for element in at.error)

    at.text_input(key="live_kill_phrase").set_value("FALSCH").run()
    _button(at, key="live_kill_reset_button").click().run()
    assert all(path.is_file() for path in paths)

    at.text_input(key="live_kill_phrase").set_value(KILL_RESET_PHRASE).run()
    _button(at, key="live_kill_reset_button").click().run()
    assert not any(path.is_file() for path in paths)
    assert any("Not-Aus zurückgesetzt" in element.value for element in at.success)
