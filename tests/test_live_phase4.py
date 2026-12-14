"""Phase 4: read-only sandbox diagnostics and a side-effect-free order preview."""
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
import src.ui_sandbox as ui_sandbox
from src.execution import (
    ExecutionOrder,
    LiveTradingBlocked,
    PaperExecutionAdapter,
    create_execution_adapter,
)
from src.live import adapter as adapter_module
from src.live.config import LIVE_CONFIRMATION_PHRASE, LiveConfig
from src.live.market_data import build_market_snapshot, build_risk_state
from src.live.preview import build_order_preview
from src.live.risk import MarketSnapshot, RiskState
from src.live.sandbox import SandboxProbe, probe_sandbox
from src.live.sandbox_gates import evaluate_readonly_sandbox_gates

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "app.py"


def _config(*, exchange_id: str = "binance") -> LiveConfig:
    return LiveConfig(
        mode="sandbox",
        exchange_id=exchange_id,
        sandbox=True,
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
    )


class ReadOnlyExchange:
    """ccxt-shaped double that fails if any write method is touched."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.has = {"fetchPositions": False}
        self.markets = {"BTC/USDT": {"symbol": "BTC/USDT"}}

    def load_markets(self):
        self.calls.append("load_markets")
        return self.markets

    def fetch_ticker(self, symbol):
        self.calls.append("fetch_ticker")
        return {
            "last": 100.0,
            "bid": 99.9,
            "ask": 100.1,
            "quoteVolume": 2_000_000.0,
        }

    def fetch_balance(self):
        self.calls.append("fetch_balance")
        return {
            "USDT": {"free": 1000.0, "used": 0.0, "total": 1000.0},
            "ETH": {"free": 1.0, "used": 0.0, "total": 1.0},
        }

    def fetch_open_orders(self, symbol=None):
        self.calls.append("fetch_open_orders")
        return []

    def createLimitOrder(self, *args, **kwargs):
        raise AssertionError("Phase 4 darf keine Order senden.")

    def createOrder(self, *args, **kwargs):
        raise AssertionError("Phase 4 darf keine Order senden.")

    def cancel_order(self, *args, **kwargs):
        raise AssertionError("Phase 4 darf keine Order stornieren.")


def _order(*, quantity: Decimal = Decimal("1"), price: Decimal = Decimal("100")) -> ExecutionOrder:
    return ExecutionOrder(
        symbol="BTC/USDT",
        side="BUY",
        ts="2026-01-01T00:00:00+00:00",
        price=price,
        quantity=quantity,
        fee=Decimal("0"),
        slippage_cost=Decimal("0"),
        strategy="preview",
        reason="phase-4",
    )


def test_modes_are_separated_and_paper_never_needs_exchange(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(create_execution_adapter("paper", object()), PaperExecutionAdapter)

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    live_cfg = LiveConfig(
        mode="live",
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
    )
    with pytest.raises(LiveTradingBlocked, match="Freigabe-Gate|Phase 6"):
        create_execution_adapter("live", object(), config=live_cfg)

    with pytest.raises(LiveTradingBlocked, match="Risiko-Schicht"):
        create_execution_adapter("sandbox", object(), config=_config())


def test_readonly_gates_require_env_switch_and_approved_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SANDBOX_TRADING_ENABLED", raising=False)
    blocked = evaluate_readonly_sandbox_gates(_config())
    assert not blocked.allowed
    assert any("SANDBOX_TRADING_ENABLED" in reason for reason in blocked.reasons)

    monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
    assert evaluate_readonly_sandbox_gates(_config()).allowed

    wrong_exchange = evaluate_readonly_sandbox_gates(_config(exchange_id="kraken"))
    assert not wrong_exchange.allowed
    assert any("Binance" in reason for reason in wrong_exchange.reasons)


def test_probe_uses_only_read_methods_and_builds_risk_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
    exchange = ReadOnlyExchange()
    monkeypatch.setattr(adapter_module, "build_readonly_exchange", lambda *_args: exchange)

    result = probe_sandbox(_config(), symbol="BTC/USDT")

    assert result.ok
    assert result.reasons == ()
    assert result.market_count == 1
    assert result.price == Decimal("100")
    assert result.volume_quote_24h == Decimal("2000000")
    assert result.open_orders == 0
    assert result.position_count == 1
    assert result.state is not None and result.state.equity == Decimal("1000")
    assert result.market is not None and result.market.stop_price == Decimal("98")
    assert set(exchange.calls) == {
        "load_markets",
        "fetch_ticker",
        "fetch_balance",
        "fetch_open_orders",
    }
    assert result.as_dict()["orders_sent"] is False


def test_probe_fails_closed_without_env_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SANDBOX_TRADING_ENABLED", raising=False)
    result = probe_sandbox(_config())
    assert not result.ok
    assert result.market is None
    assert result.state is None


def test_market_and_state_builders_fail_closed_on_missing_data() -> None:
    cfg = _config()
    market = build_market_snapshot({"last": 100.0}, symbol="BTC/USDT", config=cfg)
    assert market.volume_quote_24h is None
    assert market.spread_pct is None

    no_volume = MarketSnapshot(
        symbol="BTC/USDT",
        price=Decimal("100"),
        volume_quote_24h=None,
        spread_pct=Decimal("0.001"),
        stop_price=Decimal("98"),
    )
    state = RiskState(equity=Decimal("1000"), peak_equity=Decimal("1000"))
    preview = build_order_preview(
        order=_order(),
        state=state,
        market=no_volume,
    )
    assert not preview.allowed
    assert any("24h-Volumen" in reason for reason in preview.reasons)

    derived = build_risk_state(
        {"USDT": {"free": 500, "used": 0, "total": 500}, "BTC": {"free": 0.5}},
        symbol="BTC/USDT",
        config=cfg,
    )
    assert derived.equity == Decimal("500")
    assert derived.open_positions[0].symbol == "BTC/USDT"


def test_preview_never_submitting_and_shows_fee_assumption() -> None:
    market = MarketSnapshot(
        symbol="BTC/USDT",
        price=Decimal("100"),
        volume_quote_24h=Decimal("2000000"),
        spread_pct=Decimal("0.001"),
        stop_price=Decimal("98"),
    )
    state = RiskState(equity=Decimal("1000"), peak_equity=Decimal("1000"))

    allowed = build_order_preview(order=_order(), state=state, market=market)
    assert allowed.allowed
    assert allowed.estimated_quote_value == Decimal("100")
    assert allowed.estimated_fee == Decimal("0.100")
    assert allowed.as_dict()["order_sent"] is False

    blocked = build_order_preview(order=_order(quantity=Decimal("10")), state=state, market=market)
    assert not blocked.allowed
    assert blocked.as_dict()["order_sent"] is False


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        monkeypatch.setenv("PAPER_TRADING_DB_PATH", str(root / "paper_trading.db"))
        monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
        db_path = root / "paper_trading.db"
        for module in (app_module, ui_common, ui_historical, ui_crypto):
            monkeypatch.setattr(module, "DB_PATH", db_path, raising=False)

        market = MarketSnapshot(
            symbol="BTC/USDT",
            price=Decimal("100"),
            volume_quote_24h=Decimal("2000000"),
            spread_pct=Decimal("0.001"),
            stop_price=Decimal("98"),
        )
        state = RiskState(equity=Decimal("1000"), peak_equity=Decimal("1000"))
        fake = SandboxProbe(
            ok=True,
            reasons=(),
            exchange_id="binance",
            symbol="BTC/USDT",
            market_count=1,
            price=Decimal("100"),
            volume_quote_24h=Decimal("2000000"),
            spread_pct=Decimal("0.001"),
            quote_balance=Decimal("1000"),
            open_orders=0,
            position_count=0,
            market=market,
            state=state,
        )
        monkeypatch.setattr(ui_sandbox, "probe_sandbox", lambda *_args, **_kwargs: fake)
        yield AppTest.from_file(str(APP_PATH), default_timeout=30)


def _widget(widgets: list[Any], *, key: str) -> Any:
    for widget in widgets:
        if widget.key == key:
            return widget
    raise AssertionError(f"Widget not found: {key!r}")


def test_dashboard_has_readonly_panel_without_live_or_key_fields(at: AppTest) -> None:
    at.run()
    assert not at.exception
    assert not at.error

    widgets = (
        list(at.button)
        + list(at.checkbox)
        + list(at.text_input)
        + list(at.number_input)
        + list(at.selectbox)
    )
    keys = {str(getattr(widget, "key", "") or "") for widget in widgets}
    banned = ("live_trading", "enable_live", "api_key", "api_secret", "wallet", "seed")
    assert not [key for key in keys if any(term in key.lower() for term in banned)]


def test_dashboard_probe_and_preview_flow(at: AppTest) -> None:
    at.run()
    _widget(at.button, key="sandbox_probe_button").click().run()
    assert any("Read-only Prüfung erfolgreich" in item.value for item in at.success)

    _widget(at.number_input, key="sandbox_preview_quantity").set_value(1.0).run()
    _widget(at.number_input, key="sandbox_preview_price").set_value(100.0).run()
    _widget(at.button, key="sandbox_preview_button").click().run()
    assert any("würde diese Order zulassen" in item.value for item in at.success)
    assert not at.exception

    _widget(at.number_input, key="sandbox_preview_quantity").set_value(10.0).run()
    _widget(at.button, key="sandbox_preview_button").click().run()
    assert any("würde diese Order blockieren" in item.value for item in at.error)
    assert not at.exception
