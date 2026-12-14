from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .db import fetch_all, fetch_one, log_event
from .utils import money, qty, to_decimal, utc_now_iso


@dataclass
class PortfolioSnapshot:
    start_cash: Decimal
    cash: Decimal
    realized_pnl: Decimal
    fees_paid: Decimal
    position_qty: Decimal
    avg_cost: Decimal
    last_price: Decimal | None
    position_value: Decimal
    unrealized_pnl: Decimal
    total_value: Decimal
    invested_amount: Decimal


def get_state(conn) -> dict[str, Any]:
    row = fetch_one(conn, "SELECT * FROM portfolio_state WHERE id=1")
    if not row:
        raise RuntimeError("Portfolio-State fehlt. Bitte Datenbank initialisieren.")
    return row


def get_position(conn, symbol: str) -> dict[str, Any] | None:
    return fetch_one(conn, "SELECT * FROM positions WHERE symbol=?", (symbol,))


def get_snapshot(conn, symbol: str, current_price: float | Decimal | None = None) -> PortfolioSnapshot:
    state = get_state(conn)
    pos = get_position(conn, symbol)
    cash = to_decimal(state["cash"])
    start_cash = to_decimal(state["start_cash"])
    realized = to_decimal(state["realized_pnl"])
    fees_paid = to_decimal(state["fees_paid"])
    position_qty = to_decimal(pos["quantity"]) if pos else Decimal("0")
    avg_cost = to_decimal(pos["avg_cost"]) if pos else Decimal("0")

    price = None
    if current_price is not None:
        price = to_decimal(current_price)
    elif state.get("last_price") is not None:
        price = to_decimal(state["last_price"])

    position_value = (position_qty * price) if (price is not None) else Decimal("0")
    invested = position_qty * avg_cost
    unrealized = (position_value - invested) if price is not None else Decimal("0")
    total = cash + position_value
    return PortfolioSnapshot(
        start_cash=start_cash,
        cash=cash,
        realized_pnl=realized,
        fees_paid=fees_paid,
        position_qty=position_qty,
        avg_cost=avg_cost,
        last_price=price,
        position_value=position_value,
        unrealized_pnl=unrealized,
        total_value=total,
        invested_amount=invested,
    )


def set_status(
    conn,
    status: str,
    reason: str,
    paused: bool | None = None,
    stop_requested: bool | None = None,
) -> None:
    row = get_state(conn)
    p = row["paused"] if paused is None else (1 if paused else 0)
    stop = row.get("stop_requested", 0) if stop_requested is None else (1 if stop_requested else 0)
    conn.execute(
        "UPDATE portfolio_state SET bot_status=?, status_reason=?, paused=?, stop_requested=?, last_update_ts=? WHERE id=1",
        (status, reason, p, stop, utc_now_iso()),
    )


def record_deposit(conn, amount: Decimal, kind: str = "deposit", note: str | None = None, ts: str | None = None) -> dict[str, Decimal]:
    if kind not in {"deposit", "withdrawal"}:
        raise ValueError("Unbekannte Kontoaktion.")
    if amount <= 0:
        raise ValueError("Betrag muss groesser als 0 sein.")
    state = get_state(conn)
    cash_before = to_decimal(state["cash"])
    if kind == "withdrawal" and amount > cash_before:
        raise ValueError("Auszahlung nicht moeglich: nicht genuegend virtuelles Bargeld.")
    cash_after = cash_before + amount if kind == "deposit" else cash_before - amount
    conn.execute(
        "INSERT INTO deposits (ts, kind, amount, note) VALUES (?, ?, ?, ?)",
        (ts or utc_now_iso(), kind, str(money(amount)), note),
    )
    conn.execute("UPDATE portfolio_state SET cash=?, last_update_ts=? WHERE id=1", (str(money(cash_after)), utc_now_iso()))
    log_event(
        conn,
        "cash_" + kind,
        f"Virtuelle {'Einzahlung' if kind == 'deposit' else 'Auszahlung'}: {money(amount)} €",
        details=f"cash_before={money(cash_before)}; cash_after={money(cash_after)}",
    )
    return {"cash_before": money(cash_before), "cash_after": money(cash_after)}


def update_last_market(conn, price: float | Decimal | None, price_ts: str | None) -> None:
    conn.execute(
        "UPDATE portfolio_state SET last_price=?, last_price_ts=?, last_update_ts=? WHERE id=1",
        (str(to_decimal(price)) if price is not None else None, price_ts, utc_now_iso()),
    )


def set_target_settings(
    conn,
    *,
    target_mode: str,
    target_value: Decimal | None,
    target_action: str,
    protect_amount: Decimal | None,
) -> None:
    conn.execute(
        """
        UPDATE portfolio_state
        SET target_mode=?, target_value=?, target_action=?, protect_amount=?, last_update_ts=?
        WHERE id=1
        """,
        (
            target_mode,
            str(money(target_value)) if target_value is not None else None,
            target_action,
            str(money(protect_amount)) if protect_amount is not None else None,
            utc_now_iso(),
        ),
    )


def _upsert_position(conn, symbol: str, quantity: Decimal, avg_cost: Decimal) -> None:
    if quantity <= Decimal("0"):
        conn.execute("DELETE FROM positions WHERE symbol=?", (symbol,))
    else:
        conn.execute(
            """
            INSERT INTO positions(symbol, quantity, avg_cost) VALUES(?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET quantity=excluded.quantity, avg_cost=excluded.avg_cost
            """,
            (symbol, str(qty(quantity)), str(money(avg_cost))),
        )


def execute_buy(
    conn,
    *,
    symbol: str,
    ts: str,
    price: Decimal,
    quantity: Decimal,
    fee: Decimal,
    slippage_cost: Decimal,
    strategy: str,
    reason: str,
    signal_time: str | None = None,
) -> dict[str, Any]:
    quantity = qty(quantity)
    if quantity <= 0:
        raise ValueError("Kaufmenge muss groesser als 0 sein.")
    if price <= 0:
        raise ValueError("Preis muss groesser als 0 sein.")
    if fee < 0 or slippage_cost < 0:
        raise ValueError("Gebuehren und Slippage duerfen nicht negativ sein.")
    state = get_state(conn)
    cash = to_decimal(state["cash"])
    gross = quantity * price
    total_cost = gross + fee + slippage_cost
    if total_cost > cash:
        raise ValueError("Unzureichendes virtuelles Bargeld fuer diesen Kauf.")

    pos = get_position(conn, symbol)
    old_qty = to_decimal(pos["quantity"]) if pos else Decimal("0")
    old_avg = to_decimal(pos["avg_cost"]) if pos else Decimal("0")
    new_qty = old_qty + quantity
    # weighted average cost includes fees/slippage for realism in paper trading
    new_avg = ((old_qty * old_avg) + gross + fee + slippage_cost) / new_qty if new_qty > 0 else Decimal("0")

    cash_after = cash - total_cost
    fees_paid = to_decimal(state["fees_paid"]) + fee
    realized = to_decimal(state["realized_pnl"])

    _upsert_position(conn, symbol, new_qty, new_avg)
    conn.execute(
        "UPDATE portfolio_state SET cash=?, fees_paid=?, last_update_ts=? WHERE id=1",
        (str(money(cash_after)), str(money(fees_paid)), utc_now_iso()),
    )
    conn.execute(
        """
        INSERT INTO trades (ts, symbol, side, quantity, price, gross_value, fee, slippage_cost, cash_after,
                            position_qty_after, realized_pnl_after, strategy, reason, signal_time, execution_time)
        VALUES (?, ?, 'BUY', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ts,
            symbol,
            str(qty(quantity)),
            str(money(price)),
            str(money(gross)),
            str(money(fee)),
            str(money(slippage_cost)),
            str(money(cash_after)),
            str(qty(new_qty)),
            str(money(realized)),
            strategy,
            reason,
            signal_time,
            ts,
        ),
    )
    log_event(
        conn,
        "trade_buy",
        f"Simulierter Kauf {symbol}: Menge {qty(quantity)} zu {money(price)} €",
        details=f"fee={money(fee)}; slippage={money(slippage_cost)}; cash_after={money(cash_after)}",
        ts=ts,
    )
    return {"cash_after": money(cash_after), "position_qty_after": qty(new_qty), "realized_pnl_after": money(realized)}


def execute_sell(
    conn,
    *,
    symbol: str,
    ts: str,
    price: Decimal,
    quantity: Decimal,
    fee: Decimal,
    slippage_cost: Decimal,
    strategy: str,
    reason: str,
    signal_time: str | None = None,
) -> dict[str, Any]:
    quantity = qty(quantity)
    if quantity <= 0:
        raise ValueError("Verkaufsmenge muss groesser als 0 sein.")
    if price <= 0:
        raise ValueError("Preis muss groesser als 0 sein.")
    if fee < 0 or slippage_cost < 0:
        raise ValueError("Gebuehren und Slippage duerfen nicht negativ sein.")
    pos = get_position(conn, symbol)
    if not pos:
        raise ValueError("Keine offene Position zum Verkaufen vorhanden.")
    old_qty = to_decimal(pos["quantity"])
    avg_cost = to_decimal(pos["avg_cost"])
    if quantity > old_qty:
        raise ValueError("Verkaufsmenge ueberschreitet offene Positionsmenge.")

    state = get_state(conn)
    cash = to_decimal(state["cash"])
    gross = quantity * price
    net_proceeds = gross - fee - slippage_cost
    if net_proceeds < 0:
        raise ValueError("Gebuehren und Slippage duerfen den Verkaufserloes nicht uebersteigen.")
    cost_basis = quantity * avg_cost
    realized_trade = net_proceeds - cost_basis

    new_qty = old_qty - quantity
    cash_after = cash + net_proceeds
    realized_total = to_decimal(state["realized_pnl"]) + realized_trade
    fees_paid = to_decimal(state["fees_paid"]) + fee

    _upsert_position(conn, symbol, new_qty, avg_cost if new_qty > 0 else Decimal("0"))
    conn.execute(
        "UPDATE portfolio_state SET cash=?, realized_pnl=?, fees_paid=?, last_update_ts=? WHERE id=1",
        (str(money(cash_after)), str(money(realized_total)), str(money(fees_paid)), utc_now_iso()),
    )
    conn.execute(
        """
        INSERT INTO trades (ts, symbol, side, quantity, price, gross_value, fee, slippage_cost, cash_after,
                            position_qty_after, realized_pnl_after, strategy, reason, signal_time, execution_time)
        VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ts,
            symbol,
            str(qty(quantity)),
            str(money(price)),
            str(money(gross)),
            str(money(fee)),
            str(money(slippage_cost)),
            str(money(cash_after)),
            str(qty(new_qty)),
            str(money(realized_total)),
            strategy,
            reason,
            signal_time,
            ts,
        ),
    )
    log_event(
        conn,
        "trade_sell",
        f"Simulierter Verkauf {symbol}: Menge {qty(quantity)} zu {money(price)} €",
        details=f"realized={money(realized_trade)}; fee={money(fee)}; slippage={money(slippage_cost)}; cash_after={money(cash_after)}",
        ts=ts,
    )
    return {
        "cash_after": money(cash_after),
        "position_qty_after": qty(new_qty),
        "realized_pnl_after": money(realized_total),
        "realized_trade": money(realized_trade),
    }


def list_trades(conn, limit: int = 500) -> list[dict[str, Any]]:
    return fetch_all(conn, "SELECT * FROM trades ORDER BY ts DESC, id DESC LIMIT ?", (limit,))


def list_events(conn, limit: int = 300) -> list[dict[str, Any]]:
    return fetch_all(conn, "SELECT * FROM events ORDER BY ts DESC, id DESC LIMIT ?", (limit,))


def list_deposits(conn, limit: int = 200) -> list[dict[str, Any]]:
    return fetch_all(conn, "SELECT * FROM deposits ORDER BY ts DESC, id DESC LIMIT ?", (limit,))


def record_equity_point(conn, *, ts: str, symbol: str, price: Decimal, cash: Decimal, position_value: Decimal, total_value: Decimal, drawdown_pct: float) -> None:
    conn.execute(
        """
        INSERT INTO equity_history (ts, symbol, price, cash, position_value, total_value, drawdown_pct)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (ts, symbol, str(money(price)), str(money(cash)), str(money(position_value)), str(money(total_value)), float(drawdown_pct)),
    )


def list_equity_history(conn, symbol: str | None = None) -> list[dict[str, Any]]:
    if symbol:
        return fetch_all(conn, "SELECT * FROM equity_history WHERE symbol=? ORDER BY ts ASC, id ASC", (symbol,))
    return fetch_all(conn, "SELECT * FROM equity_history ORDER BY ts ASC, id ASC")
