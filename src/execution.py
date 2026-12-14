"""Execution boundary for paper simulations and future, separately reviewed adapters.

This module intentionally has no network client, wallet implementation, or
credential loading. Only the local SQLite paper adapter is available.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from .portfolio import execute_buy, execute_sell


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


class ExecutionAdapter(Protocol):
    def submit(self, order: ExecutionOrder) -> dict[str, Any]:
        """Submit a paper or externally approved order and return its result."""


class PaperExecutionAdapter:
    """Apply simulated fills to the local paper portfolio."""

    def __init__(self, conn) -> None:
        self.conn = conn

    def submit(self, order: ExecutionOrder) -> dict[str, Any]:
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
            return execute_buy(self.conn, **args)
        if order.side == "SELL":
            return execute_sell(self.conn, **args)
        raise ValueError(f"Nicht unterstützte Orderseite: {order.side}")


def create_execution_adapter(mode: str, conn) -> ExecutionAdapter:
    """Return a supported adapter. Live execution is deliberately unavailable."""
    if mode == "paper":
        return PaperExecutionAdapter(conn)
    raise ValueError("Nur der Paper-Modus ist implementiert. Wallet-/Live-Ausführung ist gesperrt.")
