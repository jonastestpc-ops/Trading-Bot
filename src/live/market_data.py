"""Turn generic ccxt-shaped responses into deterministic risk inputs.

No exchange library is imported here. Missing or malformed market data stays
missing; the risk layer then blocks instead of guessing.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from .config import LiveConfig
from .risk import MarketSnapshot, Position, RiskState


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _first_positive(ticker: dict[str, Any], names: Iterable[str]) -> Decimal | None:
    for name in names:
        number = _dec(ticker.get(name))
        if number is not None and number > 0:
            return number
    return None


def build_market_snapshot(
    ticker: dict[str, Any],
    *,
    symbol: str,
    config: LiveConfig,
) -> MarketSnapshot:
    """Build a snapshot from one ccxt ticker without touching the network."""
    price = _first_positive(ticker, ("last", "close", "mid"))
    bid = _first_positive(ticker, ("bid", "bidPrice"))
    ask = _first_positive(ticker, ("ask", "askPrice"))

    if price is None and bid is not None and ask is not None:
        price = (bid + ask) / Decimal("2")

    spread: Decimal | None = None
    if bid is not None and ask is not None and ask >= bid:
        midpoint = (bid + ask) / Decimal("2")
        if midpoint > 0:
            spread = (ask - bid) / midpoint

    volume = _dec(ticker.get("quoteVolume"))
    if volume is None:
        base_volume = _dec(ticker.get("baseVolume"))
        if base_volume is not None and price is not None:
            volume = base_volume * price

    stop: Decimal | None = None
    if price is not None and price > 0:
        stop = price * (Decimal("1") - config.protective_stop_pct)

    return MarketSnapshot(
        symbol=str(symbol).upper(),
        price=price if price is not None else Decimal("0"),
        volume_quote_24h=volume,
        spread_pct=spread,
        stop_price=stop,
    )


def _balance_total(entry: Any) -> Decimal | None:
    if isinstance(entry, dict):
        total = _dec(entry.get("total"))
        if total is not None:
            return total
        free = _dec(entry.get("free")) or Decimal("0")
        used = _dec(entry.get("used")) or Decimal("0")
        return free + used
    return _dec(entry)


def build_risk_state(
    balance: dict[str, Any],
    *,
    symbol: str,
    config: LiveConfig,
    exchange_positions: list[dict[str, Any]] | None = None,
) -> RiskState:
    """Derive equity and positions from generic balances/positions.

    Realized daily PnL and today's trade count are unknown from these calls.
    They stay at zero and are documented instead of being invented.
    """
    quote = str(symbol).upper().split("/")[-1]
    equity = _balance_total(balance.get(quote)) or Decimal("0")
    peak = max(equity, config.capital_limit_eur)

    positions: list[Position] = []
    if exchange_positions:
        for item in exchange_positions:
            item_symbol = str(item.get("symbol") or "").upper()
            amount = _dec(
                item.get("contracts")
                if item.get("contracts") is not None
                else item.get("amount")
            )
            if not item_symbol or amount is None or amount <= 0:
                continue
            entry_price = _dec(item.get("entryPrice"))
            positions.append(
                Position(symbol=item_symbol, quantity=amount, avg_price=entry_price)
            )
    else:
        for currency, entry in balance.items():
            name = str(currency).upper()
            amount = _balance_total(entry)
            if name == quote or amount is None or amount <= 0:
                continue
            positions.append(Position(symbol=f"{name}/{quote}", quantity=amount))

    return RiskState(
        equity=equity,
        peak_equity=peak,
        realized_pnl_today=Decimal("0"),
        open_positions=tuple(positions),
        trades_today=0,
    )
