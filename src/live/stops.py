"""Generic exchange-side protective stops via standard ccxt order methods."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from .order_validation import round_price
from .order_lifecycle import OrderRecord


@dataclass(frozen=True)
class StopOrderPlan:
    symbol: str
    side: str
    amount: Decimal
    stop_price: Decimal
    client_order_id: str
    params: dict[str, Any]


@dataclass(frozen=True)
class StopOrderResult:
    placed: bool
    reason: str
    payload: dict[str, Any] | None = None


def build_stop_plan(
    record: OrderRecord,
    *,
    covered_quantity: Decimal,
    entry_price: Decimal,
    stop_loss_pct: Decimal,
    price_step: Decimal | None = None,
) -> StopOrderPlan:
    if covered_quantity <= 0 or entry_price <= 0 or not (Decimal("0") < stop_loss_pct < 1):
        raise ValueError("Stopp-Parameter sind unguelftig.")

    if record.side == "buy":
        side = "sell"
        raw_stop = entry_price * (Decimal("1") - stop_loss_pct)
        rounding = "sell"
    elif record.side == "sell":
        side = "buy"
        raw_stop = entry_price * (Decimal("1") + stop_loss_pct)
        rounding = "buy"
    else:
        raise ValueError(f"Fuer {record.side} kann kein Schutz-Stopp gebaut werden.")

    stop_price = round_price(raw_stop, price_step, rounding)
    if stop_price <= 0:
        raise ValueError("Der Schutz-Stopp wuerde bei 0 oder darunter liegen.")
    return StopOrderPlan(
        symbol=record.symbol,
        side=side,
        amount=covered_quantity,
        stop_price=stop_price,
        client_order_id=f"STOP-{record.client_order_id}",
        params={
            "stopPrice": float(stop_price),
            "reduceOnly": True,
            "clientOrderId": f"STOP-{record.client_order_id}",
        },
    )


def place_protective_stop(
    exchange: Any,
    plan: StopOrderPlan,
    *,
    call: Callable[..., Any],
) -> StopOrderResult:
    """Place a real exchange stop when ccxt reports support; otherwise report why not."""
    has = getattr(exchange, "has", {}) or {}
    if has.get("createOrder"):
        payload = call(
            "Schutz-Stopp",
            exchange.createOrder,
            plan.symbol,
            "stop_loss",
            plan.side,
            float(plan.amount),
            float(plan.stop_price),
            dict(plan.params),
        )
        return StopOrderResult(placed=True, reason="exchange_stop_order", payload=payload)
    if has.get("createStopOrder") and callable(getattr(exchange, "createStopOrder", None)):
        payload = call(
            "Schutz-Stopp",
            exchange.createStopOrder,
            plan.symbol,
            plan.side,
            float(plan.amount),
            float(plan.stop_price),
            dict(plan.params),
        )
        return StopOrderResult(placed=True, reason="exchange_stop_order", payload=payload)
    return StopOrderResult(
        placed=False,
        reason="Die Boerse meldet keine ccxt-Unterstuetzung fuer echte Stop-Orders.",
    )
