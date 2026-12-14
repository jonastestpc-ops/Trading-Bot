from __future__ import annotations

from decimal import Decimal

from src.risk_rules import RiskConfig, can_open_new_buy, target_reached


def test_target_reached_portfolio_and_cash_modes():
    assert target_reached("portfolio_value", Decimal("100"), total_value=Decimal("100"), cash=Decimal("20"))
    assert not target_reached("portfolio_value", Decimal("100"), total_value=Decimal("99.99"), cash=Decimal("200"))
    assert target_reached("cash_value", Decimal("100"), total_value=Decimal("80"), cash=Decimal("100"))
    assert not target_reached("cash_value", Decimal("100"), total_value=Decimal("150"), cash=Decimal("99"))


def test_buy_blocked_when_target_reached_and_data_stale_or_limits_hit():
    cfg = RiskConfig(max_order_value=Decimal("100"), max_position_pct=0.5, max_trades_per_day=2)

    blocked_target = can_open_new_buy(
        cash=Decimal("1000"), order_value=Decimal("50"), total_value=Decimal("1000"),
        today_trade_count=0, realized_pnl_today=Decimal("0"), realized_pnl_total=Decimal("0"),
        last_trade_ts=None, now_ts="2024-01-01T00:00:00+00:00", cfg=cfg,
        data_is_fresh=True, target_reached_blocks_buys=True, bot_paused=False,
    )
    assert not blocked_target.allowed
    assert any("Zielregel" in r for r in blocked_target.reasons)

    blocked_data = can_open_new_buy(
        cash=Decimal("1000"), order_value=Decimal("50"), total_value=Decimal("1000"),
        today_trade_count=0, realized_pnl_today=Decimal("0"), realized_pnl_total=Decimal("0"),
        last_trade_ts=None, now_ts="2024-01-01T00:00:00+00:00", cfg=cfg,
        data_is_fresh=False, target_reached_blocks_buys=False, bot_paused=False,
    )
    assert not blocked_data.allowed
    assert any("veraltet" in r.lower() or "Daten" in r for r in blocked_data.reasons)

    blocked_loss = can_open_new_buy(
        cash=Decimal("1000"), order_value=Decimal("50"), total_value=Decimal("1000"),
        today_trade_count=0, realized_pnl_today=Decimal("-100"), realized_pnl_total=Decimal("-100"),
        last_trade_ts=None, now_ts="2024-01-01T00:00:00+00:00", cfg=cfg,
        data_is_fresh=True, target_reached_blocks_buys=False, bot_paused=False,
    )
    assert not blocked_loss.allowed
    assert any("Verlustlimit" in r for r in blocked_loss.reasons)
