"""Independent, deterministic live risk layer.

This module never imports an exchange library and never reads credentials. It
only evaluates plain values supplied by the caller, so the same order either
passes or fails regardless of model output, timing, or exchange implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from .kill_switch import active_kill_paths


def _dec(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None or value == "":
        return default
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default
    return number if number.is_finite() else default


@dataclass(frozen=True)
class LiveRiskConfig:
    """Conservative values approved for the start of phase 3."""

    max_allocation_per_coin_pct: Decimal = Decimal("0.15")
    max_open_positions: int = 3
    max_trade_risk_pct: Decimal = Decimal("0.01")
    max_daily_loss_pct: Decimal = Decimal("0.03")
    max_drawdown_pct: Decimal = Decimal("0.08")
    min_24h_volume_quote: Decimal = Decimal("1000000")
    max_spread_pct: Decimal = Decimal("0.005")

    def __post_init__(self) -> None:
        def ratio(name: str, value: Any, upper: Decimal) -> None:
            number = _dec(value, Decimal("-1"))
            if not (Decimal("0") < number <= upper):
                raise ValueError(f"{name} muss groesser als 0 und hoechstens {upper} sein.")
            object.__setattr__(self, name, number)

        ratio("max_allocation_per_coin_pct", self.max_allocation_per_coin_pct, Decimal("1"))
        ratio("max_trade_risk_pct", self.max_trade_risk_pct, Decimal("0.10"))
        ratio("max_daily_loss_pct", self.max_daily_loss_pct, Decimal("0.50"))
        ratio("max_drawdown_pct", self.max_drawdown_pct, Decimal("1"))
        ratio("max_spread_pct", self.max_spread_pct, Decimal("0.10"))

        if int(self.max_open_positions) < 1:
            raise ValueError("Mindestens eine Position muss erlaubt sein.")
        object.__setattr__(self, "max_open_positions", int(self.max_open_positions))

        volume = _dec(self.min_24h_volume_quote, Decimal("-1"))
        if volume < 0:
            raise ValueError("Das Mindest-24h-Volumen darf nicht negativ sein.")
        object.__setattr__(self, "min_24h_volume_quote", volume)


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    price: Decimal
    volume_quote_24h: Decimal | None = None
    spread_pct: Decimal | None = None
    stop_price: Decimal | None = None


@dataclass(frozen=True)
class Position:
    symbol: str
    quantity: Decimal
    avg_price: Decimal | None = None


@dataclass(frozen=True)
class RiskState:
    equity: Decimal
    peak_equity: Decimal
    realized_pnl_today: Decimal = Decimal("0")
    open_positions: tuple[Position, ...] = ()
    trades_today: int = 0


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reasons: tuple[str, ...]
    requested_quantity: Decimal
    max_quantity: Decimal
    equity: Decimal


def evaluate_order(
    *,
    order: Any,
    state: RiskState,
    market: MarketSnapshot,
    config: LiveRiskConfig | None = None,
    kill_active: bool = False,
) -> RiskDecision:
    """Evaluate one order with no hidden state and no side effects."""
    cfg = config or LiveRiskConfig()
    reasons: list[str] = []
    quantity = _dec(order.quantity)
    price = _dec(order.price)
    symbol = str(getattr(order, "symbol", "")).strip().upper()
    side = str(getattr(order, "side", "")).strip().lower()
    max_quantity = Decimal("0")

    if kill_active:
        reasons.append("Not-Aus aktiv: neue Orders sind blockiert.")
    if not symbol:
        reasons.append("Symbol fehlt.")
    if side not in {"buy", "sell"}:
        reasons.append(f"Nicht unterstuetzte Orderseite: {side or '-'}.")
    if quantity <= 0:
        reasons.append("Die Menge muss groesser als 0 sein.")
    if price <= 0:
        reasons.append("Der Preis muss groesser als 0 sein.")

    equity = _dec(state.equity)
    peak = _dec(state.peak_equity)
    if equity <= 0 or peak <= 0:
        reasons.append("Equity oder Peak-Equity ist nicht gueltig.")
        return RiskDecision(False, tuple(reasons), quantity, Decimal("0"), equity)
    if peak < equity:
        peak = equity

    daily_loss = -_dec(state.realized_pnl_today)
    if daily_loss >= peak * cfg.max_daily_loss_pct:
        reasons.append(f"Tagesverlustlimit von {cfg.max_daily_loss_pct:.2%} erreicht.")
    drawdown = (peak - equity) / peak
    if drawdown >= cfg.max_drawdown_pct:
        reasons.append(f"Drawdown-Limit von {cfg.max_drawdown_pct:.2%} erreicht.")

    volume = _dec(market.volume_quote_24h) if market.volume_quote_24h is not None else None
    spread = _dec(market.spread_pct) if market.spread_pct is not None else None
    if volume is None:
        reasons.append("24h-Volumen fehlt; Order wird aus Sicherheitsgruenden blockiert.")
    elif volume < cfg.min_24h_volume_quote:
        reasons.append(
            f"24h-Volumen {volume} unter dem Minimum {cfg.min_24h_volume_quote}."
        )
    if spread is None:
        reasons.append("Spread fehlt; Order wird aus Sicherheitsgruenden blockiert.")
    elif spread > cfg.max_spread_pct:
        reasons.append(f"Spread {spread:.4%} ueber dem Maximum {cfg.max_spread_pct:.2%}.")

    positions = tuple(
        position for position in state.open_positions if _dec(position.quantity) > 0
    )
    own_quantity = sum(
        (_dec(position.quantity) for position in positions if str(position.symbol).upper() == symbol),
        Decimal("0"),
    )
    own_value = sum(
        (
            _dec(position.quantity) * (_dec(position.avg_price) or price)
            for position in positions
            if str(position.symbol).upper() == symbol
        ),
        Decimal("0"),
    )

    if side == "buy":
        new_symbol = own_quantity <= 0 and not any(
            str(position.symbol).upper() == symbol for position in positions
        )
        if new_symbol and len({str(p.symbol).upper() for p in positions}) >= cfg.max_open_positions:
            reasons.append(f"Maximale Anzahl offener Positionen ({cfg.max_open_positions}) erreicht.")
        available_value = equity * cfg.max_allocation_per_coin_pct - own_value
        if available_value <= 0:
            reasons.append(f"Allokationslimit von {cfg.max_allocation_per_coin_pct:.0%} bereits erreicht.")
        else:
            max_quantity = available_value / price

        stop = _dec(market.stop_price) if market.stop_price is not None else Decimal("0")
        if stop <= 0 or stop >= price:
            reasons.append("Fuer Kaeufe ist ein gueltiger Stop-Preis unterhalb des Einstiegs erforderlich.")
        else:
            risk_budget = equity * cfg.max_trade_risk_pct
            risk_per_unit = price - stop
            max_risk_quantity = risk_budget / risk_per_unit
            max_quantity = min(max_quantity, max_risk_quantity)
    elif side == "sell":
        if own_quantity <= 0:
            reasons.append("Verkauf ohne vorhandene Position ist nicht erlaubt.")
        max_quantity = own_quantity
        if quantity > own_quantity:
            reasons.append("Verkaufsmenge uebersteigt die vorhandene Position.")

    if quantity > max_quantity:
        reasons.append(
            f"Menge {quantity} ueberschreitet das Risikomaximum {max_quantity}."
        )

    return RiskDecision(
        allowed=not reasons,
        reasons=tuple(reasons),
        requested_quantity=quantity,
        max_quantity=max_quantity,
        equity=equity,
    )


class LiveRiskGuard:
    """Adapter-facing guard that always consults the kill switch first."""

    def __init__(
        self,
        state_provider: Callable[[], RiskState],
        market_provider: Callable[[str], MarketSnapshot],
        config: LiveRiskConfig | None = None,
        kill_paths: tuple[Path, ...] | list[Path] | None = None,
    ) -> None:
        self._state_provider = state_provider
        self._market_provider = market_provider
        self._config = config or LiveRiskConfig()
        self._kill_paths = tuple(kill_paths) if kill_paths is not None else None

    def __repr__(self) -> str:
        return f"LiveRiskGuard(config={self._config!r})"

    def authorize(self, order: Any) -> dict[str, Any]:
        if active_kill_paths(self._kill_paths):
            return {"allowed": False, "reason": "Not-Aus aktiv: neue Orders sind blockiert."}
        try:
            state = self._state_provider()
            market = self._market_provider(str(getattr(order, "symbol", "")))
        except Exception as exc:
            # Never surface provider details: they may contain URLs or credentials.
            return {
                "allowed": False,
                "reason": f"Risikodaten nicht verfuegbar ({type(exc).__name__}).",
            }
        decision = evaluate_order(
            order=order,
            state=state,
            market=market,
            config=self._config,
            kill_active=False,
        )
        if not decision.allowed:
            return {"allowed": False, "reason": "; ".join(decision.reasons)}
        return {"allowed": True, "max_quantity": str(decision.max_quantity)}
