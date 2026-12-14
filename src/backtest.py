from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from threading import Event
from typing import Any

import pandas as pd

from .db import log_event
from .ml_model import ml_signal, train_ml_model
from .execution import ExecutionOrder, create_execution_adapter
from .features import add_basic_features
from .portfolio import get_snapshot, get_state, record_equity_point
from .risk_rules import RiskConfig, can_open_new_buy, can_sell, target_reached
from .strategies import buy_and_hold_signal, sma_crossover_signal
from .utils import money, to_decimal, utc_now_iso


@dataclass
class BacktestConfig:
    symbol: str = "SAMPLE"
    strategy: str = "sma_crossover"  # buy_and_hold | sma_crossover | ml
    start_index: int = 0
    short_window: int = 10
    long_window: int = 30
    ml_buy_threshold: float = 0.55
    ml_sell_threshold: float = 0.45
    max_position_pct: float = 0.5
    max_order_value: Decimal = Decimal("500.00")
    daily_loss_limit: Decimal = Decimal("100.00")
    total_loss_limit: Decimal = Decimal("300.00")
    max_trades_per_day: int = 10
    min_minutes_between_trades: int = 0
    fee_pct: float = 0.001
    slippage_pct: float = 0.0005
    max_data_age_minutes: int = 60 * 24 * 3
    target_mode: str = "portfolio_value"  # portfolio_value | cash_value
    target_value: Decimal | None = None
    target_action: str = "pause_new_buys"  # pause_new_buys | manage_positions_only | simulate_sell_all
    protect_amount: Decimal | None = None
    execution_price: str = "next_open"  # next_open | next_close
    allow_sell_all_on_target: bool = False
    execution_mode: str = "paper"


@dataclass
class BacktestResult:
    equity_curve: pd.DataFrame
    trades_count: int
    signals: list[dict[str, Any]] = field(default_factory=list)
    stopped_reason: str | None = None
    ml_info: dict[str, Any] = field(default_factory=dict)
    final_status: str = "pausiert"


def _risk_cfg(cfg: BacktestConfig) -> RiskConfig:
    return RiskConfig(
        max_position_pct=cfg.max_position_pct,
        max_order_value=cfg.max_order_value,
        daily_loss_limit=cfg.daily_loss_limit,
        total_loss_limit=cfg.total_loss_limit,
        max_trades_per_day=cfg.max_trades_per_day,
        min_minutes_between_trades=cfg.min_minutes_between_trades,
        fee_pct=cfg.fee_pct,
        slippage_pct=cfg.slippage_pct,
        max_data_age_minutes=cfg.max_data_age_minutes,
        cash_reserve=to_decimal(cfg.protect_amount or Decimal("0")),
    )


def _calc_order_qty(*, cash: Decimal, price: Decimal, total_value: Decimal, cfg: BacktestConfig) -> Decimal:
    cash_available = max(Decimal("0"), cash - to_decimal(cfg.protect_amount or Decimal("0")))
    budget = min(cash_available, to_decimal(cfg.max_order_value), (Decimal(str(cfg.max_position_pct)) * total_value))
    if budget <= 0 or price <= 0:
        return Decimal("0")
    factor = Decimal("1") + Decimal(str(cfg.fee_pct)) + Decimal(str(cfg.slippage_pct))
    if factor <= 0:
        factor = Decimal("1")
    affordable = budget / factor
    qty = affordable / price
    # round down to 6 decimals to avoid overspending due to rounding
    return (qty * Decimal("1000000")).to_integral_value(rounding="ROUND_FLOOR") / Decimal("1000000")


def _strategy_signal(df: pd.DataFrame, i: int, has_position: bool, cfg: BacktestConfig, model, features=None):
    if cfg.strategy == "buy_and_hold":
        return buy_and_hold_signal(df, i, has_position)
    if cfg.strategy == "sma_crossover":
        return sma_crossover_signal(df, i, has_position, short_window=cfg.short_window, long_window=cfg.long_window, features=features)
    if cfg.strategy == "ml":
        return ml_signal(
            df,
            i,
            has_position,
            model,
            short_window=cfg.short_window,
            long_window=cfg.long_window,
            buy_threshold=cfg.ml_buy_threshold,
            sell_threshold=cfg.ml_sell_threshold,
            features=features,
        )
    sig = buy_and_hold_signal(df, i, has_position)
    sig.reason = f"Unbekannte Strategie '{cfg.strategy}', Fallback auf Buy-and-Hold. " + sig.reason
    return sig


def run_backtest(conn, df: pd.DataFrame, cfg: BacktestConfig, *, data_is_fresh: bool = True) -> BacktestResult:
    """Run a deterministic historical simulation (paper trading) over df.
    No look-ahead: signals are generated on bar i and executed on bar i+1.
    """
    if df is None or df.empty:
        raise ValueError("Keine Kursdaten fuer Simulation vorhanden.")
    if cfg.start_index < 0 or cfg.start_index >= len(df):
        raise ValueError("Startindex liegt ausserhalb der Daten.")
    if cfg.short_window <= 0 or cfg.long_window <= 0:
        raise ValueError("SMA-Fenster muessen > 0 sein.")
    if cfg.short_window >= cfg.long_window and cfg.strategy == "sma_crossover":
        raise ValueError("Fuer SMA-Crossover muss short_window < long_window gelten.")
    if not (0 < cfg.ml_buy_threshold <= 1) or not (0 <= cfg.ml_sell_threshold < 1):
        raise ValueError("ML-Schwellen muessen zwischen 0 und 1 liegen.")
    if cfg.ml_sell_threshold >= cfg.ml_buy_threshold:
        raise ValueError("ML-Verkaufsschwelle muss kleiner als Kaufschwelle sein.")
    if not (0 < cfg.max_position_pct <= 1):
        raise ValueError("Maximaler Portfolioanteil muss groesser als 0 und hoechstens 100 Prozent sein.")
    if cfg.max_order_value <= 0 or cfg.max_trades_per_day < 1 or cfg.min_minutes_between_trades < 0:
        raise ValueError("Orderwert, Trade-Limit oder Mindestabstand ist ungueltig.")
    if cfg.daily_loss_limit < 0 or cfg.total_loss_limit < 0 or cfg.max_data_age_minutes < 1:
        raise ValueError("Verlustlimits und maximales Datenalter muessen gueltige, nicht-negative Werte sein.")
    if cfg.fee_pct < 0 or cfg.slippage_pct < 0 or cfg.fee_pct + cfg.slippage_pct >= 1:
        raise ValueError("Gebuehren und Slippage muessen nicht-negativ sein und zusammen unter 100 Prozent liegen.")
    if cfg.protect_amount is not None and cfg.protect_amount < 0:
        raise ValueError("Der Mindest-Bargeldbestand darf nicht negativ sein.")
    if cfg.target_action == "simulate_sell_all" and not cfg.allow_sell_all_on_target:
        raise ValueError("Der simulierte Verkauf bei Zielerreichung benoetigt eine ausdrueckliche Bestaetigung.")
    if cfg.execution_price not in {"next_open", "next_close"}:
        raise ValueError("Unbekannte Ausführungspreis-Regel.")

    adapter = create_execution_adapter(cfg.execution_mode, conn)

    risk = _risk_cfg(cfg)
    symbol = cfg.symbol
    # Rolling features only use current and earlier rows; compute them once to
    # keep the run linear-time while preserving the no-look-ahead rule.
    signal_features = (
        add_basic_features(df, short_window=cfg.short_window, long_window=cfg.long_window)
        if cfg.strategy in {"sma_crossover", "ml"}
        else None
    )
    model = None
    ml_info: dict[str, Any] = {"trained": False, "reason": "ML nicht ausgewaehlt."}

    if cfg.strategy == "ml":
        # Strict: train only on data before start_index to avoid leakage into simulated decisions.
        train_df = df.iloc[: cfg.start_index].copy()
        if len(train_df) < 60:
            ml_info = {
                "trained": False,
                "reason": (
                    "ML nicht trainiert: Fuer einen leckagearmen chronologischen Split werden mindestens 60 historische "
                    "Zeilen VOR dem Simulationsstart benoetigt. Bitte Startindex spaeter setzen oder mehr Daten laden."
                ),
            }
            log_event(conn, "ml_train", ml_info["reason"], level="WARN")
        else:
            train_res = train_ml_model(train_df, short_window=cfg.short_window, long_window=cfg.long_window)
            model = train_res.model
            ml_info = {
                "trained": train_res.trained,
                "reason": train_res.reason,
                "train_rows": train_res.train_rows,
                "test_rows": train_res.test_rows,
                "test_accuracy": train_res.test_accuracy,
            }
            level = "INFO" if train_res.trained else "WARN"
            detail = f"accuracy={train_res.test_accuracy}" if train_res.test_accuracy is not None else "accuracy=n/a"
            log_event(conn, "ml_train", train_res.reason, level=level, details=detail)

    equity_rows: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    peak_value: Decimal | None = None
    trades_count = 0
    target_reached_flag = False
    status = "Simulation aktiv"
    reason = "Backtest/Simulation gestartet (Paper-Trading)."
    last_trade_ts: str | None = None
    daily_trade_count: dict[str, int] = {}
    daily_realized: dict[str, Decimal] = {}

    conn.execute(
        """
        UPDATE portfolio_state SET target_mode=?, target_value=?, target_action=?, protect_amount=?, paused=0,
               stop_requested=0, progress_current=0, progress_total=?,
               bot_status='Simulation aktiv', status_reason=?, last_update_ts=? WHERE id=1
        """,
        (
            cfg.target_mode,
            str(money(cfg.target_value)) if cfg.target_value is not None else None,
            cfg.target_action,
            str(money(cfg.protect_amount)) if cfg.protect_amount is not None else None,
            max(0, len(df) - cfg.start_index - 1),
            reason,
            utc_now_iso(),
        ),
    )
    log_event(
        conn,
        "sim_start",
        "Simulation gestartet (Paper-Trading, keine echten Orders).",
        details=f"strategy={cfg.strategy}; symbol={symbol}; start_index={cfg.start_index}",
    )

    # initial equity point at start bar
    start_row = df.iloc[cfg.start_index]
    start_ts = pd.Timestamp(start_row["timestamp"]).isoformat()
    start_price = to_decimal(start_row["close"])
    start_snap = get_snapshot(conn, symbol, current_price=start_price)
    peak_value = start_snap.total_value
    record_equity_point(conn, ts=start_ts, symbol=symbol, price=start_price, cash=start_snap.cash,
                        position_value=start_snap.position_value, total_value=start_snap.total_value, drawdown_pct=0.0)
    conn.execute("UPDATE portfolio_state SET last_price=?, last_price_ts=?, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1",
                 (str(money(start_price)), start_ts, status, reason, utc_now_iso()))
    conn.commit()

    def maybe_mark_target(snap, ts):
        nonlocal target_reached_flag, status, reason
        is_reached = target_reached(cfg.target_mode, cfg.target_value, total_value=snap.total_value, cash=snap.cash)
        if is_reached and not target_reached_flag:
            target_reached_flag = True
            status = "Ziel erreicht"
            if cfg.target_action == "pause_new_buys":
                reason = "Ziel erreicht: neue Kaeufe gestoppt. Bestehende Position bleibt bis zu einem Verkaufssignal/Regel."
            elif cfg.target_action == "manage_positions_only":
                reason = "Ziel erreicht: nur Positionsverwaltung erlaubt, keine neuen Kaeufe."
            else:
                reason = "Ziel erreicht: offene Position wird gemaess Regel simuliert verkauft (keine echte Order)."
            conn.execute("UPDATE portfolio_state SET bot_status=?, status_reason=?, last_update_ts=? WHERE id=1", (status, reason, utc_now_iso()))
            log_event(conn, "target_reached", "Ziel erreicht (Simulation).", level="WARN",
                      details=f"mode={cfg.target_mode}; target={cfg.target_value}; action={cfg.target_action}; total={money(snap.total_value)}; cash={money(snap.cash)}", ts=ts)
        return is_reached

    total_steps = max(0, len(df) - cfg.start_index - 1)
    for step, i in enumerate(range(cfg.start_index, len(df) - 1), start=1):
        # A separate UI connection can pause/resume/stop between bars. The
        # worker commits after each bar so those controls never wait on a long
        # held SQLite write lock.
        while True:
            control_state = get_state(conn)
            if control_state.get("stop_requested"):
                status = "gestoppt"
                reason = "Simulation auf Benutzerwunsch gestoppt."
                break
            if not control_state.get("paused"):
                break
            conn.commit()
            Event().wait(0.2)
        if status == "gestoppt":
            break

        # Trading decision is based on data up to and including i; execution happens on i+1.
        signal_row = df.iloc[i]
        signal_ts = pd.Timestamp(signal_row["timestamp"]).isoformat()
        exec_row = df.iloc[i + 1]
        exec_ts = pd.Timestamp(exec_row["timestamp"]).isoformat()
        exec_price = to_decimal(exec_row["open"] if cfg.execution_price == "next_open" else exec_row["close"])
        mark_price = to_decimal(exec_row["close"])

        snap_before = get_snapshot(conn, symbol, current_price=exec_price)
        day = exec_ts[:10]
        daily_trade_count.setdefault(day, 0)
        daily_realized.setdefault(day, Decimal("0"))

        has_position = snap_before.position_qty > 0
        sig = _strategy_signal(df, i, has_position, cfg, model, features=signal_features)
        signals.append({
            "signal_time": signal_ts,
            "execution_time": exec_ts,
            "signal": sig.signal,
            "reason": sig.reason,
            "details": sig.details,
            "execution_price": float(exec_price),
        })

        maybe_mark_target(get_snapshot(conn, symbol, current_price=mark_price), exec_ts)
        snap = get_snapshot(conn, symbol, current_price=exec_price)
        has_position = snap.position_qty > 0
        did_trade = False

        # Auto sell-all on target if selected
        if target_reached_flag and cfg.target_action == "simulate_sell_all" and has_position:
            fee = money(snap.position_qty * exec_price * Decimal(str(cfg.fee_pct)))
            slip = money(snap.position_qty * exec_price * Decimal(str(cfg.slippage_pct)))
            res = adapter.submit(ExecutionOrder(
                symbol=symbol, side="SELL", ts=exec_ts, price=exec_price, quantity=snap.position_qty,
                fee=to_decimal(fee), slippage_cost=to_decimal(slip), strategy=cfg.strategy,
                reason="Zielregel: simuliert Verkauf aller Positionen nach Zielerreichung.", signal_time=signal_ts,
            ))
            trades_count += 1
            daily_trade_count[day] += 1
            # update realized delta tracking
            realized_after = to_decimal(res["realized_pnl_after"])
            # compute delta based on previous snapshot realized
            realized_delta = realized_after - snap.realized_pnl
            daily_realized[day] += realized_delta
            last_trade_ts = exec_ts
            did_trade = True
            snap = get_snapshot(conn, symbol, current_price=exec_price)
            has_position = snap.position_qty > 0

        if not did_trade and sig.signal == "BUY":
            target_blocks = target_reached_flag and cfg.target_action in {"pause_new_buys", "manage_positions_only", "simulate_sell_all"}
            if not has_position:
                qty_to_buy = _calc_order_qty(cash=snap.cash, price=exec_price, total_value=snap.total_value, cfg=cfg)
                order_value = qty_to_buy * exec_price
                chk = can_open_new_buy(
                    cash=snap.cash,
                    order_value=order_value,
                    total_value=snap.total_value,
                    today_trade_count=daily_trade_count[day],
                    realized_pnl_today=daily_realized[day],
                    realized_pnl_total=snap.realized_pnl,
                    last_trade_ts=last_trade_ts,
                    now_ts=exec_ts,
                    cfg=risk,
                    data_is_fresh=data_is_fresh,
                    target_reached_blocks_buys=target_blocks,
                    bot_paused=False,
                )
                if chk.allowed and qty_to_buy > 0:
                    fee = money(order_value * Decimal(str(cfg.fee_pct)))
                    slip = money(order_value * Decimal(str(cfg.slippage_pct)))
                    total_cost = order_value + to_decimal(fee) + to_decimal(slip)
                    if total_cost <= snap.cash:
                        adapter.submit(ExecutionOrder(
                            symbol=symbol, side="BUY", ts=exec_ts, price=exec_price, quantity=qty_to_buy,
                            fee=to_decimal(fee), slippage_cost=to_decimal(slip), strategy=cfg.strategy,
                            reason=sig.reason, signal_time=signal_ts,
                        ))
                        trades_count += 1
                        daily_trade_count[day] += 1
                        last_trade_ts = exec_ts
                        did_trade = True
                        snap = get_snapshot(conn, symbol, current_price=exec_price)
                elif not chk.allowed:
                    # Log meaningful blocks (not every HOLD-like case)
                    if target_blocks and "Zielregel" in ";".join(chk.reasons):
                        pass
                    elif "Daten sind veraltet" in ";".join(chk.reasons):
                        log_event(conn, "trade_blocked", "Kauf blockiert (Datenproblem).", level="WARN", details="; ".join(chk.reasons), ts=exec_ts)
                    elif "Verlustlimit" in ";".join(chk.reasons) or "Trades pro Tag" in ";".join(chk.reasons):
                        log_event(conn, "trade_blocked", "Kauf blockiert (Risikoregel).", level="WARN", details="; ".join(chk.reasons), ts=exec_ts)

        elif not did_trade and sig.signal == "SELL":
            allow_sell_when_paused = target_reached_flag and cfg.target_action == "manage_positions_only"
            sell_chk = can_sell(has_position=has_position, quantity=snap.position_qty, bot_paused=False,
                                data_is_fresh=data_is_fresh, allow_sell_when_paused=allow_sell_when_paused)
            if sell_chk.allowed:
                fee = money(snap.position_qty * exec_price * Decimal(str(cfg.fee_pct)))
                slip = money(snap.position_qty * exec_price * Decimal(str(cfg.slippage_pct)))
                res = adapter.submit(ExecutionOrder(
                    symbol=symbol, side="SELL", ts=exec_ts, price=exec_price, quantity=snap.position_qty,
                    fee=to_decimal(fee), slippage_cost=to_decimal(slip), strategy=cfg.strategy,
                    reason=sig.reason, signal_time=signal_ts,
                ))
                trades_count += 1
                daily_trade_count[day] += 1
                realized_after = to_decimal(res["realized_pnl_after"])
                realized_delta = realized_after - snap.realized_pnl
                daily_realized[day] += realized_delta
                last_trade_ts = exec_ts
                did_trade = True
                snap = get_snapshot(conn, symbol, current_price=exec_price)

        # Mark-to-market on close of execution bar
        snap_close = get_snapshot(conn, symbol, current_price=mark_price)
        total_value = snap_close.total_value
        if peak_value is None or total_value > peak_value:
            peak_value = total_value
        drawdown_pct = float((total_value / peak_value) - Decimal("1")) if peak_value and peak_value > 0 else 0.0
        record_equity_point(conn, ts=exec_ts, symbol=symbol, price=mark_price, cash=snap_close.cash,
                            position_value=snap_close.position_value, total_value=total_value, drawdown_pct=drawdown_pct)
        conn.execute("UPDATE portfolio_state SET last_price=?, last_price_ts=?, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1",
                     (str(money(mark_price)), exec_ts, status, reason, utc_now_iso()))
        conn.execute("UPDATE portfolio_state SET progress_current=? WHERE id=1", (step,))

        equity_rows.append({
            "timestamp": exec_ts,
            "price": float(mark_price),
            "cash": float(snap_close.cash),
            "position_value": float(snap_close.position_value),
            "total_value": float(total_value),
            "drawdown_pct": drawdown_pct,
            "signal": sig.signal,
        })

        # Loss limit status check (realized pnl based, conservative/simple)
        state = get_state(conn)
        realized_total_now = to_decimal(state["realized_pnl"])
        if daily_realized.get(day, Decimal("0")) <= -abs(to_decimal(cfg.daily_loss_limit)):
            status = "pausiert"
            reason = "Tagesverlustlimit erreicht (realisiert). Keine neuen Kaeufe."
            conn.execute("UPDATE portfolio_state SET paused=1, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1", (status, reason, utc_now_iso()))
            log_event(conn, "risk_limit", reason, level="WARN", ts=exec_ts)
            conn.commit()
            break
        if realized_total_now <= -abs(to_decimal(cfg.total_loss_limit)):
            status = "pausiert"
            reason = "Gesamtverlustlimit erreicht (realisiert). Keine neuen Kaeufe."
            conn.execute("UPDATE portfolio_state SET paused=1, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1", (status, reason, utc_now_iso()))
            log_event(conn, "risk_limit", reason, level="WARN", ts=exec_ts)
            conn.commit()
            break

        if target_reached_flag and cfg.target_action == "simulate_sell_all" and snap_close.position_qty <= 0:
            status = "Ziel erreicht"
            reason = "Ziel erreicht: Position simuliert verkauft. Bot pausiert (keine neuen Kaeufe)."
            conn.execute("UPDATE portfolio_state SET paused=1, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1", (status, reason, utc_now_iso()))
            log_event(conn, "sim_pause", reason, ts=exec_ts)
            conn.commit()
            break

        if not data_is_fresh:
            status = "Daten fehlen"
            reason = "Daten veraltet/fehlend: Simulation gestoppt, keine neuen Trades."
            conn.execute("UPDATE portfolio_state SET paused=1, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1", (status, reason, utc_now_iso()))
            log_event(conn, "data_stale", reason, level="WARN", ts=exec_ts)
            conn.commit()
            break

        conn.commit()

    if status == "Simulation aktiv":
        # finished loop without explicit stop
        status = "Ziel erreicht" if target_reached_flag else "pausiert"
        if not reason or reason == "Backtest/Simulation gestartet (Paper-Trading).":
            reason = "Simulation bis zum Datenende abgeschlossen (Paper-Trading)." if not target_reached_flag else "Simulation beendet: Ziel war erreicht."

    conn.execute(
        "UPDATE portfolio_state SET paused=1, stop_requested=0, bot_status=?, status_reason=?, last_update_ts=? WHERE id=1",
        (status, reason, utc_now_iso()),
    )
    log_event(conn, "sim_end", f"Simulation beendet. Status: {status}", details=reason)
    conn.commit()

    return BacktestResult(
        equity_curve=pd.DataFrame(equity_rows),
        trades_count=trades_count,
        signals=signals,
        stopped_reason=reason,
        ml_info=ml_info,
        final_status=status,
    )
