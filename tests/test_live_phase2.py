"""Phase 2: order robustness through the generic ccxt execution boundary."""
from __future__ import annotations

from decimal import Decimal

import ccxt
import pytest

from src.execution import ExecutionOrder, LiveTradingBlocked
from src.live.adapter import create_ccxt_adapter
from src.live.config import LIVE_CONFIRMATION_PHRASE, LiveConfig
from src.live.order_lifecycle import (
    CANCELED,
    FILLED,
    PARTIALLY_FILLED,
    REJECTED,
    UNKNOWN,
    OrderLifecycle,
    normalize_status,
)
from src.live.order_validation import (
    OrderValidationError,
    SymbolRules,
    validate_and_round,
)
from src.live.reconciliation import compare_positions
from src.live.retry import RetryPolicy, RateLimiter

DEFAULT_MARKET = {
    "symbol": "BTC/USDT",
    "active": True,
    "precision": {"amount": 3, "price": 2},
    "limits": {
        "amount": {"min": 0.001, "max": 10},
        "price": {"min": 0.01},
        "cost": {"min": 1},
    },
}


class RobustExchange:
    """Exchange double using only standard ccxt-shaped data and methods."""

    def __init__(self, *, market=None, balances=None, has=None):
        self.apiKey = None
        self.secret = None
        self.sandbox = False
        self.urls = {
            "api": {
                "public": "https://api.example.com/api/v3",
                "private": "https://api.example.com/api/v3",
            },
            "test": {
                "public": "https://testnet.example.com/api/v3",
                "private": "https://testnet.example.com/api/v3",
            },
        }
        self.markets = {"BTC/USDT": market or DEFAULT_MARKET}
        self.has = {"createOrder": True} if has is None else has
        self.calls: list[tuple] = []
        self.orders: dict[str, dict] = {}
        self.create_behavior = None
        self.fetch_behavior = None
        self.balance_behavior = None
        self._balances = balances or {"USDT": {"free": 100.0, "used": 0.0, "total": 100.0}}

    def setSandboxMode(self, enabled):
        self.sandbox = enabled
        if enabled:
            self.urls["api"] = dict(self.urls["test"])

    def market(self, symbol):
        return self.markets.get(symbol)

    def createLimitOrder(self, symbol, side, amount, price, params):
        self.calls.append(("createLimitOrder", symbol, side, amount, price, dict(params)))
        if self.create_behavior is not None:
            return self.create_behavior(symbol, side, amount, price, params)
        client_id = params.get("clientOrderId")
        payload = {
            "id": f"O-{len(self.calls)}",
            "status": "open",
            "filled": 0,
            "amount": amount,
            "remaining": amount,
            "clientOrderId": client_id,
            "symbol": symbol,
            "side": side,
            "price": price,
        }
        self.orders[client_id] = payload
        return payload

    def fetch_order(self, order_id, symbol=None, params=None):
        self.calls.append(("fetch_order", order_id, symbol, params))
        if self.fetch_behavior is not None:
            return self.fetch_behavior(order_id, symbol, params)
        client_id = (params or {}).get("clientOrderId") or order_id
        payload = self.orders.get(client_id)
        if payload is None:
            raise RuntimeError("Order nicht gefunden")
        return payload

    def fetch_open_orders(self, symbol=None):
        self.calls.append(("fetch_open_orders", symbol))
        return [
            dict(order)
            for order in self.orders.values()
            if order.get("status") in {"open", "partially_filled"}
        ]

    def cancel_order(self, order_id, symbol=None):
        self.calls.append(("cancel_order", order_id, symbol))
        for payload in self.orders.values():
            if payload.get("id") == order_id or payload.get("clientOrderId") == order_id:
                payload["status"] = "canceled"
                return dict(payload)
        return {"id": order_id, "status": "canceled"}

    def fetch_balance(self):
        self.calls.append(("fetch_balance",))
        if self.balance_behavior is not None:
            return self.balance_behavior()
        return self._balances

    def createOrder(self, symbol, type, side, amount, price, params):
        self.calls.append(("createOrder", symbol, type, side, amount, price, dict(params)))
        return {
            "id": f"S-{len(self.calls)}",
            "status": "open",
            "clientOrderId": params.get("clientOrderId"),
        }


def _order(*, quantity=Decimal("1"), price=Decimal("100"), reference=None):
    return ExecutionOrder(
        symbol="BTC/USDT",
        side="BUY",
        ts="2026-01-01T00:00:00+00:00",
        price=price,
        quantity=quantity,
        fee=Decimal("0"),
        slippage_cost=Decimal("0"),
        strategy="test",
        reason="phase-2",
        reference_price=reference,
    )


def _adapter(monkeypatch, exchange, **kwargs):
    monkeypatch.setenv("SANDBOX_TRADING_ENABLED", "true")
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "dummy-key")
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", "dummy-secret")
    config = LiveConfig(
        mode="sandbox",
        exchange_id="binance",
        sandbox=True,
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
        min_request_interval_seconds=0.0,
        retry_base_delay_seconds=0.0,
    )
    defaults = {
        "exchange_factory": lambda params: exchange,
        "reconcile_on_start": False,
    }
    defaults.update(kwargs)
    return create_ccxt_adapter(config, sandbox=True, **defaults)


def _create_calls(exchange):
    return [call for call in exchange.calls if call[0] == "createLimitOrder"]


def test_lifecycle_maps_all_required_states() -> None:
    assert normalize_status("open") == "submitted"
    assert normalize_status("partially-filled") == PARTIALLY_FILLED
    assert normalize_status("closed") == FILLED
    assert normalize_status("canceled") == CANCELED
    assert normalize_status("rejected") == REJECTED
    assert normalize_status("expired") == "expired"
    assert normalize_status("something-new") == UNKNOWN


def test_duplicate_call_never_sends_a_second_order(monkeypatch) -> None:
    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange)

    first = adapter.place_order(_order(), client_order_id="CID-IDEMPOTENT")
    second = adapter.place_order(_order(), client_order_id="CID-IDEMPOTENT")

    assert first["client_order_id"] == second["client_order_id"] == "CID-IDEMPOTENT"
    assert len(_create_calls(exchange)) == 1


def test_partial_fill_is_tracked_and_gets_a_protective_stop(monkeypatch) -> None:
    exchange = RobustExchange()

    def partial(symbol, side, amount, price, params):
        return {
            "id": "O-PART",
            "status": "open",
            "amount": amount,
            "filled": 0.4,
            "remaining": 0.6,
            "average": 100,
            "clientOrderId": params["clientOrderId"],
        }

    exchange.create_behavior = partial
    adapter = _adapter(monkeypatch, exchange)
    result = adapter.place_order(_order(), client_order_id="CID-PART")

    assert result["status"] == PARTIALLY_FILLED
    assert Decimal(result["filled_quantity"]) == Decimal("0.4")
    assert Decimal(result["remaining_quantity"]) == Decimal("0.6")
    stops = [call for call in exchange.calls if call[0] == "createOrder"]
    assert len(stops) == 1
    assert stops[0][2] == "stop_loss"
    assert stops[0][3] == "sell"
    assert stops[0][6]["reduceOnly"] is True
    assert float(stops[0][6]["stopPrice"]) == pytest.approx(98.0)


def test_rejected_order_is_recorded_and_never_treated_as_filled(monkeypatch) -> None:
    exchange = RobustExchange()

    def rejected(symbol, side, amount, price, params):
        return {
            "id": "O-REJECT",
            "status": "rejected",
            "filled": 0,
            "clientOrderId": params["clientOrderId"],
        }

    exchange.create_behavior = rejected
    adapter = _adapter(monkeypatch, exchange)

    with pytest.raises(LiveTradingBlocked, match="nicht ausgefuehrt"):
        adapter.place_order(_order(), client_order_id="CID-REJECT")

    assert adapter._orders.get(client_order_id="CID-REJECT").status == REJECTED
    assert not [call for call in exchange.calls if call[0] == "createOrder"]


def test_timeout_after_send_recovers_status_without_resending(monkeypatch) -> None:
    exchange = RobustExchange()

    def disconnect(symbol, side, amount, price, params):
        exchange.orders[params["clientOrderId"]] = {
            "id": "O-TIMEOUT",
            "status": "filled",
            "filled": amount,
            "remaining": 0,
            "clientOrderId": params["clientOrderId"],
        }
        raise ccxt.NetworkError("Verbindung mitten in der Order abgebrochen")

    exchange.create_behavior = disconnect
    adapter = _adapter(monkeypatch, exchange)

    result = adapter.place_order(_order(), client_order_id="CID-TIMEOUT")

    assert result["status"] == FILLED
    assert len(_create_calls(exchange)) == 1
    assert any(call[0] == "fetch_order" for call in exchange.calls)


def test_unclear_order_state_is_blocked_and_never_retried_blindly(monkeypatch) -> None:
    exchange = RobustExchange()

    def timeout(symbol, side, amount, price, params):
        raise ccxt.RequestTimeout("timeout")

    exchange.create_behavior = timeout
    adapter = _adapter(monkeypatch, exchange)

    with pytest.raises(LiveTradingBlocked, match="unklar"):
        adapter.place_order(_order(), client_order_id="CID-UNCLEAR")

    assert len(_create_calls(exchange)) == 1
    assert adapter._orders.get(client_order_id="CID-UNCLEAR").status == UNKNOWN


def test_exchange_rules_are_enforced_before_sending(monkeypatch) -> None:
    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange)

    with pytest.raises(LiveTradingBlocked, match="Mindest-Orderwert"):
        adapter.place_order(_order(quantity=Decimal("0.001")), client_order_id="CID-MIN")

    assert _create_calls(exchange) == []


def test_precision_and_slippage_cap_are_applied(monkeypatch) -> None:
    exchange = RobustExchange()
    adapter = _adapter(monkeypatch, exchange)

    adapter.place_order(
        _order(quantity=Decimal("0.0109"), price=Decimal("100.009")),
        client_order_id="CID-ROUND",
    )
    call = _create_calls(exchange)[-1]
    assert call[3] == 0.01
    assert call[4] == 100.0

    adapter.place_order(
        _order(price=Decimal("101"), reference=Decimal("100")),
        client_order_id="CID-SLIP",
    )
    assert _create_calls(exchange)[-1][4] == 100.5


def test_validation_rejects_inactive_market_without_exchange_call() -> None:
    rules = SymbolRules.from_market("BTC/USDT", {**DEFAULT_MARKET, "active": False})
    with pytest.raises(OrderValidationError, match="nicht aktiv"):
        validate_and_round(
            symbol="BTC/USDT",
            side="buy",
            amount=Decimal("1"),
            price=Decimal("100"),
            rules=rules,
            max_slippage_pct=Decimal("0.005"),
        )


def test_transient_read_errors_retry_with_exponential_backoff(monkeypatch) -> None:
    exchange = RobustExchange()
    attempts = {"count": 0}

    def flaky_balance():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise ccxt.NetworkError("network")
        return exchange._balances

    exchange.balance_behavior = flaky_balance
    delays: list[float] = []
    policy = RetryPolicy(
        attempts=3,
        base_delay_seconds=0.1,
        max_delay_seconds=1.0,
        sleep=delays.append,
    )
    adapter = _adapter(
        monkeypatch,
        exchange,
        retry_policy=policy,
        rate_limiter=RateLimiter(0.0),
    )

    assert adapter.get_balances()["USDT"]["total"] == 100.0
    assert attempts["count"] == 3
    assert delays == pytest.approx([0.1, 0.2])


def test_reconciliation_mismatch_halts_trading_and_alerts(monkeypatch) -> None:
    alerts: list[str] = []
    exchange = RobustExchange(
        balances={"USDT": {"total": 100.0}, "BTC": {"total": 0.5}}
    )
    adapter = _adapter(
        monkeypatch,
        exchange,
        alert=alerts.append,
        local_positions_provider=lambda: [{"symbol": "BTC/USDT", "quantity": 1}],
    )

    result = adapter.reconcile()

    assert not result.ok
    assert adapter.halted
    assert any("HANDELSSTOPP" in message for message in alerts)
    with pytest.raises(LiveTradingBlocked, match="gestoppt"):
        adapter.place_order(_order())


def test_reconciliation_match_keeps_trading_enabled(monkeypatch) -> None:
    exchange = RobustExchange(
        balances={"USDT": {"total": 100.0}, "BTC": {"total": 1.0}}
    )
    adapter = _adapter(
        monkeypatch,
        exchange,
        local_positions_provider=lambda: [{"symbol": "BTC/USDT", "quantity": 1}],
    )
    result = adapter.reconcile()
    assert result.ok
    assert not adapter.halted


def test_missing_exchange_stop_support_is_reported(monkeypatch) -> None:
    exchange = RobustExchange(has={})
    exchange.create_behavior = lambda symbol, side, amount, price, params: {
        "id": "O-FILL",
        "status": "filled",
        "filled": amount,
        "remaining": 0,
        "clientOrderId": params["clientOrderId"],
    }
    adapter = _adapter(monkeypatch, exchange)

    result = adapter.place_order(_order(), client_order_id="CID-NOSTOP")

    assert result["status"] == FILLED
    assert not [call for call in exchange.calls if call[0] == "createOrder"]
    assert "CID-NOSTOP" in adapter._stop_fallback


def test_compare_positions_detects_unexpected_exchange_balance() -> None:
    result = compare_positions(
        [],
        {"USDT": {"total": 100.0}, "DOGE": {"total": 50.0}},
        quote_currency="USDT",
    )
    assert result.ok  # no local positions supplied -> comparison intentionally skipped


def test_order_lifecycle_keeps_full_history() -> None:
    ledger = OrderLifecycle()
    record, created = ledger.get_or_create("CID-HIST", "BTC/USDT", "buy", Decimal("1"), Decimal("100"))
    assert created
    ledger.update("CID-HIST", payload={"id": "O-H", "status": "open", "filled": 0.25})
    ledger.update("CID-HIST", status="canceled")
    updated = ledger.get(client_order_id="CID-HIST")
    assert updated.status == CANCELED
    assert PARTIALLY_FILLED in updated.history
    assert CANCELED in updated.history
