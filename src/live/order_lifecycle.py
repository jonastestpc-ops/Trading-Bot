"""Local order lifecycle and idempotency records (exchange independent)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import Any

NEW = "new"
SUBMITTED = "submitted"
PARTIALLY_FILLED = "partially_filled"
FILLED = "filled"
CANCELED = "canceled"
REJECTED = "rejected"
EXPIRED = "expired"
UNKNOWN = "unknown"

LIFECYCLE_STATUSES = (
    NEW,
    SUBMITTED,
    PARTIALLY_FILLED,
    FILLED,
    CANCELED,
    REJECTED,
    EXPIRED,
    UNKNOWN,
)

_STATUS_ALIASES = {
    "new": NEW,
    "created": NEW,
    "open": SUBMITTED,
    "submitted": SUBMITTED,
    "accepted": SUBMITTED,
    "partial": PARTIALLY_FILLED,
    "partially_filled": PARTIALLY_FILLED,
    "filled": FILLED,
    "closed": FILLED,
    "done": FILLED,
    "cancel": CANCELED,
    "canceled": CANCELED,
    "cancelled": CANCELED,
    "reject": REJECTED,
    "rejected": REJECTED,
    "expire": EXPIRED,
    "expired": EXPIRED,
    "unknown": UNKNOWN,
}


def normalize_status(value: Any) -> str:
    if value is None:
        return UNKNOWN
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return _STATUS_ALIASES.get(key, UNKNOWN)


def as_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None or value == "":
        return default
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default
    return number if number.is_finite() else default


@dataclass(frozen=True)
class OrderRecord:
    client_order_id: str
    symbol: str
    side: str
    requested_quantity: Decimal
    limit_price: Decimal
    status: str = NEW
    exchange_order_id: str | None = None
    filled_quantity: Decimal = Decimal("0")
    average_price: Decimal | None = None
    history: tuple[str, ...] = ()
    raw: dict[str, Any] | None = None

    @property
    def remaining_quantity(self) -> Decimal:
        return max(Decimal("0"), self.requested_quantity - self.filled_quantity)


def _payload_update(payload: dict[str, Any], record: OrderRecord) -> dict[str, Any]:
    filled = as_decimal(payload.get("filled"), Decimal("0"))
    amount = as_decimal(payload.get("amount"), Decimal("0"))
    remaining = as_decimal(payload.get("remaining"), Decimal("-1"))
    if filled <= 0 and amount > 0 and remaining >= 0:
        filled = max(Decimal("0"), amount - remaining)

    status = normalize_status(payload.get("status"))
    if status == FILLED and filled <= 0:
        filled = record.requested_quantity
    if (
        status in {NEW, SUBMITTED, UNKNOWN}
        and filled > 0
        and filled < record.requested_quantity
    ):
        status = PARTIALLY_FILLED

    exchange_id = payload.get("id") or payload.get("orderId") or payload.get("order_id")
    average = payload.get("average") or payload.get("price") or payload.get("limitPrice")
    if average in (None, ""):
        average_value = None
    else:
        average_value = as_decimal(average, Decimal("0")) or None
    return {
        "status": status,
        "exchange_order_id": str(exchange_id) if exchange_id not in (None, "") else None,
        "filled_quantity": filled,
        "average_price": average_value,
        "raw": dict(payload),
    }


class OrderLifecycle:
    """In-memory ledger; one record per client order id."""

    def __init__(self) -> None:
        self._by_client: dict[str, OrderRecord] = {}
        self._by_exchange: dict[str, OrderRecord] = {}
        self._lock = Lock()

    def get_or_create(
        self,
        client_order_id: str,
        symbol: str,
        side: str,
        quantity: Decimal,
        price: Decimal,
    ) -> tuple[OrderRecord, bool]:
        with self._lock:
            existing = self._by_client.get(client_order_id)
            if existing is not None:
                return existing, False
            record = OrderRecord(
                client_order_id=client_order_id,
                symbol=symbol,
                side=side,
                requested_quantity=quantity,
                limit_price=price,
                status=NEW,
                history=(NEW,),
            )
            self._by_client[client_order_id] = record
            return record, True

    def get(
        self,
        *,
        client_order_id: str | None = None,
        exchange_order_id: str | None = None,
    ) -> OrderRecord | None:
        with self._lock:
            if client_order_id is not None:
                return self._by_client.get(client_order_id)
            if exchange_order_id is not None:
                return self._by_exchange.get(exchange_order_id)
            return None

    def update(
        self,
        client_order_id: str,
        *,
        status: str | None = None,
        exchange_order_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> OrderRecord:
        with self._lock:
            record = self._by_client.get(client_order_id)
            if record is None:
                raise KeyError(f"Unbekannte client_order_id: {client_order_id}")
            changes: dict[str, Any] = {}
            if payload:
                changes.update(_payload_update(payload, record))
            if status is not None:
                changes["status"] = normalize_status(status)
            if exchange_order_id is not None:
                changes["exchange_order_id"] = str(exchange_order_id)
            next_status = changes.get("status", record.status)
            history = record.history + (next_status,) if next_status != record.status else record.history
            record = replace(record, **changes, history=history)
            self._by_client[client_order_id] = record
            if record.exchange_order_id:
                self._by_exchange[record.exchange_order_id] = record
            return record

    def all(self) -> list[OrderRecord]:
        with self._lock:
            return list(self._by_client.values())
