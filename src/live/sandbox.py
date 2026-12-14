"""Read-only sandbox probe for phase 4.

This module may contact an exchange, but only with diagnostic read methods.
It never creates, cancels or modifies an order. It is imported lazily by the UI
so the paper path never loads ccxt.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from .config import LiveConfig
from .market_data import build_market_snapshot, build_risk_state
from .risk import MarketSnapshot, RiskState
from .sandbox_gates import evaluate_readonly_sandbox_gates


@dataclass(frozen=True)
class SandboxProbe:
    ok: bool
    reasons: tuple[str, ...]
    exchange_id: str
    symbol: str
    market_count: int
    price: Decimal | None
    volume_quote_24h: Decimal | None
    spread_pct: Decimal | None
    quote_balance: Decimal | None
    open_orders: int
    position_count: int
    market: MarketSnapshot | None
    state: RiskState | None

    def as_dict(self) -> dict[str, Any]:
        def text(value: Decimal | None) -> str | None:
            return str(value) if value is not None else None

        return {
            "ok": self.ok,
            "reasons": list(self.reasons),
            "exchange_id": self.exchange_id,
            "symbol": self.symbol,
            "market_count": self.market_count,
            "price": text(self.price),
            "volume_quote_24h": text(self.volume_quote_24h),
            "spread_pct": text(self.spread_pct),
            "quote_balance": text(self.quote_balance),
            "open_orders": self.open_orders,
            "position_count": self.position_count,
            "orders_sent": False,
        }


def _safe_read(name: str, method: Callable[..., Any], *args: Any) -> tuple[Any | None, str | None]:
    """Return a value or a secret-free reason; never echo exception text."""
    try:
        return method(*args), None
    except Exception as exc:
        return None, f"{name} nicht verfügbar ({type(exc).__name__})."


def probe_sandbox(
    config: LiveConfig,
    *,
    symbol: str = "BTC/USDT",
    exchange_factory: Callable[..., Any] | None = None,
) -> SandboxProbe:
    """Run read-only checks and build risk inputs. No order method is called."""
    gate = evaluate_readonly_sandbox_gates(config)
    if not gate.allowed:
        return SandboxProbe(
            ok=False,
            reasons=gate.reasons,
            exchange_id=str(config.exchange_id),
            symbol=symbol.upper(),
            market_count=0,
            price=None,
            volume_quote_24h=None,
            spread_pct=None,
            quote_balance=None,
            open_orders=0,
            position_count=0,
            market=None,
            state=None,
        )

    # Imported here so importing src.live / the paper app never loads ccxt.
    from .adapter import build_readonly_exchange

    exchange = build_readonly_exchange(config, exchange_factory)
    reasons: list[str] = []

    markets, error = _safe_read("load_markets", exchange.load_markets)
    if error:
        reasons.append(error)
        markets = None
    market_count = len(markets) if isinstance(markets, dict) else 0
    if not market_count:
        reasons.append("Keine Marktliste verfügbar.")

    ticker, error = _safe_read("fetch_ticker", exchange.fetch_ticker, symbol)
    if error:
        reasons.append(error)
    if not isinstance(ticker, dict):
        reasons.append("Kein Ticker verfügbar.")
        ticker = {}

    balance, error = _safe_read("fetch_balance", exchange.fetch_balance)
    if error:
        reasons.append(error)
    if not isinstance(balance, dict):
        reasons.append("Keine Salden verfügbar.")
        balance = {}

    open_orders, error = _safe_read("fetch_open_orders", exchange.fetch_open_orders, symbol)
    if error:
        reasons.append(error)
    if not isinstance(open_orders, list):
        reasons.append("Offene Orders konnten nicht gelesen werden.")
        open_orders = []

    exchange_positions: list[dict[str, Any]] | None = None
    has = getattr(exchange, "has", {}) or {}
    if has.get("fetchPositions"):
        positions, error = _safe_read("fetch_positions", exchange.fetch_positions)
        if error:
            reasons.append(error)
        elif isinstance(positions, list):
            exchange_positions = [item for item in positions if isinstance(item, dict)]

    market = build_market_snapshot(ticker, symbol=symbol, config=config)
    state = build_risk_state(
        balance,
        symbol=symbol,
        config=config,
        exchange_positions=exchange_positions,
    )
    if market.price <= 0:
        reasons.append("Der Ticker lieferte keinen gueltigen Preis.")
    if state.equity <= 0:
        reasons.append("Die Quote-Salden lieferten keine gueltige Equity.")

    return SandboxProbe(
        ok=not reasons,
        reasons=tuple(reasons),
        exchange_id=str(config.exchange_id),
        symbol=symbol.upper(),
        market_count=market_count,
        price=market.price if market.price > 0 else None,
        volume_quote_24h=market.volume_quote_24h,
        spread_pct=market.spread_pct,
        quote_balance=state.equity if state.equity > 0 else None,
        open_orders=len(open_orders),
        position_count=len(state.open_positions),
        market=market,
        state=state,
    )
