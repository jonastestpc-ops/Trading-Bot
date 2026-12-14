"""Execution boundary for paper, exchange sandbox and separately guarded live adapters.

This module defines one stable interface for the strategy/risk layer. Paper remains
the default and unchanged. Real exchange access lives in :mod:`src.live` and is
never patched into the paper modules.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol
import uuid

from .portfolio import execute_buy, execute_sell, get_state
from .utils import to_decimal


class LiveTradingBlocked(ValueError):
    """Raised when a non-paper adapter is requested without all safety gates."""


@dataclass(frozen=True)
class ExecutionOrder:
    symbol: str
    side: str
    ts: str
    price: Decimal
    quantity: Decimal
    fee: Decimal
    slippage_cost: Decimal
    strategy: str
    reason: str
    signal_time: str | None = None
    # Optional market reference used by live adapters for the slippage cap.
    # Paper trading ignores it; existing callers do not need to set it.
    reference_price: Decimal | None = None


class ExecutionAdapter(Protocol):
    """Stable boundary between decisions and order placement.

    The strategy/risk layer only talks to this interface. A future on-chain
    wallet (DEX) adapter can be added without changing that layer.
    """

    def submit(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        """Backwards-compatible entry point used by the historical backtest."""
        ...

    def place_order(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        ...

    def cancel_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        ...

    def get_order_status(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        ...

    def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        ...

    def get_balances(self) -> dict[str, Any]:
        ...

    def get_positions(self) -> list[dict[str, Any]]:
        ...


class PaperExecutionAdapter:
    """Apply simulated fills to the local paper portfolio (unchanged behaviour)."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self._orders: dict[str, dict[str, Any]] = {}

    def _order_id(self, client_order_id: str | None = None) -> str:
        return client_order_id or f"PAPER-{uuid.uuid4().hex[:16].upper()}"

    def submit(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        order_id = self._order_id(client_order_id)
        if order_id in self._orders:
            return dict(self._orders[order_id]["result"])

        args = {
            "symbol": order.symbol,
            "ts": order.ts,
            "price": order.price,
            "quantity": order.quantity,
            "fee": order.fee,
            "slippage_cost": order.slippage_cost,
            "strategy": order.strategy,
            "reason": order.reason,
            "signal_time": order.signal_time,
        }
        if order.side == "BUY":
            result = execute_buy(self.conn, **args)
        elif order.side == "SELL":
            result = execute_sell(self.conn, **args)
        else:
            raise ValueError(f"Nicht unterstützte Orderseite: {order.side}")

        payload = {**result, "id": order_id, "status": "filled", "client_order_id": order_id}
        self._orders[order_id] = {"id": order_id, "status": "filled", "result": payload}
        return payload

    def place_order(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        return self.submit(order, client_order_id=client_order_id)

    def cancel_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        entry = self._orders.get(order_id)
        if entry is None:
            return {"id": order_id, "status": "unknown", "cancelled": False}
        return {"id": order_id, "status": entry["status"], "cancelled": False}

    def get_order_status(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        entry = self._orders.get(order_id)
        if entry is None:
            return {"id": order_id, "status": "unknown"}
        return {"id": order_id, "status": entry["status"]}

    def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return [{"id": o["id"], "status": "open"} for o in self._orders.values() if o["status"] == "open"]

    def get_balances(self) -> dict[str, Any]:
        cash = float(to_decimal(get_state(self.conn)["cash"]))
        return {"EUR": {"free": cash, "used": 0.0, "total": cash}}

    def get_positions(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT symbol, quantity, avg_cost FROM positions WHERE quantity > 0 ORDER BY symbol"
        ).fetchall()
        return [dict(row) for row in rows]


def create_execution_adapter(
    mode: str,
    conn,
    *,
    config: Any | None = None,
    guard: Any | None = None,
    local_positions_provider: Any | None = None,
    alert: Any | None = None,
) -> ExecutionAdapter:
    """Return an adapter. Paper is the default; live is gated and opt-in."""
    if mode == "paper":
        return PaperExecutionAdapter(conn)

    if mode == "live":
        # Check the gates before importing any exchange library. Blocked live
        # requests must never touch the network or create an exchange client.
        from .live.config import load_live_config
        from .live.gates import evaluate_gates

        cfg = config or load_live_config(mode="live")
        result = evaluate_gates(cfg)
        prefix = "Wallet-/Live-Ausführung ist gesperrt. "
        if not result.allowed:
            detail = "; ".join(result.reasons)
            raise LiveTradingBlocked(f"{prefix}Start verweigert: {detail}")
        raise LiveTradingBlocked(
            prefix + "Echte Live-Orders bleiben gesperrt: pro Order ist eine UI-Bestaetigung erforderlich."
        )

    if mode == "sandbox":
        # Imported lazily so paper mode never depends on exchange libraries.
        from .live.adapter import create_ccxt_adapter

        # Phase 3: every exchange-backed order must pass the independent
        # deterministic risk guard. The low-level factory remains for tests.
        if guard is None:
            raise LiveTradingBlocked("Eine unabhängige Risiko-Schicht ist erforderlich.")
        return create_ccxt_adapter(
            config,
            guard=guard,
            sandbox=True,
            local_positions_provider=local_positions_provider,
            alert=alert,
            require_guard=True,
        )

    raise ValueError("Nur die Modi paper, sandbox und live sind definiert.")
