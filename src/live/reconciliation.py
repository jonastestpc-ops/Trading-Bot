"""Compare local positions with exchange balances (exchange independent)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

DEFAULT_TOLERANCE = Decimal("0.00000001")


@dataclass(frozen=True)
class ReconciliationResult:
    ok: bool
    mismatches: tuple[str, ...]
    balances: dict[str, Decimal]
    local_positions: tuple[dict[str, Any], ...]
    note: str = ""


def _decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")
    return number if number.is_finite() else Decimal("0")


def normalize_balances(payload: dict[str, Any] | None) -> dict[str, Decimal]:
    """Read only standard ccxt balance fields; never touch raw credential data."""
    if not isinstance(payload, dict):
        return {}
    result: dict[str, Decimal] = {}
    for currency, values in payload.items():
        if currency in {"free", "used", "total", "info"} or not isinstance(values, dict):
            continue
        result[str(currency).upper()] = _decimal(values.get("total"))
    return result


def _base_asset(position: dict[str, Any]) -> str:
    explicit = position.get("base") or position.get("asset")
    if explicit:
        return str(explicit).upper()
    symbol = str(position.get("symbol") or "").upper()
    return symbol.split("/")[0] if "/" in symbol else symbol


def compare_positions(
    local_positions: list[dict[str, Any]] | None,
    balances: dict[str, Any] | None,
    *,
    quote_currency: str = "USDT",
    local_cash: Decimal | None = None,
    tolerance: Decimal = DEFAULT_TOLERANCE,
) -> ReconciliationResult:
    normalized = normalize_balances(balances)
    positions = tuple(local_positions or ())
    mismatches: list[str] = []

    if not local_positions:
        return ReconciliationResult(
            ok=True,
            mismatches=(),
            balances=normalized,
            local_positions=positions,
            note="Keine lokalen Positionen uebergeben; Abgleich nicht moeglich.",
        )

    expected: dict[str, Decimal] = {}
    for position in positions:
        asset = _base_asset(position)
        if not asset:
            mismatches.append("Lokale Position ohne erkennbaren Basis-Asset.")
            continue
        quantity = _decimal(position.get("quantity") if "quantity" in position else position.get("qty"))
        expected[asset] = expected.get(asset, Decimal("0")) + quantity

    for asset, quantity in expected.items():
        exchange_quantity = normalized.get(asset, Decimal("0"))
        difference = abs(exchange_quantity - quantity)
        if difference > tolerance:
            mismatches.append(
                f"{asset}: lokal {quantity}, Boerse {exchange_quantity}, Abweichung {difference}."
            )

    quote = quote_currency.upper()
    if local_cash is not None:
        exchange_cash = normalized.get(quote, Decimal("0"))
        difference = abs(exchange_cash - _decimal(local_cash))
        if difference > tolerance:
            mismatches.append(
                f"{quote}: lokal {local_cash}, Boerse {exchange_cash}, Abweichung {difference}."
            )

    for asset, exchange_quantity in normalized.items():
        if asset == quote or asset in expected:
            continue
        if exchange_quantity > tolerance:
            mismatches.append(f"Unerwarteter Kontostand: {asset} {exchange_quantity}.")

    return ReconciliationResult(
        ok=not mismatches,
        mismatches=tuple(mismatches),
        balances=normalized,
        local_positions=positions,
    )
