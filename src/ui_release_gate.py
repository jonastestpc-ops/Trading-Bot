"""Phase-5 release-gate report and isolated OOS evaluation in the dashboard."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import streamlit as st

from src.db import fetch_all
from src.portfolio import get_state
from src.ui_historical import collect_config
from src.live.release_gate import (
    ReleaseGateCriteria,
    ReleaseGateResult,
    evaluate_release_gate_from_backtest,
)
from src.live.release_gate_store import load_latest_release_gate_report, save_release_gate_report


def _criteria_text(criteria: ReleaseGateCriteria) -> str:
    return (
        f"- Nur chronologischer Out-of-Sample-Test (mind. {criteria.min_train_rows} Trainingszeilen, "
        f"{criteria.min_test_rows} Testzeilen)\n"
        f"- Mindestens {criteria.min_completed_sells} abgeschlossene Verkaufs-Trades\n"
        f"- Nettogewinn nach Kosten > 0\n"
        f"- Maximal {criteria.max_drawdown_pct:.0%} Drawdown\n"
        f"- Profit Factor >= {criteria.min_profit_factor:.2f}\n"
        f"- Sharpe >= {criteria.min_sharpe:.2f}\n"
        f"- Parameter vor dem Test fixiert, Ausfuehrung erst im naechsten Bar\n"
        f"- Gebuehren und Slippage muessen gebucht sein; fehlende Daten sperren das Gate"
    )


def _show_result(result: ReleaseGateResult) -> None:
    prefix = "Freigabe-Gate BESTANDEN" if result.passed else "Freigabe-Gate NICHT bestanden"
    message = f"{prefix}: " + ("; ".join(result.reasons) if result.reasons else "alle Kriterien erfüllt.")
    if result.passed:
        st.success(message)
    else:
        st.error(message)

    report = result.report
    metrics = report.get("metrics", {}) if isinstance(report, dict) else {}
    evidence = report.get("evidence", {}) if isinstance(report, dict) else {}
    if isinstance(metrics, dict) and metrics:
        st.markdown(
            f"- Abgeschlossene Verkaufs-Trades: `{metrics.get('completed_sells')}`\n"
            f"- Netto-PnL nach Kosten: `{metrics.get('net_pnl')}`\n"
            f"- Max. Drawdown: `{metrics.get('max_drawdown')}`\n"
            f"- Profit Factor: `{metrics.get('profit_factor')}`\n"
            f"- Sharpe: `{metrics.get('sharpe_ratio')}`\n"
            f"- Gebuehren + Slippage: `{metrics.get('fees_total')}`"
        )
    if isinstance(evidence, dict) and evidence:
        st.caption(
            f"Strategie: {evidence.get('strategy')} | Split: {evidence.get('split_ts')} | "
            f"Konfigurations-Fingerabdruck: {evidence.get('config_fingerprint')}"
        )


def render_release_gate_panel(conn) -> None:
    """Render the report and an explicit, isolated evaluation button."""
    criteria = ReleaseGateCriteria()
    with st.expander("Freigabe-Gate (Phase 5)", expanded=False):
        st.caption(
            "Dieses Gate bewertet ausschliesslich einen Paper-Out-of-Sample-Lauf in einer temporären "
            "Datenbank. Das historische Paper-Konto bleibt unverändert. Ein bestandenes Gate erlaubt "
            "weiterhin keine Live-Orders; diese bleiben bis Phase 6 gesperrt."
        )
        st.markdown("**Kriterien (sehr streng)**")
        st.markdown(_criteria_text(criteria))

        stored = load_latest_release_gate_report()
        if stored is None:
            st.info("Kein gespeicherter OOS-Nachweis vorhanden. Das Gate gilt als nicht bestanden.")
        else:
            _show_result(stored)

        df = st.session_state.get("selected_df")
        if df is None or getattr(df, "empty", True):
            st.warning("Für die Auswertung müssen zuerst Kursdaten geladen werden.")
            return

        split_index = st.number_input(
            "OOS-Startindex",
            min_value=1,
            max_value=max(1, len(df) - 2),
            value=min(max(1, len(df) // 2), max(1, len(df) - 2)),
            key="gate_split_index",
        )
        locked = st.checkbox(
            "Ich bestätige: Strategie und Parameter wurden vor diesem OOS-Test fixiert.",
            key="gate_parameters_locked",
        )
        if st.button(
            "OOS-Gate auswerten (isoliert, kein Orderversand)",
            key="gate_evaluate_button",
            disabled=not locked,
        ):
            try:
                config = collect_config()
                start_cash = Decimal(str(get_state(conn).get("start_cash", "1000")))
                result = evaluate_release_gate_from_backtest(
                    conn,
                    df,
                    config,
                    split_index=int(split_index),
                    parameters_locked_before_test=bool(locked),
                    start_cash=start_cash,
                )
                save_release_gate_report(conn, result)
                st.session_state["gate_last_result"] = result.passed
                _show_result(result)
            except Exception as exc:
                st.error(f"Auswertung fehlgeschlagen ({type(exc).__name__}).")
