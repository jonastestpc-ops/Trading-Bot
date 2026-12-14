"""Phase 1: guarded ccxt boundary, sandbox-only orders, paper untouched."""
from __future__ import annotations

from decimal import Decimal

import pytest

from src.execution import (
    ExecutionAdapter,
    ExecutionOrder,
    LiveTradingBlocked,
    PaperExecutionAdapter,
    create_execution_adapter,
)
from src.live.adapter import CcxtExecutionAdapter, LiveExecutionAdapter, create_ccxt_adapter
from src.live.config import LIVE_CONFIRMATION_PHRASE, LiveConfig
from src.live.gates import evaluate_gates
from src.live.release_gate import ReleaseGateResult

INTERFACE_METHODS = (
    "submit",
    "place_order",
    "cancel_order",
    "get_order_status",
    "get_open_orders",
    "get_balances",
    "get_positions",
)


class FakeExchange:
    def __init__(self, params):
        self.params = params
        self.apiKey = None
        self.secret = None
        self.sandbox = False
        self.calls: list[tuple] = []
        self.urls = {
            "api": {
                "public": "https://api.binance.com/api/v3",
                "private": "https://api.binance.com/api/v3",
            },
            "test": {
                "public": "https://testnet.binance.vision/api/v3",
                "private": "https://testnet.binance.vision/api/v3",
            },
        }
        self.has = {}
        self.markets = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "active": True,
                "precision": {"amount": 6, "price": 2},
                "limits": {"amount": {"min": 0.0001}, "cost": {"min": 1}},
            }
        }

    def market(self, symbol):
        return self.markets.get(symbol)

    def setSandboxMode(self, enabled):
        self.sandbox = enabled
        if enabled:
            self.urls["api"] = dict(self.urls["test"])

    def createLimitOrder(self, symbol, side, quantity, price, params):
        self.calls.append(("createLimitOrder", symbol, side, quantity, price, params))
        return {
            "id": "T-1",
            "status": "open",
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "price": price,
            "client_order_id": params.get("clientOrderId"),
        }

    def cancel_order(self, order_id, symbol=None):
        self.calls.append(("cancel_order", order_id, symbol))
        return {"id": order_id, "status": "canceled"}

    def fetch_order(self, order_id, symbol=None):
        self.calls.append(("fetch_order", order_id, symbol))
        return {"id": order_id, "status": "filled"}

    def fetch_open_orders(self, symbol=None):
        self.calls.append(("fetch_open_orders", symbol))
        return []

    def fetch_balance(self):
        self.calls.append(("fetch_balance",))
        return {"USDT": {"free": 100.0}}


class FailingExchange(FakeExchange):
    def createLimitOrder(self, symbol, side, quantity, price, params):
        raise RuntimeError(f"Netzwerkfehler key={self.apiKey} secret={self.secret}")


def _order() -> ExecutionOrder:
    return ExecutionOrder(
        symbol="BTC/USDT",
        side="BUY",
        ts="2026-01-01T00:00:00+00:00",
        price=Decimal("100.00"),
        quantity=Decimal("0.01"),
        fee=Decimal("0"),
        slippage_cost=Decimal("0"),
        strategy="test",
        reason="phase-1",
    )


def _sandbox_config(exchange_id: str = "binance") -> LiveConfig:
    return LiveConfig(
        mode="sandbox",
        exchange_id=exchange_id,
        sandbox=True,
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
    )


def _enable_sandbox_env(monkeypatch) -> None:
    monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "dummy-key")
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", "dummy-secret")


def test_interface_exposes_all_execution_methods() -> None:
    for method in INTERFACE_METHODS:
        assert hasattr(ExecutionAdapter, method)
        assert hasattr(PaperExecutionAdapter, method)
        assert hasattr(CcxtExecutionAdapter, method)
    assert LiveExecutionAdapter is CcxtExecutionAdapter


def test_paper_is_default_and_uses_the_local_adapter(tmp_path) -> None:
    adapter = create_execution_adapter("paper", None)
    assert isinstance(adapter, PaperExecutionAdapter)


def test_live_request_is_blocked_before_any_exchange_client(monkeypatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    with pytest.raises(ValueError, match="Wallet-/Live-Ausführung ist gesperrt"):
        create_execution_adapter("live", None)


def test_each_live_gate_blocks_independently(monkeypatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    monkeypatch.setattr(
        "src.live.gates.evaluate_release_gate",
        lambda: ReleaseGateResult(True, (), {"status": "bestanden"}),
    )
    cfg = LiveConfig(
        mode="live",
        exchange_id="kraken",
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
        capital_limit_eur=Decimal("50"),
    )
    assert evaluate_gates(cfg).allowed

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    assert "LIVE_TRADING_ENABLED" in " ".join(evaluate_gates(cfg).reasons)

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    wrong_phrase = LiveConfig(
        mode="live",
        exchange_id="kraken",
        confirmation_phrase="FALSCH",
        capital_limit_eur=Decimal("50"),
    )
    assert "Bestaetigung" in " ".join(evaluate_gates(wrong_phrase).reasons)

    monkeypatch.setattr(
        "src.live.gates.evaluate_release_gate",
        lambda: ReleaseGateResult(False, ("OOS nicht bestanden",), {}),
    )
    assert "Phase 5" in " ".join(evaluate_gates(cfg).reasons)

    monkeypatch.setattr(
        "src.live.gates.evaluate_release_gate",
        lambda: ReleaseGateResult(True, (), {"status": "bestanden"}),
    )
    too_large = LiveConfig(
        mode="live",
        exchange_id="kraken",
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
        capital_limit_eur=Decimal("51"),
    )
    assert "50 EUR" in " ".join(evaluate_gates(too_large).reasons)

    # Phase 1 keeps real orders disabled even when every gate would pass.
    with pytest.raises(LiveTradingBlocked, match="Phase-6|Phase 6"):
        create_ccxt_adapter(cfg, sandbox=False)


def test_kraken_sandbox_is_rejected_because_ccxt_has_no_testnet(monkeypatch) -> None:
    _enable_sandbox_env(monkeypatch)
    cfg = _sandbox_config("kraken")
    with pytest.raises(LiveTradingBlocked, match="keinen ccxt-Sandbox"):
        create_ccxt_adapter(cfg, sandbox=True)


def test_sandbox_adapter_implements_full_lifecycle_methods(monkeypatch) -> None:
    _enable_sandbox_env(monkeypatch)
    adapter = create_ccxt_adapter(_sandbox_config(), sandbox=True, exchange_factory=FakeExchange)

    assert "dummy" not in repr(adapter)
    assert adapter._exchange.sandbox is True
    result = adapter.place_order(_order(), client_order_id="CID-1")
    assert result["client_order_id"] == "CID-1"
    assert adapter.get_order_status("T-1")["status"] == "filled"
    assert adapter.cancel_order("T-1")["status"] == "canceled"
    assert adapter.get_open_orders() == []
    assert adapter.get_balances()["USDT"]["free"] == 100.0
    assert adapter.get_positions() == []


def test_exchange_error_masks_credentials(monkeypatch) -> None:
    key = "KEY_SUPER_SECRET"
    secret = "SECRET_SUPER_SECRET"
    monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", key)
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", secret)

    adapter = create_ccxt_adapter(_sandbox_config(), sandbox=True, exchange_factory=FailingExchange)
    with pytest.raises(RuntimeError) as exc:
        adapter.place_order(_order())

    message = str(exc.value)
    assert key not in message
    assert secret not in message
    assert "***" in message


def test_risk_guard_can_block_an_order_before_it_is_sent(monkeypatch) -> None:
    _enable_sandbox_env(monkeypatch)

    class Guard:
        def authorize(self, order):
            return {"allowed": False, "reason": "Limit überschritten"}

    exchange = FakeExchange({})
    adapter = CcxtExecutionAdapter(exchange, _sandbox_config(), guard=Guard())
    with pytest.raises(LiveTradingBlocked, match="Risiko-Schicht"):
        adapter.place_order(_order())

    assert exchange.calls == []
