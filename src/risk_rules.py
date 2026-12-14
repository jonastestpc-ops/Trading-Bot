from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .utils import fmt_money, to_decimal

TargetMode = Literal["portfolio_value", "cash_value"]
TargetAction = Literal["pause_new_buys", "manage_positions_only", "simulate_sell_all"]


@dataclass
class RiskConfig:
    max_position_pct: float = 0.50
    max_order_value: Decimal = Decimal("500.00")
    daily_loss_limit: Decimal = Decimal("100.00")
    total_loss_limit: Decimal = Decimal("300.00")
    max_trades_per_day: int = 10
    min_minutes_between_trades: int = 0
    fee_pct: float = 0.001
    slippage_pct: float = 0.0005
    max_data_age_minutes: int = 60 * 24 * 3
    allow_new_buys_after_target: bool = False
    cash_reserve: Decimal = Decimal("0.00")


@dataclass
class RiskCheckResult:
    allowed: bool
    reasons: list[str]


def can_open_new_buy(
    *,
    cash: Decimal,
    order_value: Decimal,
    total_value: Decimal,
    today_trade_count: int,
    realized_pnl_today: Decimal,
    realized_pnl_total: Decimal,
    last_trade_ts: str | None,
    now_ts: str,
    cfg: RiskConfig,
    data_is_fresh: bool,
    target_reached_blocks_buys: bool,
    bot_paused: bool,
) -> RiskCheckResult:
    reasons: list[str] = []
    if bot_paused:
        reasons.append("Bot ist pausiert.")
    if not data_is_fresh:
        reasons.append("Daten sind veraltet oder fehlen; neue Trades sind blockiert.")
    if target_reached_blocks_buys and not cfg.allow_new_buys_after_target:
        reasons.append("Zielregel aktiv: Keine neuen Kaeufe nach Zielerreichung.")
    if order_value <= 0:
        reasons.append("Orderwert muss groesser als 0 sein.")
    if order_value > cash:
        reasons.append("Unzureichendes virtuelles Bargeld.")
    total_order_cost = order_value * (Decimal("1") + Decimal(str(cfg.fee_pct)) + Decimal(str(cfg.slippage_pct)))
    if cash - total_order_cost < cfg.cash_reserve:
        reasons.append(f"Der virtuelle Mindest-Bargeldbestand von {cfg.cash_reserve} € würde unterschritten.")
    if order_value > cfg.max_order_value:
        reasons.append(f"Maximale Ordergröße überschritten ({cfg.max_order_value} €).")
    if total_value > 0 and (order_value / total_value) > Decimal(str(cfg.max_position_pct)):
        reasons.append(f"Maximaler Portfolioanteil pro Trade ueberschritten ({cfg.max_position_pct:.0%}).")
    if today_trade_count >= cfg.max_trades_per_day:
        reasons.append("Maximale Anzahl Trades pro Tag erreicht.")
    # Loss limits compare realized losses (conservative/simple for this version)
    if realized_pnl_today <= -abs(cfg.daily_loss_limit):
        reasons.append("Tages-Verlustlimit erreicht.")
    if realized_pnl_total <= -abs(cfg.total_loss_limit):
        reasons.append("Gesamt-Verlustlimit erreicht.")

    if last_trade_ts and cfg.min_minutes_between_trades > 0:
        try:
            from datetime import datetime
            last = datetime.fromisoformat(last_trade_ts.replace("Z", "+00:00"))
            now = datetime.fromisoformat(now_ts.replace("Z", "+00:00"))
            minutes = (now - last).total_seconds() / 60.0
            if minutes < cfg.min_minutes_between_trades:
                reasons.append("Mindestabstand zwischen Trades noch nicht erreicht.")
        except Exception:
            # If parsing fails, do not block for this reason alone; log handled by caller.
            pass

    return RiskCheckResult(allowed=len(reasons) == 0, reasons=reasons)


def can_sell(*, has_position: bool, quantity: Decimal, bot_paused: bool, data_is_fresh: bool, allow_sell_when_paused: bool = False) -> RiskCheckResult:
    reasons: list[str] = []
    if not has_position or quantity <= 0:
        reasons.append("Keine offene Position vorhanden.")
    if not data_is_fresh:
        reasons.append("Daten sind veraltet oder fehlen; Verkauf wird aus Sicherheitsgruenden blockiert.")
    if bot_paused and not allow_sell_when_paused:
        reasons.append("Bot ist pausiert.")
    return RiskCheckResult(allowed=len(reasons) == 0, reasons=reasons)


def target_reached(mode: TargetMode, target_value: Decimal | None, *, total_value: Decimal, cash: Decimal) -> bool:
    if target_value is None:
        return False
    target_value = to_decimal(target_value)
    if mode == "cash_value":
        return cash >= target_value
    return total_value >= target_value
