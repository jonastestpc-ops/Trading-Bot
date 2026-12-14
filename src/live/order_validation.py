"""Generic ccxt market-rule validation: precision, min notional and slippage."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from typing import Any


class OrderValidationError(ValueError):
    """Raised before an invalid order can reach the exchange."""


@dataclass(frozen=True)
class SymbolRules:
    symbol: str
    active: bool
    amount_min: Decimal | None
    amount_max: Decimal | None
    price_min: Decimal | None
    cost_min: Decimal | None
    amount_step: Decimal | None
    price_step: Decimal | None

    @classmethod
    def from_market(cls, symbol: str, market: dict[str, Any]) -> "SymbolRules":
        limits = market.get("limits") or {}
        precision = market.get("precision") or {}

        def limit(name: str) -> Decimal | None:
            value = (limits.get(name) or {}).get("min")
            return _decimal_or_none(value)

        return cls(
            symbol=symbol,
            active=bool(market.get("active", True)),
            amount_min=limit("amount"),
            amount_max=_decimal_or_none((limits.get("amount") or {}).get("max")),
            price_min=limit("price"),
            cost_min=limit("cost"),
            amount_step=_step_or_none(precision.get("amount")),
            price_step=_step_or_none(precision.get("price")),
        )


@dataclass(frozen=True)
class ValidatedOrder:
    symbol: str
    side: str
    amount: Decimal
    price: Decimal
    reference_price: Decimal


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _step_or_none(value: Any) -> Decimal | None:
    number = _decimal_or_none(value)
    if number is None or number <= 0:
        return None
    # ccxt uses either decimal places (int) or an explicit increment (float).
    if number == number.to_integral_value() and number >= 1:
        return Decimal(1).scaleb(-int(number))
    return number


def _round(value: Decimal, step: Decimal | None, mode: str) -> Decimal:
    if step is None:
        return value
    units = (value / step).to_integral_value(rounding=mode)
    return units * step


def round_price(value: Decimal, step: Decimal | None, side: str) -> Decimal:
    """Never pay more / sell for less than intended after precision rounding."""
    mode = ROUND_FLOOR if side == "buy" else ROUND_CEILING
    return _round(value, step, mode)


def load_symbol_rules(exchange: Any, symbol: str) -> SymbolRules:
    markets = getattr(exchange, "markets", None)
    if not markets and callable(getattr(exchange, "load_markets", None)):
        exchange.load_markets()
        markets = getattr(exchange, "markets", None)
    lookup = getattr(exchange, "market", None)
    market = None
    if callable(lookup):
        try:
            market = lookup(symbol)
        except Exception:
            market = None
    if market is None and isinstance(markets, dict):
        market = markets.get(symbol)
    if not isinstance(market, dict):
        raise OrderValidationError(f"Fuer {symbol} liegen keine gueltigen Marktregeln vor.")
    return SymbolRules.from_market(symbol, market)


def validate_and_round(
    *,
    symbol: str,
    side: str,
    amount: Decimal,
    price: Decimal,
    rules: SymbolRules,
    max_slippage_pct: Decimal,
    reference_price: Decimal | None = None,
) -> ValidatedOrder:
    """Reject invalid orders locally and clamp limit prices to max slippage."""
    side = side.strip().lower()
    if side not in {"buy", "sell"}:
        raise OrderValidationError(f"Nicht unterstuetzte Orderseite: {side}")
    if not rules.active:
        raise OrderValidationError(f"{symbol} ist nicht aktiv handelbar.")
    if not amount.is_finite() or amount <= 0:
        raise OrderValidationError("Die Menge muss groesser als 0 sein.")
    if not price.is_finite() or price <= 0:
        raise OrderValidationError("Der Preis muss groesser als 0 sein.")

    reference = reference_price if reference_price is not None else price
    if not reference.is_finite() or reference <= 0:
        raise OrderValidationError("Der Referenzpreis muss groesser als 0 sein.")

    if max_slippage_pct > 0:
        if side == "buy":
            cap = reference * (Decimal("1") + max_slippage_pct)
            if price > cap:
                price = cap
        else:
            floor = reference * (Decimal("1") - max_slippage_pct)
            if price < floor:
                price = floor

    price = round_price(price, rules.price_step, side)
    amount = _round(amount, rules.amount_step, ROUND_FLOOR)
    if price <= 0 or amount <= 0:
        raise OrderValidationError("Nach der Preis-/Mengenrundung ist die Order unguelftig.")
    if rules.price_min is not None and price < rules.price_min:
        raise OrderValidationError(f"Preis {price} liegt unter dem Minimum {rules.price_min}.")
    if rules.amount_min is not None and amount < rules.amount_min:
        raise OrderValidationError(f"Menge {amount} liegt unter dem Minimum {rules.amount_min}.")
    if rules.amount_max is not None and amount > rules.amount_max:
        raise OrderValidationError(f"Menge {amount} liegt ueber dem Maximum {rules.amount_max}.")

    notional = amount * price
    if rules.cost_min is not None and notional < rules.cost_min:
        raise OrderValidationError(
            f"Mindest-Orderwert unterschritten: {notional} < {rules.cost_min}."
        )
    return ValidatedOrder(
        symbol=symbol,
        side=side,
        amount=amount,
        price=price,
        reference_price=reference,
    )
