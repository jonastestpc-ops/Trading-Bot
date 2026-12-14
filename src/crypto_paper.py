"""Multi-asset, long-only crypto paper backtest with hard portfolio guardrails.

This module intentionally has no broker, wallet, network, or credential code.
Prices and all simulated accounting are in the market quote currency (USDT).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
import uuid
from typing import Any

import numpy as np
import pandas as pd

from .crypto_indicators import add_crypto_indicators


@dataclass(frozen=True)
class CryptoPaperConfig:
    initial_capital: float = 100.0
    risk_per_trade_pct: float = 0.01
    max_position_pct: float = 0.35
    max_open_positions: int = 3
    daily_loss_limit_pct: float = 0.05
    max_drawdown_pct: float = 0.15
    fee_pct: float = 0.001
    slippage_pct: float = 0.001
    min_order_value: float = 5.0
    min_24h_volume_usd: float = 1_000_000.0
    quote_currency: str = "USDT"

    def validate(self) -> None:
        if not math.isfinite(self.initial_capital) or self.initial_capital <= 0:
            raise ValueError("Startkapital muss größer als 0 sein.")
        if not 0 < self.risk_per_trade_pct <= 0.01:
            raise ValueError("Risiko pro Trade muss zwischen 0 und höchstens 1 % liegen.")
        if not 0 < self.max_position_pct <= 0.35:
            raise ValueError("Positionsanteil muss zwischen 0 und höchstens 35 % liegen.")
        if not 1 <= self.max_open_positions <= 3:
            raise ValueError("Es sind höchstens 3 offene Positionen erlaubt.")
        if not 0 < self.daily_loss_limit_pct <= 0.05:
            raise ValueError("Tagesverlustlimit darf höchstens 5 % betragen.")
        if not 0 < self.max_drawdown_pct <= 0.15:
            raise ValueError("Gesamtverlustlimit darf höchstens 15 % betragen.")
        if not 0 <= self.fee_pct <= 0.02 or not 0 <= self.slippage_pct <= 0.05:
            raise ValueError("Gebühren oder Slippage liegen außerhalb des sicheren Bereichs.")
        if (
            not math.isfinite(self.min_order_value)
            or not math.isfinite(self.min_24h_volume_usd)
            or self.min_order_value <= 0
            or self.min_24h_volume_usd < 0
        ):
            raise ValueError("Mindestorder und Liquiditätsgrenze sind ungültig.")
        if self.quote_currency != "USDT":
            raise ValueError("Diese Datenquelle unterstützt im Paper-Lauf nur USDT-Paare.")


@dataclass
class CryptoPaperResult:
    run_id: str
    config: dict[str, Any]
    trades: pd.DataFrame
    equity: pd.DataFrame
    open_positions: pd.DataFrame
    metrics: dict[str, Any]
    benchmark: dict[str, Any]
    kill_switch_reason: str | None


def _validated_market_frame(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"Marktdaten fehlen Spalten: {', '.join(sorted(missing))}")
    out = frame.copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
    for column in ("open", "high", "low", "close", "volume"):
        out[column] = pd.to_numeric(out[column], errors="coerce")
    out = out.dropna(subset=["timestamp", "open", "high", "low", "close", "volume"])
    out = out[(out[["open", "high", "low", "close"]] > 0).all(axis=1) & (out["volume"] >= 0)]
    out = out.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
    if out.empty:
        raise ValueError("Marktdaten enthalten keine gültigen OHLCV-Kerzen.")
    if (out["high"] < out[["open", "close", "low"]].max(axis=1)).any() or (out["low"] > out[["open", "close", "high"]].min(axis=1)).any():
        raise ValueError("OHLC-Daten sind widersprüchlich (High/Low außerhalb der Kerze).")
    return add_crypto_indicators(out)


def _equity(cash: float, positions: dict[str, dict[str, Any]], marks: dict[str, float]) -> float:
    return cash + sum(p["quantity"] * marks.get(symbol, p["entry_price"]) for symbol, p in positions.items())


def _stop_pct(row: pd.Series, price: float) -> float:
    atr = row.get("atr_14")
    if atr is not None and pd.notna(atr) and np.isfinite(float(atr)) and float(atr) > 0:
        return float(np.clip(2.0 * float(atr) / price, 0.02, 0.08))
    return 0.05


def _entry_signal(row: pd.Series) -> bool:
    values = [row.get(k) for k in ("close", "sma_20", "sma_50", "macd_hist", "rsi_14", "volume_ratio_20d")]
    if any(v is None or pd.isna(v) for v in values):
        return False
    close, sma20, sma50, macd, rsi, volume_ratio = map(float, values)
    # Fixed, backward-looking trend rule. The ML estimate is analysis-only and
    # cannot independently authorize simulated entries.
    return close > sma20 > sma50 and macd > 0 and 50 <= rsi <= 68 and volume_ratio >= 0.5


def _exit_signal(row: pd.Series) -> bool:
    close, sma20 = row.get("close"), row.get("sma_20")
    macd = row.get("macd_hist")
    return bool(pd.notna(close) and pd.notna(sma20) and close < sma20) or bool(pd.notna(macd) and macd < 0)


def _benchmark_value(markets: dict[str, tuple[str, pd.DataFrame]], cfg: CryptoPaperConfig) -> dict[str, Any]:
    returns: list[float] = []
    for _symbol, (_pair, frame) in markets.items():
        clean = frame[["timestamp", "close"]].copy()
        clean["close"] = pd.to_numeric(clean["close"], errors="coerce")
        clean = clean.dropna().sort_values("timestamp")
        if len(clean) >= 2 and float(clean.iloc[0]["close"]) > 0:
            returns.append(float(clean.iloc[-1]["close"]) / float(clean.iloc[0]["close"]) - 1.0)
    if not returns:
        return {"name": "Gleichgewichtetes Buy & Hold", "end_value": cfg.initial_capital, "return_pct": 0.0, "assets": 0}
    gross_return = float(np.mean(returns))
    buy_cost = (1.0 + cfg.slippage_pct) * (1.0 + cfg.fee_pct)
    sell_factor = (1.0 - cfg.slippage_pct) * (1.0 - cfg.fee_pct)
    end_value = cfg.initial_capital * max(0.0, (1.0 / buy_cost) * (1.0 + gross_return) * sell_factor)
    return {
        "name": "Gleichgewichtetes Buy & Hold (gleiche Coins, Kauf/Verkauf mit Kosten)",
        "end_value": end_value,
        "return_pct": end_value / cfg.initial_capital - 1.0,
        "assets": len(returns),
    }


def _chronological_periods(equity: pd.DataFrame, starting_value: float) -> list[dict[str, Any]]:
    """Summarize non-overlapping UTC quarters of the already causal simulation."""
    if equity.empty:
        return []
    work = equity.copy()
    stamps = pd.to_datetime(work["timestamp_utc"], utc=True)
    work["period"] = stamps.dt.strftime("%Y-Q") + stamps.dt.quarter.astype(str)
    periods: list[dict[str, Any]] = []
    prior_end = float(starting_value)
    for label, group in work.groupby("period", sort=True):
        vals = pd.to_numeric(group["total_equity_quote"], errors="coerce").dropna()
        if vals.empty or prior_end <= 0:
            continue
        path = pd.concat([pd.Series([prior_end]), vals.reset_index(drop=True)], ignore_index=True)
        drawdown = path.div(path.cummax().where(path.cummax() != 0, np.nan)).sub(1.0).fillna(0.0)
        end_value = float(vals.iloc[-1])
        periods.append({
            "period_utc": label,
            "start_equity_quote": prior_end,
            "end_equity_quote": end_value,
            "return_pct": end_value / prior_end - 1.0,
            "max_drawdown_pct": float(drawdown.min()),
        })
        prior_end = end_value
    return periods


def run_crypto_paper_backtest(
    markets: dict[str, tuple[str, pd.DataFrame]],
    *,
    liquidity_usd: dict[str, float] | None = None,
    config: CryptoPaperConfig | None = None,
) -> CryptoPaperResult:
    """Run a deterministic, fee-aware, multi-asset long-only paper simulation.

    ``markets`` maps a stable asset key to ``(exchange_pair, OHLCV_frame)``.
    Signals use completed daily candles and are filled at the following open.
    Intraday stop hits use OHLC assumptions and can still slip beyond the stop.
    """
    cfg = config or CryptoPaperConfig()
    cfg.validate()
    if not markets:
        raise ValueError("Keine Märkte für den Paper-Backtest vorhanden.")

    eligible: dict[str, tuple[str, pd.DataFrame]] = {}
    liquidity_usd = liquidity_usd or {}
    for symbol, (pair, raw) in markets.items():
        try:
            market_liquidity = float(liquidity_usd.get(symbol, 0.0))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(market_liquidity) or market_liquidity < cfg.min_24h_volume_usd:
            continue
        if len(raw) < 60:
            continue
        eligible[str(symbol)] = (str(pair), _validated_market_frame(raw))
    if not eligible:
        raise ValueError("Keine Märkte erfüllen Mindestliquidität und Mindesthistorie (60 Tage).")

    by_day: dict[pd.Timestamp, dict[str, pd.Series]] = {}
    previous_by_day: dict[pd.Timestamp, dict[str, pd.Series]] = {}
    for symbol, (_pair, frame) in eligible.items():
        prior_row: pd.Series | None = None
        for _, row in frame.iterrows():
            by_day.setdefault(pd.Timestamp(row["timestamp"]), {})[symbol] = row
            if prior_row is not None:
                previous_by_day.setdefault(pd.Timestamp(row["timestamp"]), {})[symbol] = prior_row
            prior_row = row
    days = sorted(by_day)
    if len(days) < 2:
        raise ValueError("Für eine Simulation werden mindestens zwei gemeinsame Handelstage benötigt.")

    cash = float(cfg.initial_capital)
    run_id = uuid.uuid4().hex
    positions: dict[str, dict[str, Any]] = {}
    marks: dict[str, float] = {}
    trades: list[dict[str, Any]] = []
    equity_rows: list[dict[str, Any]] = []
    high_water = cfg.initial_capital
    day_start_equity = cfg.initial_capital
    active_day = None
    kill_reason: str | None = None

    def execute_sell(
        symbol: str, raw_price: float, ts: pd.Timestamp, signal_ts: pd.Timestamp,
        reason: str, quantity_to_sell: float | None = None,
    ) -> None:
        nonlocal cash
        position = positions[symbol]
        old_quantity = position["quantity"]
        quantity = min(old_quantity, quantity_to_sell) if quantity_to_sell is not None else old_quantity
        if quantity <= 0:
            return
        raw_gross = quantity * raw_price
        slippage = raw_gross * cfg.slippage_pct
        fee = max(0.0, (raw_gross - slippage) * cfg.fee_pct)
        proceeds = raw_gross - slippage - fee
        cash += proceeds
        cost_basis_sold = position["cost_basis"] * quantity / old_quantity
        realized = proceeds - cost_basis_sold
        trades.append({
            "order_id": f"PAPER-{run_id[:8]}-{len(trades) + 1:06d}",
            "execution_timestamp_utc": ts.isoformat(),
            "signal_timestamp_utc": signal_ts.isoformat(),
            "exchange": "Binance Public Market Data (simuliert)",
            "pair": eligible[symbol][0],
            "side": "SELL",
            "quantity": quantity,
            "price_quote": raw_price,
            "gross_value_quote": raw_gross,
            "fee_quote": fee,
            "slippage_cost_quote": slippage,
            "quote_currency": cfg.quote_currency,
            "mode": "paper",
            "strategy": "SMA20/SMA50 + MACD; 2x ATR Stop",
            "note": reason,
            "realized_pnl_quote": realized,
        })
        remaining_quantity = old_quantity - quantity
        if remaining_quantity <= 1e-8:
            del positions[symbol]
        else:
            position["quantity"] = remaining_quantity
            position["cost_basis"] -= cost_basis_sold

    for day_index, day in enumerate(days):
        current = by_day[day]
        day_key = day.date()
        if active_day != day_key:
            day_start_equity = _equity(cash, positions, marks)
            active_day = day_key

        # Price open marks first, then exit any gap/stop and known prior-close exit.
        for symbol, row in current.items():
            marks[symbol] = float(row["open"])
        open_equity = _equity(cash, positions, marks)
        if open_equity <= day_start_equity * (1.0 - cfg.daily_loss_limit_pct):
            kill_reason = kill_reason or f"Tagesverlustlimit {cfg.daily_loss_limit_pct:.0%} am {day.date()} erreicht."
        if open_equity <= high_water * (1.0 - cfg.max_drawdown_pct):
            kill_reason = kill_reason or f"Gesamtverlustlimit {cfg.max_drawdown_pct:.0%} am {day.date()} erreicht."

        for symbol in list(positions):
            row = current.get(symbol)
            if row is None:
                kill_reason = kill_reason or f"Datenlücke bei offener Position {symbol} am {day.date()}; weitere Käufe gesperrt."
                continue
            prior = previous_by_day.get(day, {}).get(symbol)
            stop = positions[symbol]["stop_price"]
            open_price, low = float(row["open"]), float(row["low"])
            if open_price <= stop:
                execute_sell(symbol, open_price, day, day, "Stop-Loss: Kurslücke unter Stop; Ausführung am Open.")
            elif low <= stop:
                execute_sell(symbol, stop, day, day, "Stop-Loss berührt; simulierte Ausführung am Stop vor Slippage.")
            elif prior is not None and _exit_signal(prior):
                execute_sell(symbol, open_price, day, prior["timestamp"], "Ausstiegssignal aus abgeschlossener Vortageskerze.")

        # Rebalance an appreciated coin at the next available open so marked
        # exposure does not remain above the configured 35% cap indefinitely.
        if positions and kill_reason is None:
            cap_equity = _equity(cash, positions, marks)
            per_coin_cap = cap_equity * cfg.max_position_pct
            for symbol in list(positions):
                row = current.get(symbol)
                if row is None:
                    continue
                position_value = positions[symbol]["quantity"] * float(row["open"])
                excess = position_value - per_coin_cap
                if excess > 0:
                    trim_quantity = math.floor((excess / float(row["open"])) * 100_000_000) / 100_000_000
                    execute_sell(
                        symbol, float(row["open"]), day, day,
                        "Positionslimit: über 35 % des Portfolio-Werts, Teilverkauf am Open.",
                        quantity_to_sell=trim_quantity,
                    )

        if day_index > 0 and kill_reason is None:
            candidates: list[tuple[float, str, pd.Series, pd.Series]] = []
            for symbol, row in current.items():
                if symbol in positions:
                    continue
                prior = previous_by_day.get(day, {}).get(symbol)
                if prior is None:
                    continue
                if day - pd.Timestamp(prior["timestamp"]) > pd.Timedelta(days=1):
                    continue
                if _entry_signal(prior):
                    score = float(prior.get("sma_gap_20", 0) or 0) + float(prior.get("macd_hist_pct", 0) or 0)
                    candidates.append((score, symbol, row, prior))
            candidates.sort(reverse=True, key=lambda x: x[0])

            for _score, symbol, row, prior in candidates:
                if len(positions) >= cfg.max_open_positions or symbol in positions:
                    continue
                equity = _equity(cash, positions, marks)
                if equity <= 0:
                    kill_reason = "Virtueller Portfolio-Wert ist auf 0 gefallen."
                    break
                open_price = float(row["open"])
                stop_fraction = _stop_pct(prior, open_price)
                stop_price = open_price * (1.0 - stop_fraction)
                # Risk budget is an estimated loss at the stop including round-trip costs.
                expected_exit = stop_price * (1.0 - cfg.slippage_pct) * (1.0 - cfg.fee_pct)
                expected_entry_cost = open_price * (1.0 + cfg.slippage_pct) * (1.0 + cfg.fee_pct)
                risk_per_unit = expected_entry_cost - expected_exit
                if risk_per_unit <= 0:
                    continue
                risk_budget = equity * cfg.risk_per_trade_pct
                entry_cost_factor = (1.0 + cfg.slippage_pct) * (1.0 + cfg.fee_pct)
                portfolio_cap_value = equity * cfg.max_position_pct / (
                    1.0 + cfg.max_position_pct * (entry_cost_factor - 1.0)
                )
                max_value = min(portfolio_cap_value, cash / entry_cost_factor)
                quantity = min(risk_budget / risk_per_unit, max_value / open_price)
                quantity = math.floor(quantity * 100_000_000) / 100_000_000
                raw_gross = quantity * open_price
                slippage = raw_gross * cfg.slippage_pct
                fee = (raw_gross + slippage) * cfg.fee_pct
                total_cost = raw_gross + slippage + fee
                if quantity <= 0 or raw_gross < cfg.min_order_value or total_cost > cash:
                    continue
                cash -= total_cost
                marks[symbol] = open_price
                positions[symbol] = {
                    "quantity": quantity,
                    "entry_price": open_price,
                    "stop_price": stop_price,
                    "entry_timestamp": day,
                    "signal_timestamp": prior["timestamp"],
                    "cost_basis": total_cost,
                }
                trades.append({
                    "order_id": f"PAPER-{run_id[:8]}-{len(trades) + 1:06d}",
                    "execution_timestamp_utc": day.isoformat(),
                    "signal_timestamp_utc": pd.Timestamp(prior["timestamp"]).isoformat(),
                    "exchange": "Binance Public Market Data (simuliert)",
                    "pair": eligible[symbol][0],
                    "side": "BUY",
                    "quantity": quantity,
                    "price_quote": open_price,
                    "gross_value_quote": raw_gross,
                    "fee_quote": fee,
                    "slippage_cost_quote": slippage,
                    "quote_currency": cfg.quote_currency,
                    "mode": "paper",
                    "strategy": "SMA20>SMA50, MACD+, RSI 50–68; 2x ATR Stop",
                    "note": f"Eintritt; Stop-Loss {stop_price:.8g}; Risiko-Budget ca. {risk_budget:.2f} {cfg.quote_currency}.",
                    "realized_pnl_quote": None,
                })
                # A stop can be crossed later on the entry day. OHLC cannot reveal
                # intrabar order sequencing; the conservative stop fill is assumed.
                if float(row["low"]) <= stop_price:
                    stop_fill = min(float(row["open"]), stop_price)
                    execute_sell(symbol, stop_fill, day, day, "Stop-Loss am Einstiegstag ausgelöst (OHLC-Annahme).")

        # Mark end-of-day equity and apply permanent entry lockout for this run.
        for symbol, row in current.items():
            marks[symbol] = float(row["close"])
        close_equity = _equity(cash, positions, marks)
        high_water = max(high_water, close_equity)
        if close_equity <= day_start_equity * (1.0 - cfg.daily_loss_limit_pct):
            kill_reason = kill_reason or f"Tagesverlustlimit {cfg.daily_loss_limit_pct:.0%} am {day.date()} erreicht."
        if close_equity <= high_water * (1.0 - cfg.max_drawdown_pct):
            kill_reason = kill_reason or f"Gesamtverlustlimit {cfg.max_drawdown_pct:.0%} am {day.date()} erreicht."
        exposure = sum(p["quantity"] * marks.get(symbol, p["entry_price"]) for symbol, p in positions.items())
        equity_rows.append({
            "timestamp_utc": day.isoformat(),
            "cash_quote": cash,
            "exposure_quote": exposure,
            "total_equity_quote": close_equity,
            "drawdown_pct": (close_equity / high_water - 1.0) if high_water else 0.0,
            "open_positions": len(positions),
        })

    trades_df = pd.DataFrame(trades)
    equity_df = pd.DataFrame(equity_rows)
    final_equity = float(equity_df.iloc[-1]["total_equity_quote"])
    values = equity_df["total_equity_quote"].astype(float)
    peaks = values.cummax()
    drawdown = values.div(peaks.where(peaks != 0, np.nan)).sub(1.0).fillna(0.0)
    completed = trades_df[trades_df.get("side", pd.Series(dtype=str)) == "SELL"] if not trades_df.empty else pd.DataFrame()
    realized_values = pd.to_numeric(completed.get("realized_pnl_quote", pd.Series(dtype=float)), errors="coerce").dropna()
    fees = float(pd.to_numeric(trades_df.get("fee_quote", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if not trades_df.empty else 0.0
    slippage_paid = float(pd.to_numeric(trades_df.get("slippage_cost_quote", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if not trades_df.empty else 0.0
    wins = int((realized_values > 0).sum())
    losses = int((realized_values < 0).sum())
    metrics = {
        "initial_capital": cfg.initial_capital,
        "final_equity": final_equity,
        "total_return_pct": final_equity / cfg.initial_capital - 1.0,
        "max_drawdown_pct": float(drawdown.min()) if not drawdown.empty else 0.0,
        "trades_count": int(len(trades_df)),
        "completed_trades": int(len(completed)),
        "win_rate": wins / (wins + losses) if wins + losses else None,
        "fees_paid": fees,
        "slippage_paid": slippage_paid,
        "estimated_trading_costs": fees + slippage_paid,
        "final_cash": cash,
        "open_positions": len(positions),
        "assets_traded": int(trades_df[trades_df["side"] == "BUY"]["pair"].nunique()) if not trades_df.empty else 0,
        "quote_currency": cfg.quote_currency,
        "history_start_utc": equity_df.iloc[0]["timestamp_utc"],
        "history_end_utc": equity_df.iloc[-1]["timestamp_utc"],
        "kill_switch_triggered": kill_reason is not None,
        "chronological_periods": _chronological_periods(equity_df, cfg.initial_capital),
    }
    open_rows = [
        {"symbol": symbol, "pair": eligible[symbol][0], "quantity": p["quantity"],
         "entry_price_quote": p["entry_price"], "stop_price_quote": p["stop_price"],
         "mark_price_quote": marks.get(symbol, p["entry_price"]),
         "unrealized_pnl_quote": p["quantity"] * marks.get(symbol, p["entry_price"]) - p["cost_basis"]}
        for symbol, p in positions.items()
    ]
    return CryptoPaperResult(
        run_id=run_id,
        config=asdict(cfg),
        trades=trades_df,
        equity=equity_df,
        open_positions=pd.DataFrame(open_rows),
        metrics=metrics,
        benchmark=_benchmark_value({k: (v[0], v[1]) for k, v in eligible.items()}, cfg),
        kill_switch_reason=kill_reason,
    )


def save_crypto_paper_result(conn, result: CryptoPaperResult) -> None:
    """Persist simulation-only audit records to dedicated local SQLite tables."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS crypto_paper_runs (
            run_id TEXT PRIMARY KEY, created_at_utc TEXT NOT NULL, quote_currency TEXT NOT NULL,
            initial_capital REAL NOT NULL, final_equity REAL NOT NULL, return_pct REAL NOT NULL,
            max_drawdown_pct REAL NOT NULL, trade_count INTEGER NOT NULL,
            kill_switch_reason TEXT, config_json TEXT NOT NULL, benchmark_json TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS crypto_paper_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, order_id TEXT NOT NULL,
            execution_timestamp_utc TEXT NOT NULL,
            signal_timestamp_utc TEXT NOT NULL, exchange TEXT NOT NULL, pair TEXT NOT NULL, side TEXT NOT NULL,
            quantity REAL NOT NULL, price_quote REAL NOT NULL, gross_value_quote REAL NOT NULL,
            fee_quote REAL NOT NULL, slippage_cost_quote REAL NOT NULL, quote_currency TEXT NOT NULL,
            mode TEXT NOT NULL CHECK(mode='paper'), strategy TEXT NOT NULL, note TEXT NOT NULL,
            realized_pnl_quote REAL, FOREIGN KEY(run_id) REFERENCES crypto_paper_runs(run_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS crypto_paper_equity (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, timestamp_utc TEXT NOT NULL,
            cash_quote REAL NOT NULL, exposure_quote REAL NOT NULL, total_equity_quote REAL NOT NULL,
            drawdown_pct REAL NOT NULL, open_positions INTEGER NOT NULL,
            FOREIGN KEY(run_id) REFERENCES crypto_paper_runs(run_id)
        )
    """)
    metrics = result.metrics
    conn.execute(
        """INSERT INTO crypto_paper_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (result.run_id, datetime.now(timezone.utc).isoformat(), metrics["quote_currency"], metrics["initial_capital"],
         metrics["final_equity"], metrics["total_return_pct"], metrics["max_drawdown_pct"], metrics["trades_count"],
         result.kill_switch_reason, json.dumps(result.config, ensure_ascii=False), json.dumps(result.benchmark, ensure_ascii=False)),
    )
    for row in result.trades.to_dict(orient="records"):
        conn.execute(
            """INSERT INTO crypto_paper_trades
            (run_id, order_id, execution_timestamp_utc, signal_timestamp_utc, exchange, pair, side, quantity, price_quote,
             gross_value_quote, fee_quote, slippage_cost_quote, quote_currency, mode, strategy, note, realized_pnl_quote)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (result.run_id, row["order_id"], row["execution_timestamp_utc"], row["signal_timestamp_utc"], row["exchange"], row["pair"],
             row["side"], row["quantity"], row["price_quote"], row["gross_value_quote"], row["fee_quote"],
             row["slippage_cost_quote"], row["quote_currency"], row["mode"], row["strategy"], row["note"],
             row.get("realized_pnl_quote")),
        )
    for row in result.equity.to_dict(orient="records"):
        conn.execute(
            """INSERT INTO crypto_paper_equity
            (run_id, timestamp_utc, cash_quote, exposure_quote, total_equity_quote, drawdown_pct, open_positions)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (result.run_id, row["timestamp_utc"], row["cash_quote"], row["exposure_quote"],
             row["total_equity_quote"], row["drawdown_pct"], row["open_positions"]),
        )
