"""Strict, deterministic phase-5 release gate.

The gate evaluates only a chronological out-of-sample (OOS) run. It never
places an order and never changes the paper portfolio: the evaluation uses a
temporary database and stores only the resulting report in the main SQLite DB.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd

from ..metrics import compute_metrics


@dataclass(frozen=True)
class ReleaseGateCriteria:
    """Very strict criteria chosen for phase 5."""

    min_completed_sells: int = 100
    min_train_rows: int = 60
    min_test_rows: int = 100
    max_drawdown_pct: Decimal = Decimal("0.10")
    min_profit_factor: Decimal = Decimal("1.3")
    min_sharpe: Decimal = Decimal("0.5")
    require_positive_net_pnl: bool = True
    require_locked_parameters: bool = True
    require_full_costs: bool = True
    min_execution_lag_bars: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {key: str(value) if isinstance(value, Decimal) else value for key, value in asdict(self).items()}


@dataclass(frozen=True)
class ReleaseEvidence:
    """Inputs supplied by an OOS run; no hidden state and no credentials."""

    start_cash: Decimal
    train_rows: int
    test_rows: int
    split_ts: str
    parameters_locked_before_test: bool
    execution_lag_bars: int
    fee_pct: Decimal
    slippage_pct: Decimal
    config_fingerprint: str
    strategy: str
    equity_curve: pd.DataFrame | list[float]
    trades: pd.DataFrame | list[dict[str, Any]]


@dataclass(frozen=True)
class ReleaseGateResult:
    passed: bool
    reasons: tuple[str, ...]
    report: dict[str, Any]


def _dec(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None or value == "":
        return default
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default
    return number if number.is_finite() else default


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _trades_frame(trades: pd.DataFrame | list[dict[str, Any]]) -> pd.DataFrame:
    if isinstance(trades, pd.DataFrame):
        return trades.copy()
    return pd.DataFrame(trades or [])


def _failed(reasons: tuple[str, ...], report: dict[str, Any]) -> ReleaseGateResult:
    return ReleaseGateResult(passed=False, reasons=reasons, report={**report, "status": "nicht bestanden"})


def evaluate_release_gate(
    evidence: ReleaseEvidence | None = None,
    criteria: ReleaseGateCriteria | None = None,
) -> ReleaseGateResult:
    """Evaluate OOS evidence. Missing or malformed data always fails."""
    cfg = criteria or ReleaseGateCriteria()
    base_report: dict[str, Any] = {
        "phase": "5",
        "implemented": True,
        "criteria": cfg.as_dict(),
        "evaluation": "chronologischer Out-of-Sample-Test",
    }

    if evidence is None:
        return _failed(
            ("Freigabe-Gate (Phase 5) nicht bestanden: kein OOS-Nachweis vorhanden.",),
            {**base_report, "evidence": None},
        )

    reasons: list[str] = []
    start_cash = _dec(evidence.start_cash)
    fee_pct = _dec(evidence.fee_pct)
    slippage_pct = _dec(evidence.slippage_pct)

    if start_cash <= 0:
        reasons.append("Das Startkapital des OOS-Tests ist nicht gueltig.")
    if int(evidence.train_rows) < cfg.min_train_rows:
        reasons.append(f"Zu wenige Trainingszeilen ({evidence.train_rows} < {cfg.min_train_rows}).")
    if int(evidence.test_rows) < cfg.min_test_rows:
        reasons.append(f"Zu wenige OOS-Zeilen ({evidence.test_rows} < {cfg.min_test_rows}).")
    if cfg.require_locked_parameters and not evidence.parameters_locked_before_test:
        reasons.append("Die Parameter wurden nicht vor dem OOS-Test fixiert.")
    if int(evidence.execution_lag_bars) < cfg.min_execution_lag_bars:
        reasons.append("Der OOS-Test erlaubt Ausfuehrung ohne Verzoegerung (Look-ahead-Risiko).")
    if not str(evidence.config_fingerprint or "").strip():
        reasons.append("Die Konfiguration des OOS-Tests hat keinen Fingerabdruck.")
    if cfg.require_full_costs and (fee_pct <= 0 or slippage_pct <= 0):
        reasons.append("Der OOS-Test hat keine positiven Gebuehren und Slippage angenommen.")

    trades = _trades_frame(evidence.trades)
    required_columns = {"side", "execution_time", "realized_pnl_after", "fee", "slippage_cost"}
    missing = sorted(required_columns - set(trades.columns))
    if missing:
        reasons.append("Das Trade-Log ist unvollstaendig: " + ", ".join(missing))
        return _failed(tuple(reasons), {**base_report, "evidence": {"strategy": evidence.strategy}})

    oos = trades[trades["execution_time"].astype(str) >= str(evidence.split_ts)].copy()
    if len(oos) != len(trades):
        reasons.append("Das Trade-Log enthaelt Trades ausserhalb des OOS-Zeitraums.")

    sells = oos[oos["side"].astype(str).str.upper() == "SELL"].copy()
    completed_sells = len(sells)
    if completed_sells < cfg.min_completed_sells:
        reasons.append(
            f"Zu wenige abgeschlossene Verkaufs-Trades ({completed_sells} < {cfg.min_completed_sells})."
        )

    realized = pd.to_numeric(sells["realized_pnl_after"], errors="coerce")
    if realized.isna().any():
        reasons.append("Mindestens ein Verkaufs-Trad hat keinen gueltigen realisierten PnL.")
        deltas = pd.Series(dtype=float)
        gross_profit = Decimal("0")
        gross_loss = Decimal("0")
        profit_factor: Decimal | None = None
    else:
        deltas = realized.diff()
        if len(deltas):
            deltas.iloc[0] = realized.iloc[0]
        gross_profit = sum((_dec(value) for value in deltas if _dec(value) > 0), Decimal("0"))
        gross_loss = -sum((_dec(value) for value in deltas if _dec(value) < 0), Decimal("0"))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else None
        if profit_factor is None:
            reasons.append("Profit Factor nicht berechenbar (keine Verlust-Trades im OOS-Test).")
        elif profit_factor < cfg.min_profit_factor:
            reasons.append(f"Profit Factor {profit_factor:.2f} unter {cfg.min_profit_factor:.2f}.")

    metrics = compute_metrics(
        equity_curve=evidence.equity_curve,
        trades_df=oos,
        start_cash=float(start_cash),
    )
    net_pnl = _dec(metrics.total_pnl)
    drawdown = abs(_dec(metrics.max_drawdown_pct))
    sharpe = _float(metrics.sharpe_ratio)

    if cfg.require_positive_net_pnl and net_pnl <= 0:
        reasons.append("Der OOS-Nettogewinn nach Kosten ist nicht positiv.")
    if drawdown > cfg.max_drawdown_pct:
        reasons.append(f"OOS-Drawdown {drawdown:.2%} ueber {cfg.max_drawdown_pct:.2%}.")
    if sharpe is None or Decimal(str(sharpe)) < cfg.min_sharpe:
        shown = "nicht verfuegbar" if sharpe is None else f"{sharpe:.2f}"
        reasons.append(f"OOS-Sharpe {shown} unter {cfg.min_sharpe:.2f}.")
    fees_total = _dec(metrics.fees_total)
    if cfg.require_full_costs and fees_total <= 0:
        reasons.append("Im OOS-Test wurden keine Gebuehren/Slippage gebucht.")

    report = {
        **base_report,
        "evidence": {
            "strategy": str(evidence.strategy),
            "train_rows": int(evidence.train_rows),
            "test_rows": int(evidence.test_rows),
            "split_ts": str(evidence.split_ts),
            "parameters_locked_before_test": bool(evidence.parameters_locked_before_test),
            "execution_lag_bars": int(evidence.execution_lag_bars),
            "fee_pct": str(fee_pct),
            "slippage_pct": str(slippage_pct),
            "config_fingerprint": str(evidence.config_fingerprint),
        },
        "metrics": {
            "completed_sells": completed_sells,
            "net_pnl": str(net_pnl),
            "max_drawdown": str(drawdown),
            "profit_factor": str(profit_factor) if profit_factor is not None else None,
            "sharpe_ratio": sharpe,
            "fees_total": str(fees_total),
            "end_value": metrics.end_value,
        },
    }
    return ReleaseGateResult(passed=not reasons, reasons=tuple(reasons), report=report)


def config_fingerprint(config: Any) -> str:
    """Stable hash of non-secret backtest settings."""
    import hashlib
    import json

    payload = asdict(config) if hasattr(config, "__dataclass_fields__") else dict(config)
    clean = {key: str(value) if isinstance(value, Decimal) else value for key, value in payload.items()}
    text = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def evaluate_release_gate_from_backtest(
    conn,
    df: pd.DataFrame,
    config: Any,
    *,
    split_index: int,
    parameters_locked_before_test: bool,
    start_cash: Decimal = Decimal("1000"),
    criteria: ReleaseGateCriteria | None = None,
):
    """Run one isolated OOS paper backtest and evaluate it. Paper data stays untouched."""
    import tempfile
    from pathlib import Path

    from ..backtest import run_backtest
    from ..db import fetch_all, get_connection, init_db

    if df is None or df.empty:
        return _failed(("Freigabe-Gate (Phase 5) nicht bestanden: keine Kursdaten.",), {"phase": "5", "implemented": True})
    if not 1 <= int(split_index) < len(df) - 1:
        return _failed(("Freigabe-Gate (Phase 5) nicht bestanden: ungueltiger OOS-Split.",), {"phase": "5", "implemented": True})

    oos_config = replace(
        config,
        start_index=int(split_index),
        execution_mode="paper",
        allow_sell_all_on_target=False,
    )
    split_ts = pd.Timestamp(df.iloc[int(split_index)]["timestamp"]).isoformat()

    with tempfile.TemporaryDirectory(prefix="freigabe_gate_") as tmp:
        eval_conn = get_connection(Path(tmp) / "gate_evaluation.db")
        try:
            init_db(eval_conn)
            run_backtest(eval_conn, df, oos_config, data_is_fresh=True)
            trades = fetch_all(
                eval_conn,
                "SELECT side, execution_time, realized_pnl_after, fee, slippage_cost FROM trades ORDER BY id",
            )
            equity = fetch_all(
                eval_conn,
                "SELECT ts, total_value FROM equity_history WHERE ts >= ? ORDER BY id",
                (split_ts,),
            )
        finally:
            eval_conn.close()

    equity_values = [row["total_value"] for row in equity]
    evidence = ReleaseEvidence(
        start_cash=start_cash,
        train_rows=int(split_index),
        test_rows=len(df) - int(split_index) - 1,
        split_ts=split_ts,
        parameters_locked_before_test=bool(parameters_locked_before_test),
        execution_lag_bars=1,
        fee_pct=Decimal(str(config.fee_pct)),
        slippage_pct=Decimal(str(config.slippage_pct)),
        config_fingerprint=config_fingerprint(oos_config),
        strategy=str(config.strategy),
        equity_curve=equity_values,
        trades=trades,
    )
    del conn  # The caller persists the report separately; never touch paper rows here.
    return evaluate_release_gate(evidence, criteria)
