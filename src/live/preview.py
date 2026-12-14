"""Deterministic order preview with no exchange access and no side effects."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..execution import ExecutionOrder
from .risk import LiveRiskConfig, MarketSnapshot, RiskState, evaluate_order

# Explicit, conservative cost assumption for display only. It is not a fee
# quote and never changes the risk decision.
PREVIEW_FEE_PCT = Decimal("0.001")


@dataclass(frozen=True)
class OrderPreview:
    symbol: str
    side: str
    quantity: Decimal
    price: Decimal
    estimated_quote_value: Decimal
    estimated_fee: Decimal
    allowed: bool
    reasons: tuple[str, ...]
    max_quantity: Decimal
    stop_price: Decimal | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "estimated_quote_value": str(self.estimated_quote_value),
            "estimated_fee": str(self.estimated_fee),
            "fee_assumption": str(PREVIEW_FEE_PCT),
            "allowed": self.allowed,
            "reasons": list(self.reasons),
            "max_quantity": str(self.max_quantity),
            "stop_price": str(self.stop_price) if self.stop_price is not None else None,
            "order_sent": False,
        }


def build_order_preview(
    *,
    order: ExecutionOrder,
    state: RiskState,
    market: MarketSnapshot,
    config: LiveRiskConfig | None = None,
) -> OrderPreview:
    """Show what would be checked; never submits anything."""
    decision = evaluate_order(order=order, state=state, market=market, config=config)
    value = decision.requested_quantity * _dec(order.price)
    fee = value * PREVIEW_FEE_PCT
    return OrderPreview(
        symbol=str(order.symbol).upper(),
        side=str(order.side).upper(),
        quantity=decision.requested_quantity,
        price=_dec(order.price),
        estimated_quote_value=value,
        estimated_fee=fee,
        allowed=decision.allowed,
        reasons=decision.reasons,
        max_quantity=decision.max_quantity,
        stop_price=market.stop_price,
    )


def _dec(value: Any) -> Decimal:
    try:
        number = Decimal(str(value))
    except Exception:
        return Decimal("0")
    return number if number.is_finite() else Decimal("0")
