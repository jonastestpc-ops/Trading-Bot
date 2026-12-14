from __future__ import annotations

from decimal import Decimal
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import sys
import re

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# Allow running via `streamlit run src/app.py`
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.backtest import BacktestConfig, run_backtest
from src.data_sources import evaluate_data_freshness, load_csv_source, load_public_source, load_sample_source
from src.crypto_scanner import load_liquid_crypto_markets, scan_top_cryptos
from src.crypto_paper import CryptoPaperConfig, run_crypto_paper_backtest, save_crypto_paper_result
from src.crypto_market_data import fetch_spot_prices
from src.crypto_paper_live import (
    get_crypto_live_state,
    init_crypto_live_db,
    list_crypto_live_equity,
    list_crypto_live_events,
    list_crypto_live_positions,
    list_crypto_live_trades,
    pause_crypto_live_paper,
    recover_crypto_live_db,
    reset_crypto_live_paper,
    resume_crypto_live_paper,
    start_crypto_live_paper,
    stop_crypto_live_paper,
    worker_is_alive as live_worker_is_alive,
)
from src.db import fetch_all, get_connection, init_db, log_event, reset_portfolio
from src.metrics import compute_metrics
from src.portfolio import (
    get_snapshot,
    get_state,
    list_deposits,
    list_events,
    list_trades,
    record_deposit,
    set_status,
    set_target_settings,
    update_last_market,
)
from src.sample_markets import SAMPLE_MARKETS
from src.simulation_control import start_worker, worker_is_alive
from src.utils import fmt_money, fmt_pct, money, to_decimal



from .ui_common import (
    APP_TITLE, DB_PATH, SAMPLE_PATH, SAMPLE_DIR, SAMPLE_MARKETS,
    selected_symbol, get_eur_per_usdt, euro, status_pill,
    _add_directional_curve, _render_price_chart,
    load_selected_sample, load_data_from_ui,
)

def render_data_settings() -> None:
    st.subheader("1) Daten auswaehlen")
    st.caption("Fuer den schnellen Start: Beispieldaten lassen und auf 'Daten laden / aktualisieren' klicken.")

    st.selectbox(
        "Notierung der Quelldaten",
        options=["USD", "USDT", "EUR"],
        format_func=lambda value: {"USD": "US-Dollar → € umrechnen", "USDT": "Dollar-Stablecoin → € umrechnen", "EUR": "Bereits in €"}[value],
        key="ui_data_currency",
        help="Beispieldaten sind in US-Dollar notiert. Bei CSV-Dateien bitte die tatsächliche Notierung auswählen. Die Umrechnung nutzt den aktuellen öffentlichen Wechselkurs.",
    )

    st.selectbox(
        "Datenquelle",
        options=["Beispieldatei", "CSV-Upload", "Oeffentliche Quelle (optional)"],
        key="ui_source_mode",
        help="Beispieldatei = sofort testen. CSV = eigene Daten. Oeffentliche Quelle = optional und kann verzoegert sein.",
    )

    if st.session_state.ui_source_mode == "Beispieldatei":
        st.selectbox(
            "Beispielmarkt",
            options=list(SAMPLE_MARKETS),
            format_func=lambda ticker: SAMPLE_MARKETS[ticker][0],
            key="ui_sample_market",
            help="Einzelne historische Tagesdaten. Nach Auswahl auf 'Daten laden / aktualisieren' klicken.",
        )

    c1, c2 = st.columns([1, 1])
    with c1:
        st.text_input(
            "Symbol (Anzeige)",
            key="ui_symbol",
            help="Bei CSV/öffentlicher Quelle wird dieses Symbol angezeigt. Bei Beispieldaten setzt der Markt oben das Symbol.",
        )
    with c2:
        st.number_input(
            "Datenalter-Hinweis (Minuten)",
            min_value=1,
            max_value=60 * 24 * 30,
            step=60,
            key="ui_max_data_age",
            help="Zeigt bei historischen Daten einen Hinweis. Offline-Backtests werden dadurch nicht blockiert.",
        )

    if st.session_state.ui_source_mode == "CSV-Upload":
        st.file_uploader(
            "CSV-Datei hochladen",
            type=["csv"],
            key="ui_csv_upload",
            help="CSV mit Spalten wie timestamp/date, open, high, low, close, volume. Beispiel: data/sample_prices.csv",
        )
    elif st.session_state.ui_source_mode == "Oeffentliche Quelle (optional)":
        c3, c4 = st.columns([1, 1])
        with c3:
            st.text_input(
                "Oeffentliches Symbol (z. B. aapl.us)",
                key="ui_public_symbol",
                help="Beispiel fuer Stooq: aapl.us, msft.us. Ohne API-Key, aber nicht garantiert verfuegbar.",
            )
        with c4:
            st.number_input(
                "Tage laden (ca.)",
                min_value=30,
                max_value=3650,
                step=30,
                key="ui_public_days",
                help="Wie viele Tage ungefaehr geladen werden sollen (nur bei oeffentlicher Quelle).",
            )

    if st.button(
        "Daten laden / aktualisieren",
        type="primary",
        width="stretch",
        help="Laedt die ausgewaehlte Datenquelle, prueft das Format und zeigt den Status an.",
    ):
        load_data_from_ui()

    meta = st.session_state.data_meta
    df = st.session_state.selected_df
    status = meta.get("status", "missing")
    status_label = {"ok": "OK", "stale": "Veraltet", "missing": "Fehlt", "error": "Fehler"}.get(status, "Unbekannt")
    st.markdown(f"**Datenstatus:** {status_label}")
    st.caption(meta.get("message", "-"))
    st.caption(f"Quelle: {meta.get('source','-')} | Symbol: {meta.get('symbol','-')} | Zeilen: {len(df)}")

    if meta.get("last_timestamp") is not None:
        ts = pd.Timestamp(meta["last_timestamp"])
        fresh, fresh_msg = evaluate_data_freshness(ts, int(st.session_state.ui_max_data_age))
        st.caption(("OK " if fresh else "WARNUNG ") + f"Letzter Kurszeitpunkt: {ts.isoformat()} | {fresh_msg}")
    else:
        st.caption("Letzter Kurszeitpunkt: nicht verfuegbar")


def apply_strategy_preset(name: str) -> None:
    presets = {
        "Anfänger (sicher)": {
            "ui_strategy": "sma_crossover", "ui_short_window": 10, "ui_long_window": 30,
            "ui_max_position_pct": 0.25, "ui_max_order_value": 200.0, "ui_daily_loss_limit": 50.0,
            "ui_total_loss_limit": 150.0, "ui_max_trades_per_day": 3, "ui_min_minutes_between_trades": 0,
            "ui_fee_pct": 0.10, "ui_slippage_pct": 0.05, "ui_execution_price": "next_open",
            "ui_target_mode": "portfolio_value", "ui_target_value": 0.0, "ui_target_action": "pause_new_buys",
            "ui_protect_amount": 100.0, "ui_ml_buy": 0.60, "ui_ml_sell": 0.40,
        },
        "Standard": {
            "ui_strategy": "sma_crossover", "ui_short_window": 10, "ui_long_window": 30,
            "ui_max_position_pct": 0.50, "ui_max_order_value": 500.0, "ui_daily_loss_limit": 100.0,
            "ui_total_loss_limit": 300.0, "ui_max_trades_per_day": 10, "ui_min_minutes_between_trades": 0,
            "ui_fee_pct": 0.10, "ui_slippage_pct": 0.05, "ui_execution_price": "next_open",
            "ui_target_mode": "portfolio_value", "ui_target_value": 0.0, "ui_target_action": "pause_new_buys",
            "ui_protect_amount": 0.0, "ui_ml_buy": 0.55, "ui_ml_sell": 0.45,
        },
        "Experimentell (ML)": {
            "ui_strategy": "ml", "ui_short_window": 10, "ui_long_window": 30,
            "ui_max_position_pct": 0.20, "ui_max_order_value": 150.0, "ui_daily_loss_limit": 50.0,
            "ui_total_loss_limit": 100.0, "ui_max_trades_per_day": 5, "ui_min_minutes_between_trades": 0,
            "ui_fee_pct": 0.10, "ui_slippage_pct": 0.05, "ui_execution_price": "next_open",
            "ui_target_mode": "portfolio_value", "ui_target_value": 0.0, "ui_target_action": "pause_new_buys",
            "ui_protect_amount": 100.0, "ui_ml_buy": 0.60, "ui_ml_sell": 0.40,
        },
    }
    for k,v in presets[name].items():
        st.session_state[k] = v


def render_bot_settings() -> None:
    st.subheader("2) Bot einstellen")
    st.caption("Alle wichtigen Felder haben Hilfetexte. Maus darüber halten = kurze Erklärung.")
    p1, p2, p3 = st.columns(3)
    with p1:
        if st.button("Preset: Anfänger (sicher)", width="stretch"):
            apply_strategy_preset("Anfänger (sicher)")
            st.rerun()
    with p2:
        if st.button("Preset: Standard", width="stretch"):
            apply_strategy_preset("Standard")
            st.rerun()
    with p3:
        if st.button("Preset: Experimentell (ML)", width="stretch"):
            apply_strategy_preset("Experimentell (ML)")
            st.rerun()
    st.caption("Presets setzen nur Einstellungen. Daten und Konto bleiben unverändert.")

    st.markdown("### Strategie und Ausführung")
    c1, c2, c3 = st.columns(3)
    with c1:
            st.info("Diese Version verarbeitet ausschließlich geladene historische Daten. Echtzeit- und Wallet-Orders sind deaktiviert.")
            st.selectbox(
                "Strategie",
                ["buy_and_hold", "sma_crossover", "ml"],
                format_func=lambda x: {
                    "buy_and_hold": "Buy & Hold (einfacher Vergleich)",
                    "sma_crossover": "SMA Crossover (Trend-Signal)",
                    "ml": "ML-Modell (einfach, experimentell)",
                }[x],
                key="ui_strategy",
                help="Buy & Hold kauft einmal und haelt. SMA vergleicht zwei gleitende Durchschnitte. ML nutzt ein einfaches Lernmodell (keine Garantie).",
            )
            st.number_input(
                "Startindex (Datenzeile)",
                min_value=0,
                step=1,
                key="ui_start_index",
                help="Ab welcher Zeile der geladenen Daten die Simulation starten soll (0 = Anfang).",
            )
    with c2:
            st.number_input("SMA kurz", min_value=2, step=1, key="ui_short_window",
                            help="Kurzes Fenster fuer den gleitenden Durchschnitt (reagiert schneller). Nur fuer SMA-Strategie relevant.")
            st.number_input("SMA lang", min_value=3, step=1, key="ui_long_window",
                            help="Langes Fenster fuer den gleitenden Durchschnitt (langsamer). Muss groesser als SMA kurz sein.")
            st.slider("Max. Portfolioanteil pro Trade", min_value=0.05, max_value=1.0, step=0.05, key="ui_max_position_pct",
                      help="Maximaler Anteil des Gesamtwerts, der in einen einzelnen Kauf gehen darf.")
            st.number_input("Max. Orderwert (EUR)", min_value=1.0, step=10.0, key="ui_max_order_value",
                            help="Maximaler EUR-Betrag pro Kauf (zusaetzliche Sicherheitsgrenze).")
    with c3:
            st.number_input("Tagesverlustlimit (EUR)", min_value=0.0, step=10.0, key="ui_daily_loss_limit",
                            help="Wenn der realisierte Tagesverlust dieses Limit erreicht, werden neue Kaeufe blockiert.")
            st.number_input("Gesamtverlustlimit (EUR)", min_value=0.0, step=10.0, key="ui_total_loss_limit",
                            help="Wenn der realisierte Gesamtverlust dieses Limit erreicht, werden neue Kaeufe blockiert.")
            st.number_input("Max. Trades pro Tag", min_value=1, step=1, key="ui_max_trades_per_day",
                            help="Begrenzt die Anzahl der simulierten Trades pro Tag.")
            st.number_input("Mindestabstand Trades (Minuten)", min_value=0, step=1, key="ui_min_minutes_between_trades",
                            help="Mindestwartezeit zwischen zwei Trades. 0 = kein Mindestabstand.")

    st.markdown("### Gebühren, Ziel und ML")
    d1, d2, d3 = st.columns(3)
    with d1:
            st.number_input("Gebuehr (%)", min_value=0.0, max_value=20.0, step=0.01, key="ui_fee_pct",
                            help="Simulierte Handelsgebuehr in Prozent pro Trade.")
            st.number_input("Slippage (%)", min_value=0.0, max_value=20.0, step=0.01, key="ui_slippage_pct",
                            help="Vereinfachte Annahme fuer Preisabweichung bei Ausfuehrung (Simulation).")
            st.selectbox("Ausfuehrungspreis", ["next_open", "next_close"],
                         format_func=lambda x: "Naechster Open (empfohlen)" if x == "next_open" else "Naechster Close",
                         key="ui_execution_price",
                         help="Zu welchem Kurs ein Signal nach der Signalzeile simuliert ausgefuehrt wird.")
    with d2:
            st.selectbox("Zielgroesse", ["portfolio_value", "cash_value"],
                         format_func=lambda x: "Portfolio-Gesamtwert" if x == "portfolio_value" else "Nur virtuelles Bargeld",
                         key="ui_target_mode",
                         help="Legt fest, worauf sich der Zielwert bezieht: Gesamtwert oder nur Bargeld.")
            st.number_input("Zielwert (EUR)", min_value=0.0, step=10.0, key="ui_target_value",
                            help="Wenn dieser Wert erreicht wird, greift die Zielregel (z. B. keine neuen Kaeufe).")
            st.selectbox("Bei Zielerreichung", ["pause_new_buys", "manage_positions_only", "simulate_sell_all"],
                         format_func=lambda x: {
                             "pause_new_buys": "Neue Kaeufe stoppen / pausieren",
                             "manage_positions_only": "Nur Positionen verwalten (keine neuen Kaeufe)",
                             "simulate_sell_all": "Position simuliert verkaufen (nur nach Bestaetigung)",
                         }[x],
                         key="ui_target_action",
                         help="Was nach Zielerreichung passieren soll. 'Simuliert verkaufen' verkauft nur im Paper-Trading, nicht echt.")
    with d3:
            st.number_input("Mindest-Bargeldreserve (EUR)", min_value=0.0, step=10.0, key="ui_protect_amount",
                            help="Neue Käufe werden blockiert, wenn danach weniger virtuelles Bargeld als diese Reserve übrig wäre.")
            st.slider("ML Kaufschwelle (p_up)", min_value=0.50, max_value=0.99, step=0.01, key="ui_ml_buy",
                      help="Nur fuer ML-Strategie: Mindestwahrscheinlichkeit fuer Kaufsignal.")
            st.slider("ML Verkaufsschwelle (p_up)", min_value=0.01, max_value=0.50, step=0.01, key="ui_ml_sell",
                      help="Nur fuer ML-Strategie: Unter dieser Wahrscheinlichkeit kann ein Verkaufssignal entstehen (wenn Position offen).")

    st.markdown("**3) Sicherheitsbestätigung (Pflicht vor Start)**")
    st.checkbox("Ich verstehe: Das ist nur Paper-Trading (keine echten Orders).", key="ui_confirm_start",
                help="Muss aktiv sein, bevor die Simulation gestartet werden kann.")
    if st.session_state.ui_target_action == "simulate_sell_all":
        st.checkbox("Ich bestätige: Bei Zielerreichung darf die App Positionen SIMULIERT verkaufen.",
                    key="ui_confirm_sell_all",
                    help="Nur für die Zielaktion 'simuliert verkaufen'. Kein echter Verkauf.")

    with st.container(border=True):
        st.markdown("**Risiko-Zusammenfassung vor dem Start**")
        st.markdown(
            f"- Strategie: `{st.session_state.ui_strategy}` | Ausführung: `{st.session_state.ui_execution_price}`\n"
            f"- Max. Order: {float(st.session_state.ui_max_order_value):.2f} EUR | Max. Positionsanteil: {float(st.session_state.ui_max_position_pct)*100:.0f}%\n"
            f"- Tagesverlustlimit: {float(st.session_state.ui_daily_loss_limit):.2f} EUR | Gesamtverlustlimit: {float(st.session_state.ui_total_loss_limit):.2f} EUR\n"
            f"- Max. Trades/Tag: {int(st.session_state.ui_max_trades_per_day)} | Mindestabstand: {int(st.session_state.ui_min_minutes_between_trades)} min\n"
            f"- Gebühren/Slippage (Annahme): {float(st.session_state.ui_fee_pct):.2f}% / {float(st.session_state.ui_slippage_pct):.2f}%\n"
            f"- Cash-Reserve: {float(st.session_state.ui_protect_amount):.2f} EUR | Ziel: {st.session_state.ui_target_mode}={float(st.session_state.ui_target_value):.2f} EUR"
        )
        if st.session_state.ui_strategy == "ml":
            st.warning("ML ist experimentell (einfaches Modell, keine Prognosegarantie). Nutze dafür genug Daten vor dem Startindex.")

    if not st.session_state.ui_confirm_start:
        st.warning("Start ist noch blockiert: Bitte die Sicherheitsbestätigung oben aktivieren.")


def collect_config() -> BacktestConfig:
    return BacktestConfig(
        symbol=selected_symbol(),
        strategy=st.session_state.ui_strategy,
        start_index=int(st.session_state.ui_start_index),
        short_window=int(st.session_state.ui_short_window),
        long_window=int(st.session_state.ui_long_window),
        ml_buy_threshold=float(st.session_state.ui_ml_buy),
        ml_sell_threshold=float(st.session_state.ui_ml_sell),
        max_position_pct=float(st.session_state.ui_max_position_pct),
        max_order_value=money(st.session_state.ui_max_order_value),
        daily_loss_limit=money(st.session_state.ui_daily_loss_limit),
        total_loss_limit=money(st.session_state.ui_total_loss_limit),
        max_trades_per_day=int(st.session_state.ui_max_trades_per_day),
        min_minutes_between_trades=int(st.session_state.ui_min_minutes_between_trades),
        fee_pct=float(st.session_state.ui_fee_pct) / 100.0,
        slippage_pct=float(st.session_state.ui_slippage_pct) / 100.0,
        max_data_age_minutes=int(st.session_state.ui_max_data_age),
        target_mode=st.session_state.ui_target_mode,
        target_value=money(st.session_state.ui_target_value) if float(st.session_state.ui_target_value) > 0 else None,
        target_action=st.session_state.ui_target_action,
        protect_amount=money(st.session_state.ui_protect_amount) if float(st.session_state.ui_protect_amount) > 0 else None,
        execution_price=st.session_state.ui_execution_price,
        allow_sell_all_on_target=bool(st.session_state.ui_confirm_sell_all),
    )


def load_equity_df(conn) -> pd.DataFrame:
    rows = fetch_all(conn, "SELECT * FROM equity_history ORDER BY ts ASC, id ASC")
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["ts"], errors="coerce")
    for col in ["price", "cash", "position_value", "total_value", "drawdown_pct"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _historical_run_report(conn) -> dict[str, object]:
    eq = load_equity_df(conn)
    trades = list_trades(conn, limit=5000)
    state = get_state(conn)
    start_cash = to_decimal(state.get("start_cash") or "1000")
    if not eq.empty:
        end_value = to_decimal(eq.iloc[-1]["total_value"])
        peak = pd.to_numeric(eq["total_value"], errors="coerce").cummax()
        dd = (pd.to_numeric(eq["total_value"], errors="coerce") / peak - 1.0).min()
        max_dd = float(dd) if pd.notna(dd) else 0.0
        bars = len(eq)
    else:
        end_value = start_cash
        max_dd = 0.0
        bars = 0
    pnl = end_value - start_cash
    ret = float((pnl / start_cash) * Decimal("100")) if start_cash > 0 else 0.0
    blocked = sum(1 for e in list_events(conn, limit=500) if e.get("event_type") in {"trade_blocked", "risk_limit"})
    buy_hold = None
    df = st.session_state.get("selected_df")
    if isinstance(df, pd.DataFrame) and not df.empty and "close" in df.columns and len(df) >= 2:
        closes = pd.to_numeric(df["close"], errors="coerce").dropna()
        if len(closes) >= 2 and float(closes.iloc[0]) > 0:
            buy_hold = (float(closes.iloc[-1]) / float(closes.iloc[0]) - 1.0) * 100.0
    reason = "Keine Trades: "
    if not trades:
        if blocked > 0:
            reason += "Signale wurden durch Risiko-/Datenregeln blockiert (siehe Ereignis-Log)."
        elif bars > 0:
            reason += "Strategie hat im Zeitraum keine Kauf-/Verkaufs-Signale erzeugt."
        else:
            reason += "Noch kein Lauf gestartet."
    else:
        reason = "Trades vorhanden. Details siehe Trade-Log."
    return {
        "start_cash": start_cash, "end_value": end_value, "pnl": pnl, "ret_pct": ret,
        "max_dd_pct": max_dd * 100.0, "trade_count": len(trades), "bars": bars,
        "blocked": blocked, "buy_hold_pct": buy_hold, "reason": reason,
        "status": state.get("bot_status", "-"), "status_reason": state.get("status_reason", ""),
    }


def render_status_and_start(conn) -> None:
    state = get_state(conn)
    df = st.session_state.selected_df
    meta = st.session_state.data_meta

    fresh = False
    fresh_msg = "Keine Daten geladen."
    if meta.get("last_timestamp") is not None:
        fresh, fresh_msg = evaluate_data_freshness(pd.Timestamp(meta["last_timestamp"]), int(st.session_state.ui_max_data_age))

    effective_status = state["bot_status"]
    if df.empty or meta.get("status") == "error":
        effective_status = "Daten fehlen"

    st.markdown('<div class="hero-card">', unsafe_allow_html=True)
    top1, top2 = st.columns([2.2, 1])
    with top1:
        st.markdown('<p class="hero-title">Paper-Trading Cockpit</p>', unsafe_allow_html=True)
        st.markdown(
            '<p class="hero-sub">Lokale Simulation mit virtuellem Geld. Keine echten Orders, keine Broker-Verbindung, keine echte Finanzberatung.</p>',
            unsafe_allow_html=True,
        )
        st.markdown(status_pill(effective_status), unsafe_allow_html=True)
        st.caption(f"Statusgrund: {state.get('status_reason') or '-'}")
    with top2:
        st.caption("Historischer Backtest · getrennt vom Live-Krypto-Paper")

    # Key info cards (always visible)
    snap = get_snapshot(conn, selected_symbol(), current_price=(float(df["close"].iloc[-1]) if not df.empty else None))
    target_value = to_decimal(state["target_value"]) if state.get("target_value") else None
    target_progress = None
    if target_value and target_value > 0:
        basis = snap.cash if state.get("target_mode") == "cash_value" else snap.total_value
        target_progress = min(float((basis / target_value) * Decimal("100")), 999.0)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Portfolio-Gesamtwert", fmt_money(snap.total_value), help="Bargeld + Positionswert zum aktuellen/letzten Kurs.")
    m2.metric("Virtuelles Bargeld", fmt_money(snap.cash), help="Freies virtuelles Guthaben fuer neue simulierte Kaeufe.")
    m3.metric("Unrealisierter PnL", fmt_money(snap.unrealized_pnl), help="Gewinn/Verlust der offenen Position (noch nicht verkauft).")
    m4.metric("Ziel-Fortschritt", (f"{target_progress:.1f} %" if target_progress is not None else "kein Ziel"),
              help="Wie nah der gewaehlte Zielwert bereits erreicht ist.")

    st.markdown('</div>', unsafe_allow_html=True)

    # Beginner steps
    st.markdown("### Schnellstart (3 Schritte)")
    s1, s2, s3 = st.columns(3)
    with s1:
        st.markdown('<div class="step-card"><div class="step-title">1. Daten laden</div><div class="step-text">Links in der Sidebar Beispieldaten oder CSV laden. Ohne Daten keine Simulation.</div></div>', unsafe_allow_html=True)
    with s2:
        st.markdown('<div class="step-card"><div class="step-title">2. Einstellungen pruefen</div><div class="step-text">Strategie, Risiko und Ziel kontrollieren. Hilfetexte stehen an jedem Feld.</div></div>', unsafe_allow_html=True)
    with s3:
        st.markdown('<div class="step-card"><div class="step-title">3. Start drücken</div><div class="step-text">Sicherheits-Haken setzen; der historische Lauf lässt sich pausieren und stoppen.</div></div>', unsafe_allow_html=True)

    st.markdown("### Steuerung")
    worker_alive = worker_is_alive()
    is_paused = bool(state.get("paused"))
    has_history = bool(fetch_all(conn, "SELECT id FROM equity_history LIMIT 1"))
    needs_sell_confirm = (st.session_state.ui_target_action == "simulate_sell_all" and not st.session_state.ui_confirm_sell_all)
    start_disabled = (
        not st.session_state.ui_confirm_start
        or needs_sell_confirm
        or df.empty
        or meta.get("status") == "error"
        or state.get("bot_status") == "Simulation aktiv"
        or worker_alive
        or has_history
    )
    b1, b2, b3, b4, b5 = st.columns([1,1,1,1.2,1.1])
    with b1:
        if st.button("Start", type="primary", width="stretch", disabled=start_disabled,
                     help="Startet einen historischen Paper-Backtest mit den geladenen Daten."):
            run_simulation(conn)
    with b2:
        is_stopping = bool(state.get("stop_requested"))
        control_label = "Stop läuft" if is_stopping else ("Fortsetzen" if is_paused else "Pause")
        control_disabled = not worker_alive or is_stopping
        if st.button(control_label, width="stretch", disabled=control_disabled,
                     help="Hält den Backtest an oder setzt ihn an der nächsten Datenzeile fort."):
            if is_paused:
                set_status(conn, "Simulation aktiv", "Backtest vom Benutzer fortgesetzt.", paused=False)
                log_event(conn, "status", "Simulation fortgesetzt (Benutzeraktion).")
            else:
                set_status(conn, "pausiert", "Backtest vom Benutzer pausiert.", paused=True)
                log_event(conn, "status", "Simulation pausiert (Benutzeraktion).")
            conn.commit()
            st.rerun()
    with b3:
        if st.button("Stop", width="stretch", disabled=not worker_alive or is_stopping,
                     help="Bricht den Backtest nach der gerade bearbeiteten Datenzeile ab."):
            set_status(conn, "gestoppt", "Backtest wird gestoppt.", paused=True, stop_requested=True)
            log_event(conn, "status", "Simulation gestoppt (Benutzeraktion).")
            conn.commit()
            st.rerun()
    with b4:
        if st.button("Schnell: Beispieldaten laden", width="stretch",
                     help="Lädt die mitgelieferte lokale Beispieldatei (schnellster Start)."):
            # Use the selected built-in market without changing widget-backed keys.
            res = load_selected_sample()
            source_currency = st.session_state.get("ui_data_currency", "USD")
            if source_currency in {"USD", "USDT"}:
                try:
                    fx = get_eur_per_usdt()
                    for column in ("open", "high", "low", "close"):
                        if column in res.df:
                            res.df[column] = pd.to_numeric(res.df[column], errors="coerce") * fx
                    res.message = f"{res.message} Kurswerte in Euro angenähert umgerechnet (Quelle: {source_currency})."
                except Exception as exc:
                    st.error(f"Beispieldaten konnten nicht in Euro umgerechnet werden: {exc}")
                    return
            st.session_state.selected_df = res.df
            st.session_state.data_meta = {
                "source": res.source_label,
                "symbol": getattr(res, "symbol", selected_symbol()),
                "status": res.status,
                "message": res.message,
                "last_timestamp": res.last_timestamp,
            }
            st.rerun()
    with b5:
        st.button("Status aktualisieren", width="stretch", help="Liest Status und Fortschritt aus der lokalen Datenbank neu ein.")

    blockers = []
    if df.empty:
        blockers.append("Daten laden (Sidebar: 'Daten laden / aktualisieren').")
    if not st.session_state.ui_confirm_start:
        blockers.append("Sicherheits-Haken im Tab 'Einstellungen' aktivieren.")
    if st.session_state.ui_target_action == "simulate_sell_all" and not st.session_state.ui_confirm_sell_all:
        blockers.append("Zusatzbestaetigung fuer 'simuliert verkaufen bei Zielerreichung' aktivieren.")
    if has_history:
        blockers.append("Es gibt bereits einen Lauf. Für einen unabhängigen Lauf erst das Paper-Konto nach Bestätigung zurücksetzen.")

    if blockers:
        st.warning("**Start-Checkliste (noch offen):**\n- " + "\n- ".join(blockers))
    else:
        st.success("Start bereit: historische Daten sind geladen und die Sicherheitsfreigabe ist aktiv.")

    if df is not None and not df.empty and not fresh:
        st.caption(f"Hinweis: {fresh_msg} Das ist historische Simulation; die Datenalter-Prüfung blockiert diesen Backtest nicht.")

    progress_total = int(state.get("progress_total") or 0)
    progress_current = min(int(state.get("progress_current") or 0), progress_total)
    if worker_alive and progress_total:
        st.progress(progress_current / progress_total, text=f"Backtest: {progress_current} / {progress_total} Datenzeilen")

    if state.get("bot_status") == "Ziel erreicht":
        st.success("Ziel erreicht: Laut Regel werden keine neuen Kaeufe mehr gestartet (je nach Zielaktion).")

    if st.session_state.last_run_info:
        st.info(st.session_state.last_run_info)

    st.markdown("### Start, Pause und Stop")
    st.markdown(
        "- **Start**: Beginnt einen historischen Lauf über die geladene Kursreihe.\n"
        "- **Pause/Fortsetzen**: Hält den Lauf an der nächsten Datenzeile an oder setzt ihn fort.\n"
        "- **Stop**: Beendet den Lauf nach der aktuellen Datenzeile. Ein neuer Lauf braucht ein bestätigtes Zurücksetzen.\n"
        "- **Reset** (Sidebar): Loescht die lokale Simulationshistorie und setzt das Konto zurueck."
    )


def run_simulation(conn) -> None:
    df = st.session_state.selected_df.copy()
    meta = st.session_state.data_meta
    if df.empty:
        st.error("Keine Daten geladen.")
        return

    cfg = collect_config()
    state = get_state(conn)
    existing_history = fetch_all(conn, "SELECT id FROM equity_history LIMIT 1")
    if worker_is_alive():
        st.warning("Eine Simulation läuft bereits.")
        return
    if state.get("bot_status") == "Simulation aktiv":
        st.warning("Eine Simulation ist bereits aktiv. Bitte zuerst Pause oder Stop verwenden.")
        return
    if existing_history:
        st.error("Es gibt bereits einen Simulationslauf. Setze das Paper-Konto nach Bestätigung zurück, bevor du einen neuen Lauf startest. So werden historische Läufe nicht vermischt.")
        return

    # Safety gates
    if not st.session_state.ui_confirm_start:
        st.error("Start blockiert: Sicherheitsbestaetigung fehlt.")
        return
    if cfg.target_action == "simulate_sell_all" and not st.session_state.ui_confirm_sell_all:
        st.error("Start blockiert: Bitte die Zusatzbestaetigung fuer 'simuliert verkaufen bei Zielerreichung' aktivieren.")
        return
    if meta.get("status") == "error":
        st.error(f"Start blockiert: Datenfehler. {meta.get('message','')}")
        return
    if cfg.start_index >= len(df):
        st.error(f"Startindex liegt ausserhalb der geladenen Daten (max. {max(len(df)-1, 0)}).")
        return
    if cfg.strategy == "sma_crossover" and cfg.short_window >= cfg.long_window:
        st.error("Ungueltige SMA-Einstellung: SMA kurz muss kleiner als SMA lang sein.")
        return

    set_target_settings(
        conn,
        target_mode=cfg.target_mode,
        target_value=cfg.target_value,
        target_action=cfg.target_action,
        protect_amount=cfg.protect_amount,
    )
    conn.commit()
    st.session_state.last_run_info = None
    if not start_worker(_run_simulation_worker, df, cfg):
        st.error("Eine Simulation läuft bereits.")
        return
    st.success("Paper-Backtest gestartet. Du kannst ihn jetzt pausieren oder stoppen.")
    st.rerun()


def _run_simulation_worker(df: pd.DataFrame, cfg: BacktestConfig) -> None:
    """Run the simulation off the UI thread so pause/stop remain responsive."""
    conn = get_connection(DB_PATH)
    try:
        result = run_backtest(conn, df, cfg, data_is_fresh=True)
        conn.commit()
        log_event(
            conn,
            "sim_summary",
            f"Backtest abgeschlossen: {result.trades_count} Trades, {len(result.signals)} Signale.",
            details=f"status={result.final_status}; reason={result.stopped_reason or ''}",
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        log_event(conn, "error", f"Simulationslauf fehlgeschlagen: {exc}", level="ERROR")
        set_status(conn, "Fehler", "Simulationslauf fehlgeschlagen. Details stehen im Ereignisprotokoll.", paused=True, stop_requested=False)
        conn.commit()
    finally:
        conn.close()


def render_charts(conn) -> None:
    st.subheader("Kurse und Portfolioverlauf")
    df = st.session_state.selected_df
    eq = load_equity_df(conn)

    chart_col1, chart_col2 = st.columns([1.2, 1])
    with chart_col1:
        st.markdown("**Kursverlauf (geladene Daten)**")
        if df.empty:
            st.info("Noch keine Kursdaten geladen.")
        else:
            fig = go.Figure()
            _add_directional_curve(fig, df["timestamp"].tolist(), pd.to_numeric(df["close"], errors="coerce").tolist(), "Kurs")
            fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), xaxis_title="Zeit", yaxis_title="Preis (€)")
            st.plotly_chart(fig, width="stretch")
            st.caption("Tipp: Mit Maus ueber die Linie fahren, um genaue Werte zu sehen.")

    with chart_col2:
        st.markdown("**Portfolio-Gesamtwert (Simulation)**")
        if eq.empty:
            st.info("Noch keine Simulation ausgefuehrt. Nach dem ersten Lauf erscheint hier die Wertkurve.")
        else:
            fig2 = go.Figure()
            _add_directional_curve(fig2, eq["ts"].tolist(), pd.to_numeric(eq["total_value"], errors="coerce").tolist(), "Kontowert")
            fig2.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), xaxis_title="Zeit", yaxis_title="EUR")
            st.plotly_chart(fig2, width="stretch")
            st.caption("Die Kurve zeigt den simulierten Gesamtwert (Bargeld + Position).")

    if not eq.empty:
        st.markdown("**Drawdown (Rueckgang vom Hoch)**")
        dd = eq.copy()
        dd["drawdown_pct"] = pd.to_numeric(dd["drawdown_pct"], errors="coerce")
        fig3 = px.area(dd, x="ts", y="drawdown_pct", color_discrete_sequence=["#dc2626"])
        fig3.update_layout(height=220, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="Drawdown")
        st.plotly_chart(fig3, width="stretch")
        st.caption("Negativer Wert = Abstand zum bisherigen Hoch des simulierten Gesamtwerts.")


def _run_quality_summary(conn) -> dict[str, int | str]:
    events = list_events(conn, limit=500)
    trades = list_trades(conn, limit=500)
    buys = sum(1 for t in trades if t.get("side") == "BUY")
    sells = sum(1 for t in trades if t.get("side") == "SELL")
    blocked = sum(1 for e in events if e.get("event_type") == "trade_blocked")
    risk_stops = sum(1 for e in events if e.get("event_type") == "risk_limit")
    target = sum(1 for e in events if e.get("event_type") == "target_reached")
    last_reason = ""
    for e in events:
        if e.get("event_type") in {"trade_blocked", "risk_limit", "target_reached", "sim_end", "sim_start"}:
            last_reason = str(e.get("message") or "")
            break
    return {"buys": buys, "sells": sells, "blocked": blocked, "risk_stops": risk_stops, "target_events": target, "last_reason": last_reason}


def render_trades_and_explain(conn) -> None:
    st.subheader("Trade-Log und Erklärungen")
    trades = list_trades(conn, limit=200)
    events = list_events(conn, limit=200)
    summary = _run_quality_summary(conn)

    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Käufe", str(summary["buys"]))
    s2.metric("Verkäufe", str(summary["sells"]))
    s3.metric("Blockierte Signale", str(summary["blocked"]))
    s4.metric("Risiko-/Ziel-Ereignisse", str(int(summary["risk_stops"]) + int(summary["target_events"])))
    if summary.get("last_reason"):
        st.caption(f"Letzter relevanter Hinweis: {summary['last_reason']}")

    t1, t2 = st.columns(2)
    with t1:
        st.markdown("**Letzte simulierte Trades**")
        if not trades:
            st.info("Noch keine Trades vorhanden. Häufige Gründe: keine Signale, Risiko-Limits, Daten zu kurz oder bereits offene Position.")
        else:
            tdf = pd.DataFrame(trades)
            compact_cols = ["ts", "side", "quantity", "price", "fee", "cash_after", "strategy", "reason"]
            detail_cols = compact_cols + ["position_qty_after", "signal_time", "execution_time", "slippage_cost", "realized_pnl_after"]
            show_cols = [c for c in (compact_cols if st.session_state.get("ui_table_compact", True) else detail_cols) if c in tdf.columns]
            st.dataframe(tdf[show_cols], width="stretch", hide_index=True)
            csv = tdf.to_csv(index=False).encode("utf-8")
            st.download_button("Trades als CSV herunterladen", data=csv, file_name="paper_trades.csv", mime="text/csv",
                               help="Export für eigene Auswertung (Excel/Sheets).")
    with t2:
        st.markdown("**Ereignis-Log (Warum wurde etwas gemacht/blockiert?)**")
        if not events:
            st.info("Noch keine Ereignisse vorhanden.")
        else:
            edf = pd.DataFrame(events)
            compact_cols = ["ts", "level", "event_type", "message"]
            detail_cols = compact_cols + ["details"]
            show_cols = [c for c in (compact_cols if st.session_state.get("ui_table_compact", True) else detail_cols) if c in edf.columns]
            st.dataframe(edf[show_cols], width="stretch", hide_index=True)

    st.markdown("### Kennzahlen erklärt")
    st.markdown(
        "- **Simulation aktiv / pausiert / gestoppt**: Zustand des lokalen Bots (nur Paper-Trading).\n"
        "- **Ziel erreicht**: Deine eingestellte Zielregel wurde ausgelöst; je nach Einstellung werden keine neuen Käufe gemacht.\n"
        "- **Unrealisierter PnL**: Gewinn/Verlust einer offenen Position, solange sie nicht verkauft ist.\n"
        "- **Realisierter PnL**: Gewinn/Verlust aus bereits verkauften Trades (inkl. Gebühren/Slippage-Effekt).\n"
        "- **Drawdown**: Wie stark der Gesamtwert vom bisherigen Hoch gefallen ist.\n"
        "- **Keine echten Orders**: Alles läuft nur lokal in dieser Simulation."
    )


def render_backtest_report(conn) -> None:
    report = _historical_run_report(conn)
    st.subheader("Ergebnisübersicht (Backtest)")
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Startkapital", fmt_money(report["start_cash"]))
    c2.metric("Endwert", fmt_money(report["end_value"]))
    pnl = to_decimal(report["pnl"])
    c3.metric("Gesamt-PnL", fmt_money(pnl), delta=f"{float(report['ret_pct']):+.2f}%")
    c4.metric("Max. Drawdown", f"{float(report['max_dd_pct']):.2f}%")
    c5.metric("Trades", str(report["trade_count"]))
    b1, b2, b3 = st.columns(3)
    bh = report.get("buy_hold_pct")
    b1.metric("Buy-&-Hold (geladene Daten)", "n/a" if bh is None else f"{float(bh):+.2f}%")
    b2.metric("Blockierte/Risiko-Ereignisse", str(report["blocked"]))
    b3.metric("Simulierte Datenpunkte", str(report["bars"]))
    st.caption(f"Status: {report['status']} · {report['status_reason']}")
    if int(report["trade_count"]) == 0:
        st.warning(report["reason"])
    else:
        st.info(report["reason"])
    # export report
    export = {
        "start_cash": str(report["start_cash"]),
        "end_value": str(report["end_value"]),
        "pnl": str(report["pnl"]),
        "return_pct": round(float(report["ret_pct"]), 4),
        "max_drawdown_pct": round(float(report["max_dd_pct"]), 4),
        "trade_count": int(report["trade_count"]),
        "buy_hold_return_pct": None if bh is None else round(float(bh), 4),
        "blocked_events": int(report["blocked"]),
        "status": report["status"],
        "status_reason": report["status_reason"],
        "symbol": selected_symbol(),
        "strategy": st.session_state.get("ui_strategy"),
    }
    st.download_button("Run-Report als JSON herunterladen", data=pd.Series(export).to_json(force_ascii=False, indent=2).encode("utf-8"),
                       file_name="paper_backtest_report.json", mime="application/json")


def render_metrics(conn) -> None:
    st.subheader("Kennzahlen (einfach erklärt)")
    state = get_state(conn)
    symbol = selected_symbol()
    df = st.session_state.selected_df
    current_price = float(df["close"].iloc[-1]) if not df.empty else None
    snap = get_snapshot(conn, symbol, current_price=current_price)
    trades = list_trades(conn, limit=5000)
    eq_rows = fetch_all(conn, "SELECT ts, total_value FROM equity_history ORDER BY ts ASC, id ASC")
    eq_values = [float(r["total_value"]) for r in eq_rows]

    metrics = compute_metrics(
        trades=trades,
        equity_values=eq_values,
        start_cash=snap.start_cash,
        ending_value=snap.total_value,
        ending_cash=snap.cash,
        ending_unrealized_pnl=snap.unrealized_pnl,
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Startkapital (virtuell)", fmt_money(snap.start_cash), help="Dein virtuelles Startguthaben fuer die Simulation.")
    c2.metric("Endwert", fmt_money(snap.total_value), help="Aktueller simulierter Gesamtwert (Bargeld + Position).")
    c3.metric("Gesamt-PnL", fmt_money(metrics.total_pnl), delta=f"{metrics.total_return_pct:+.2f}%",
              help="Gesamtgewinn/-verlust der Simulation (realisiert + unrealisiert). Grün = Plus, Rot = Minus.")
    c4.metric("Max Drawdown", fmt_pct(metrics.max_drawdown_pct), help="Groesster Rueckgang vom bisherigen Hoch (negativer ist schlechter).")

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Realisierter PnL", fmt_money(snap.realized_pnl), delta=fmt_money(snap.realized_pnl), help="Gewinn/Verlust aus bereits abgeschlossenen Verkäufen. Grün = Plus, Rot = Minus.")
    c6.metric("Unrealisierter PnL", fmt_money(snap.unrealized_pnl), delta=fmt_money(snap.unrealized_pnl), help="Gewinn/Verlust aus noch offener Position. Grün = Plus, Rot = Minus.")
    c7.metric("Anzahl Trades", str(metrics.trade_count), help="Wie viele simulierte Kauf/Verkauf-Ausfuehrungen stattgefunden haben.")
    c8.metric("Win Rate", fmt_pct(metrics.win_rate), help="Anteil gewinnbringender Sell-Trades (vereinfacht).")

    c9, c10, c11, c12 = st.columns(4)
    c9.metric("Gebuehren gesamt", fmt_money(snap.fees_paid), help="Summe der simulierten Gebuehren.")
    c10.metric("Exposure", fmt_pct(metrics.exposure_pct), help="Anteil des Gesamtwerts, der aktuell in der Position steckt.")
    c11.metric("Cash-Quote", fmt_pct(metrics.cash_pct), help="Anteil des Gesamtwerts, der als virtuelles Bargeld gehalten wird.")
    c12.metric("Return", fmt_pct(metrics.total_return_pct), help="Prozentuale Gesamtrendite seit Startkapital.")

    st.markdown("### Details und Einordnung")
    st.write(
        f"- Realisierte PnL aus Trades (Summe): {fmt_money(metrics.realized_pnl_from_trades)}\n"
        f"- Aktueller Modus: {state.get('bot_mode')}\n"
        f"- Ziel: {state.get('target_mode')} = {state.get('target_value') or 'kein Ziel'} ({state.get('target_action')})\n"
        f"- Mindest-Bargeldreserve: {state.get('protect_amount') or 'nicht gesetzt'} (wird vor Käufen geprüft)"
    )
    st.caption("Hinweis: Kennzahlen sind Simulationswerte und keine Garantie fuer echte Ergebnisse.")


def render_learning_section() -> None:
    st.subheader("Lernbereich (kurz und einfach)")
    st.markdown("### Sicher starten")
    st.markdown(
        "1. **Beispieldaten laden** (Sidebar links).\n"
        "2. **SMA Crossover** oder **Buy & Hold** wählen.\n"
        "3. **Sicherheits-Haken** im Tab Einstellungen setzen.\n"
        "4. Im Tab Historischer Backtest auf **Start** klicken.\n"
        "5. Danach Trade-Log, Kennzahlen und Verlauf prüfen.\n\n"
        "Tipp: Ändere immer nur 1–2 Einstellungen auf einmal, damit du den Effekt nachvollziehen kannst."
    )
    st.markdown("### Begriffe und Grenzen")
    st.markdown(
        "- **Paper-Trading:** Alles nur simuliert, kein echtes Geld.\n"
        "- **Strategie:** Regeln, wann gekauft/verkauft wird.\n"
        "- **SMA:** Gleitender Durchschnitt eines Preises über X Tage.\n"
        "- **Risikolimit:** Schutzregel, die Trades blockieren kann.\n"
        "- **Drawdown:** Zwischenzeitlicher Verlust vom Hochpunkt.\n"
        "- **Slippage/Gebühr:** Vereinfachte Kostenannahmen in der Simulation.\n"
        "- Öffentliche Kurse können fehlen oder verzögert sein; Simulationen bilden reale Ausführung nicht vollständig ab.\n"
        "- ML ist ein einfaches Lernmodell ohne Prognosegarantie. **Keine Finanzberatung.**"
    )
