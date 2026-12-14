from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


@dataclass
class MetricsResult:
    end_value: float | None = None
    total_return_pct: float | None = None
    total_pnl: float | None = None
    realized_pnl_from_trades: float | None = None
    unrealized_pnl: float | None = None
    trade_count: int = 0
    win_trades: int = 0
    loss_trades: int = 0
    win_rate: float | None = None
    max_drawdown_pct: float | None = None
    fees_total: float | None = None
    sharpe_ratio: float | None = None
    exposure_pct: float | None = None
    cash_pct: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _to_float(x: Any) -> float | None:
    try:
        if x is None:
            return None
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return None
        return v
    except Exception:
        return None


def _series_from_equity(equity_curve: pd.DataFrame | list[float] | None) -> list[float]:
    if equity_curve is None:
        return []
    if isinstance(equity_curve, list):
        out = []
        for v in equity_curve:
            fv = _to_float(v)
            if fv is not None:
                out.append(fv)
        return out
    if isinstance(equity_curve, pd.DataFrame) and not equity_curve.empty:
        col = "total_value" if "total_value" in equity_curve.columns else equity_curve.columns[-1]
        vals = pd.to_numeric(equity_curve[col], errors="coerce").dropna().tolist()
        return [float(v) for v in vals]
    return []


def _trades_df(trades: pd.DataFrame | list[dict[str, Any]] | None) -> pd.DataFrame:
    if trades is None:
        return pd.DataFrame()
    if isinstance(trades, pd.DataFrame):
        return trades.copy()
    if isinstance(trades, list):
        return pd.DataFrame(trades)
    return pd.DataFrame()


def compute_metrics(*args, **kwargs) -> MetricsResult:
    """Flexible metrics helper.

    Supports both call styles used in the project:
    - compute_metrics(equity_curve=df, trades_df=df, start_cash=1000.0)
    - compute_metrics(trades=..., equity_values=..., start_cash=..., ending_value=..., ending_cash=..., ending_unrealized_pnl=...)
    """
    # Newer/simple style (positional or keyword)
    if args and isinstance(args[0], (pd.DataFrame, list)) and (len(args) >= 1) and ("trades" not in kwargs and "equity_values" not in kwargs):
        equity_curve = args[0] if len(args) > 0 else kwargs.get("equity_curve")
        trades_df = args[1] if len(args) > 1 else kwargs.get("trades_df")
        start_cash = args[2] if len(args) > 2 else kwargs.get("start_cash", 0.0)
    else:
        equity_curve = kwargs.get("equity_curve")
        if equity_curve is None:
            equity_curve = kwargs.get("equity_values")
        trades_df = kwargs.get("trades_df")
        if trades_df is None:
            trades_df = kwargs.get("trades")
        start_cash = kwargs.get("start_cash", 0.0)

    ending_value = _to_float(kwargs.get("ending_value"))
    ending_cash = _to_float(kwargs.get("ending_cash"))
    ending_unrealized = _to_float(kwargs.get("ending_unrealized_pnl"))

    tdf = _trades_df(trades_df)
    eq_vals = _series_from_equity(equity_curve)

    metrics = MetricsResult(trade_count=int(len(tdf)) if not tdf.empty else 0)

    # Fees and realized pnl from trades
    if not tdf.empty:
        fee_col = pd.to_numeric(tdf.get("fee"), errors="coerce").fillna(0.0) if "fee" in tdf.columns else pd.Series([0.0] * len(tdf))
        slip_col = pd.to_numeric(tdf.get("slippage_cost"), errors="coerce").fillna(0.0) if "slippage_cost" in tdf.columns else pd.Series([0.0] * len(tdf))
        metrics.fees_total = float((fee_col + slip_col).sum())

        sells = tdf[tdf["side"] == "SELL"].copy() if "side" in tdf.columns else pd.DataFrame()
        if not sells.empty and "realized_pnl_after" in sells.columns:
            realized_series = pd.to_numeric(sells["realized_pnl_after"], errors="coerce").dropna()
            if not realized_series.empty:
                metrics.realized_pnl_from_trades = float(realized_series.iloc[-1])
                deltas = realized_series.diff()
                deltas.iloc[0] = realized_series.iloc[0]
                metrics.win_trades = int((deltas > 0).sum())
                metrics.loss_trades = int((deltas < 0).sum())
                total = metrics.win_trades + metrics.loss_trades
                metrics.win_rate = (metrics.win_trades / total) if total > 0 else None
        else:
            metrics.realized_pnl_from_trades = 0.0
            metrics.win_trades = 0
            metrics.loss_trades = 0
            metrics.win_rate = None
    else:
        metrics.fees_total = 0.0
        metrics.realized_pnl_from_trades = 0.0
        metrics.win_trades = 0
        metrics.loss_trades = 0
        metrics.win_rate = None

    # Equity-based metrics
    if eq_vals:
        end_value = float(eq_vals[-1]) if ending_value is None else ending_value
        metrics.end_value = end_value
        start_cash_f = _to_float(start_cash) or 0.0
        if start_cash_f > 0:
            metrics.total_return_pct = (end_value / start_cash_f) - 1.0
            metrics.total_pnl = end_value - start_cash_f
        else:
            metrics.total_return_pct = None
            metrics.total_pnl = None

        running_max = None
        peak = -1e18
        dd_min = 0.0
        for v in eq_vals:
            peak = max(peak, v)
            if peak > 0:
                dd_min = min(dd_min, (v / peak) - 1.0)
        metrics.max_drawdown_pct = dd_min if eq_vals else None

        rets = []
        for i in range(1, len(eq_vals)):
            prev = eq_vals[i - 1]
            if prev != 0:
                rets.append((eq_vals[i] / prev) - 1.0)
        if len(rets) >= 10:
            arr = np.array(rets, dtype=float)
            std = float(arr.std(ddof=1))
            mean = float(arr.mean())
            metrics.sharpe_ratio = ((mean / std) * math.sqrt(252)) if std > 0 else None
        else:
            metrics.sharpe_ratio = None
    else:
        metrics.end_value = ending_value
        start_cash_f = _to_float(start_cash) or 0.0
        if ending_value is not None and start_cash_f > 0:
            metrics.total_return_pct = (ending_value / start_cash_f) - 1.0
            metrics.total_pnl = ending_value - start_cash_f

    # Unrealized PnL / exposure/cash from end state
    metrics.unrealized_pnl = ending_unrealized
    if ending_value is not None and ending_value != 0:
        if ending_cash is not None:
            metrics.cash_pct = ending_cash / ending_value
            metrics.exposure_pct = 1.0 - metrics.cash_pct
        elif ending_unrealized is not None and metrics.total_pnl is not None:
            # rough fallback only
            metrics.exposure_pct = None

    # If total pnl not known but we have parts
    if metrics.total_pnl is None and metrics.realized_pnl_from_trades is not None and metrics.unrealized_pnl is not None:
        metrics.total_pnl = metrics.realized_pnl_from_trades + metrics.unrealized_pnl

    return metrics


def format_metric_explanations() -> dict[str, str]:
    return {
        "Portfolio-Endwert": "Gesamtwert aus virtuellem Bargeld + Positionswert am Ende.",
        "Rendite seit Start": "Prozentuale Veraenderung gegenueber Startkapital (virtuell).",
        "Realisierter/Unrealisierter G/V": "Realisiert = abgeschlossen. Unrealisiert = offene Positionen, kann schwanken.",
        "Max. Drawdown": "Groesster prozentualer Rueckgang vom bisherigen Hoechststand des Portfolio-Werts.",
        "Sharpe Ratio": "Rendite pro Risikoeinheit (vereinfacht, annahmebehaftet). Nur sinnvoll bei genuegend Daten.",
        "Gebuehren": "Summe aus simulierten Gebuehren und Slippage; reduziert das Ergebnis.",
    }
