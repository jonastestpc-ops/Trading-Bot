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



from src.ui_risk import render_live_risk_bar
from src.ui_sandbox import render_sandbox_panel
from src.ui_live import render_live_pilot_panel
from src.ui_release_gate import render_release_gate_panel
from src.ui_common import (
    APP_TITLE, DB_PATH, SAMPLE_PATH, SAMPLE_DIR,
    selected_symbol, get_eur_per_usdt, euro, _render_price_chart,
    init_app_state, inject_style, load_data_from_ui,
)
from src.ui_historical import (
    render_data_settings, render_bot_settings, render_status_and_start,
    render_charts, render_metrics, render_trades_and_explain, render_backtest_report, render_learning_section,
)
from src.ui_crypto import (
    _crypto_live_display_state, _plain_error_message, _live_start_available, _init_live_start_settings,
    render_crypto_live_panel, render_crypto_paper_backtest, render_crypto_radar,
)

def render_sidebar(conn) -> None:
    with st.sidebar:
        st.markdown("## Paper-Cockpit")
        st.markdown('<div style="background:#dcfce7;color:#14532d;padding:.65rem .8rem;border-radius:.7rem;font-weight:750">PAPER-MODUS - KEINE ECHTEN ORDERS</div>', unsafe_allow_html=True)
        st.caption("Nur Simulation. Keine Broker-/Wallet-Verbindung.")
        st.divider()
        st.markdown("### Bereiche")
        st.markdown(
            "- **Übersicht:** Status beider Konten\n"
            "- **Historischer Backtest (EUR):** geladene Kursdaten, Strategie-Test\n"
            "- **Krypto-Paper (USDT):** öffentlicher Live-Preisfeed, simulierte Orders\n"
            "- **Krypto-Radar:** Analyse/Scan (optional)"
        )
        st.divider()
        st.markdown("### Krypto-Konto (USDT, virtuell)")
        try:
            live_state = get_crypto_live_state(conn)
            rate = get_eur_per_usdt()
            start_label = euro(float(live_state.get("start_cash", 100)), rate)
            status = str(live_state.get("status", "bereit"))
        except Exception:
            start_label = "nicht verfügbar"
            status = "unbekannt"
        st.metric("Startkapital (Krypto)", start_label)
        st.caption(f"Status: {status}")
        st.caption("Kurse: CoinPaprika + Binance Spot (öffentlich, read-only).")
        st.divider()
        st.markdown("### Historisches Konto (EUR, virtuell)")
        h = get_state(conn)
        st.caption(f"Status: {h.get('bot_status', '-')}")
        st.caption("Getrenntes Konto für CSV/Beispiel-Backtests.")
        with st.expander("Historisches Konto verwalten", expanded=False):
            dep_amount = st.number_input("Virtuelle Einzahlung (EUR)", min_value=0.0, step=10.0, value=100.0, key="sidebar_deposit_amount")
            wd_amount = st.number_input("Virtuelle Auszahlung (EUR)", min_value=0.0, step=10.0, value=0.0, key="sidebar_withdrawal_amount")
            dc1, dc2 = st.columns(2)
            with dc1:
                if st.button("Einzahlen", width="stretch", key="sidebar_deposit"):
                    try:
                        record_deposit(conn, money(dep_amount), "deposit", "Manuelle Einzahlung (UI)")
                        conn.commit()
                        st.rerun()
                    except Exception as exc:
                        conn.rollback()
                        st.error(str(exc))
            with dc2:
                if st.button("Auszahlen", width="stretch", key="sidebar_withdrawal"):
                    try:
                        record_deposit(conn, money(wd_amount), "withdrawal", "Manuelle Auszahlung (UI)")
                        conn.commit()
                        st.rerun()
                    except Exception as exc:
                        conn.rollback()
                        st.error(str(exc))
            st.checkbox("Historisches Konto wirklich zurücksetzen", key="confirm_reset")
            if st.button("Historisches Konto zurücksetzen", width="stretch", disabled=worker_is_alive(), key="sidebar_reset"):
                if st.session_state.confirm_reset:
                    try:
                        reset_portfolio(conn)
                        conn.commit()
                        st.session_state.last_run_info = None
                        st.session_state.reset_confirmation_pending = True
                        st.rerun()
                    except Exception as exc:
                        conn.rollback()
                        st.error(f"Reset fehlgeschlagen: {exc}")
                else:
                    st.warning("Bitte zuerst die Bestätigung aktivieren.")


def render_overview(conn, eur_per_usdt: float | None) -> None:
    st.markdown("### Was ist was?")
    c1, c2, c3 = st.columns(3)
    with c1:
        with st.container(border=True):
            st.markdown("**Historischer Backtest (EUR)**")
            st.caption("Testet Strategien auf geladenen Kursdaten. Kein Live-Handel, kein Echtgeld.")
            st.caption("Konto: getrenntes virtuelles EUR-Konto.")
    with c2:
        with st.container(border=True):
            st.markdown("**Krypto-Paper (USDT)**")
            st.caption("Laufende Simulation mit öffentlichen Spot-Kursen. Nur Papier-Orders.")
            st.caption("Konto: getrenntes virtuelles USDT-Konto.")
    with c3:
        with st.container(border=True):
            st.markdown("**Krypto-Radar**")
            st.caption("Scan/Ranking und historischer Mehrcoin-Backtest zur Analyse.")
            st.caption("Keine Orders, nur Auswertung.")

    st.markdown("### Status auf einen Blick")
    h = get_state(conn)
    live = get_crypto_live_state(conn)
    live_health = _crypto_live_display_state(live)
    df = st.session_state.selected_df
    meta = st.session_state.data_meta
    snap = get_snapshot(conn, selected_symbol(), current_price=(float(df["close"].iloc[-1]) if not df.empty else None))

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Historisches Konto (EUR)", fmt_money(snap.total_value), delta=fmt_money(snap.unrealized_pnl))
    k2.metric("Historischer Status", str(h.get("bot_status", "-")))
    k3.metric("Krypto-Paper-Status", live_health["title"])
    k4.metric("Daten geladen", "Ja" if not df.empty else "Nein", help=f"Quelle: {meta.get('source','-')} | Symbol: {meta.get('symbol','-')}")

    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.markdown("**Nächster Schritt: Historischer Backtest**")
            if df.empty:
                st.warning("Noch keine Daten geladen.")
                st.caption("Gehe zu 'Historischer Backtest (EUR)' → '1. Daten laden'.")
            elif not st.session_state.get("ui_confirm_start"):
                st.info("Daten sind geladen. Sicherheitsbestätigung fehlt noch.")
                st.caption("Gehe zu 'Historischer Backtest (EUR)' → '3. Start & Kontrolle'.")
            else:
                st.success("Bereit für einen historischen Lauf (Paper).")
            st.caption(f"Letzter Datenpunkt: {meta.get('last_timestamp') or '-'}")
    with right:
        with st.container(border=True):
            st.markdown("**Nächster Schritt: Krypto-Paper**")
            if live_health["tone"] == "ok":
                st.success("Krypto-Paper läuft und Kursdaten sind aktuell.")
            elif live_health["tone"] in {"warning", "idle"}:
                st.info(live_health["title"])
            else:
                st.error(live_health["title"])
            st.caption(live_health.get("detail", ""))
            if eur_per_usdt is None:
                st.caption("EUR-Anzeige aktuell nicht verfügbar (Wechselkurs fehlt).")

    st.divider()
    st.markdown("### Empfohlener Einstieg (sicher)")
    st.markdown(
        "1. **Historischer Backtest (EUR):** Beispieldaten laden → Strategie prüfen → Sicherheits-Haken setzen → Start.\n"
        "2. Ergebnis lesen: Endwert, PnL, Drawdown, Trades.\n"
        "3. Optional: **Krypto-Radar** für Analyse, danach **Krypto-Paper** nur als Simulation."
    )
    with st.expander("Kurzanleitung / Begriffe"):
        render_learning_section()


def main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon=":chart_with_upwards_trend:", layout="wide")
    init_app_state()
    inject_style(dark=bool(st.session_state.ui_dark_mode))

    # Always rendered first: the emergency stop must remain reachable even if a
    # later data/database section fails.
    render_live_risk_bar()
    render_sandbox_panel()
    render_live_pilot_panel()

    st.markdown("<div class='live-status' style='background:#0f3d37;color:#ecfdf5;border-color:#138a72'><p class='live-status-title'>PAPER-MODUS - KEINE ECHTEN ORDERS</p><p class='live-status-detail'>Simulation/Lernmodus. Es werden keine echten Kauf- oder Verkaufsaufträge gesendet.</p></div>", unsafe_allow_html=True)

    conn = get_connection(DB_PATH)
    try:
        init_db(conn)
        init_crypto_live_db(conn)
        recover_crypto_live_db(conn, live_worker_is_alive())
        state = get_state(conn)
        if state.get("bot_status") == "Simulation aktiv" and not worker_is_alive():
            set_status(
                conn,
                "gestoppt",
                "Der App-Prozess wurde neu gestartet. Der unterbrochene Lauf wurde sicher angehalten.",
                paused=True,
                stop_requested=False,
            )
            log_event(conn, "sim_recovery", "Unterbrochener Lauf nach App-Neustart angehalten.", level="WARN")
            conn.commit()
            state = get_state(conn)
        if not st.session_state.selected_df.empty and state.get("bot_status") == "Daten fehlen":
            set_status(conn, "pausiert", "Daten geladen. Simulation bereit, aber noch nicht gestartet.", paused=True)
            conn.commit()
        if st.session_state.selected_df.empty:
            load_data_from_ui()

        render_sidebar(conn)

        try:
            eur_per_usdt = get_eur_per_usdt()
            st.caption("EUR-Anzeige: Umrechnung über öffentlichen Wechselkurs (ca., aktualisiert alle 30s). Historische/USDT-Werte werden näherungsweise umgerechnet.")
        except Exception as exc:
            eur_per_usdt = None
            st.warning(f"öffentlicher Wechselkurs nicht verfügbar; Euro-Beträge werden vorübergehend nicht angezeigt. ({exc})")

        st.markdown('<div class="hero-card"><p class="hero-title">Paper Trading Cockpit</p><p class="hero-sub">Übersichtlich getrennt: historischer Backtest, Krypto-Paper und Radar. Nur Simulation.</p></div>', unsafe_allow_html=True)
        tab_overview, tab_backtest, tab_crypto, tab_radar, tab_settings = st.tabs([
            "Übersicht",
            "Historischer Backtest (EUR)",
            "Krypto-Paper (USDT)",
            "Krypto-Radar",
            "Einstellungen",
        ])

        with tab_overview:
            render_overview(conn, eur_per_usdt)

        with tab_backtest:
            st.caption("Getrennt vom Krypto-Bereich. Dieses Konto und diese Ergebnisse sind in EUR/virtuell.")
            step_data, step_strategy, step_run = st.tabs(["1. Daten laden", "2. Strategie & Risiko", "3. Start & Kontrolle"])
            with step_data:
                render_data_settings()
                _render_price_chart("Geladene Kursdaten (Vorschau)", key="backtest_data_preview")
            with step_strategy:
                render_bot_settings()
                with st.expander("Einstellungen kurz erklärt"):
                    st.markdown(
                        "- **Strategie:** Regel für Kauf/Verkauf-Signale.\n"
                        "- **Risikolimits:** begrenzen Verlust/Ordergröße/Trade-Häufigkeit.\n"
                        "- **Gebühren/Slippage:** einfache Kostenannahme der Simulation.\n"
                        "- **Ziel:** wann neue Käufe gestoppt oder Positionen verwaltet werden."
                    )
            with step_run:
                render_status_and_start(conn)
                st.divider()
                render_backtest_report(conn)
                st.divider()
                render_release_gate_panel(conn)
                st.divider()
                with st.expander("Charts (Kurs & Portfolio)", expanded=True):
                    render_charts(conn)
                with st.expander("Kennzahlen (Details)", expanded=False):
                    render_metrics(conn)
                with st.expander("Trades & Ereignisse", expanded=False):
                    render_trades_and_explain(conn)

        with tab_crypto:
            st.caption("Separates virtuelles USDT-Konto. öffentliche Marktdaten, keine echten Orders.")
            sub_live, sub_history = st.tabs(["Live-Ansicht", "Trades & Verlauf"])
            with sub_live:
                render_crypto_live_panel("home", detailed=False, eur_per_usdt=eur_per_usdt)
            with sub_history:
                render_crypto_live_panel("history", detailed=True, eur_per_usdt=eur_per_usdt)

        with tab_radar:
            st.caption("Analyse- und Backtest-Werkzeuge. Nicht nötig für den Live-Paper-Betrieb.")
            render_crypto_radar(conn, eur_per_usdt)

        with tab_settings:
            st.toggle("Dunkles Design", key="ui_dark_mode")
            cset1, cset2 = st.columns(2)
            with cset1:
                st.toggle("Trendfärbung in Charts (rot/grün)", key="ui_trend_coloring", help="Optional. Standard ist eine ruhige Linie für bessere Lesbarkeit.")
            with cset2:
                st.toggle("Kompakte Tabellen", key="ui_table_compact", help="Zeigt weniger Spalten. Für Details ausschalten.")
            st.caption("Änderungen an Live-Parametern gelten beim nächsten Start/Neustart des Live-Paper-Bots (wie im Bot-Status angezeigt).")
            live_state = get_crypto_live_state(conn)
            _init_live_start_settings(live_state, eur_per_usdt)
            with st.expander("Krypto-Paper: Startparameter", expanded=True):
                cfg1, cfg2, cfg3 = st.columns(3)
                with cfg1:
                    st.selectbox("Coin-Universum", [20, 50, 100], key="live_top_limit", disabled=live_worker_is_alive())
                with cfg2:
                    st.selectbox("Mindestvolumen", [1, 5, 10], format_func=lambda value: f"{value} Mio. EUR (ca.)", key="live_min_volume_m", disabled=live_worker_is_alive())
                with cfg3:
                    st.selectbox("Kursabfrage", [15, 30, 60], format_func=lambda value: f"alle {value} Sekunden", key="live_poll_seconds", disabled=live_worker_is_alive())
                st.caption("Standardwerte sind ok für den Einstieg. Diese Optionen sind optional.")
            with st.expander("Krypto-Paper: Konto zurücksetzen"):
                if eur_per_usdt is None:
                    st.warning("EUR/USDT-Kurs nicht erreichbar; Reset derzeit nicht möglich.")
                reset_cash = st.number_input("Neues Startkapital (EUR, wird in USDT umgerechnet)", min_value=20.0, max_value=90_000.0,
                    value=float(live_state.get("start_cash", 100.0)) * (eur_per_usdt or 1.0), step=10.0, key="settings_live_reset_cash")
                confirm_live_reset = st.checkbox("Alle Krypto-Paper-Positionen und den Verlauf löschen", key="settings_live_reset_confirm")
                reset_status = live_state.get("status")
                if st.button("Krypto-Paper-Konto zurücksetzen", disabled=not confirm_live_reset or eur_per_usdt is None or live_worker_is_alive() or reset_status not in {"bereit", "gestoppt"}, key="settings_live_reset"):
                    try:
                        reset_crypto_live_paper(conn, float(reset_cash) / eur_per_usdt)
                        conn.commit()
                        st.rerun()
                    except Exception as exc:
                        conn.rollback()
                        st.error(_plain_error_message(str(exc)))
            with st.expander("Historisches Konto: Ein-/Auszahlung & Reset"):
                st.caption("Das historische EUR-Konto ist getrennt vom Krypto-USDT-Konto.")
                dep_amount = st.number_input("Virtuelle Einzahlung (EUR)", min_value=0.0, step=10.0, value=100.0, key="settings_deposit_amount")
                wd_amount = st.number_input("Virtuelle Auszahlung (EUR)", min_value=0.0, step=10.0, value=0.0, key="settings_withdrawal_amount")
                dc1, dc2 = st.columns(2)
                with dc1:
                    if st.button("Einzahlen", width="stretch", key="settings_deposit"):
                        try:
                            record_deposit(conn, money(dep_amount), "deposit", "Manuelle Einzahlung (UI)")
                            conn.commit()
                            st.rerun()
                        except Exception as exc:
                            conn.rollback()
                            st.error(str(exc))
                with dc2:
                    if st.button("Auszahlen", width="stretch", key="settings_withdrawal"):
                        try:
                            record_deposit(conn, money(wd_amount), "withdrawal", "Manuelle Auszahlung (UI)")
                            conn.commit()
                            st.rerun()
                        except Exception as exc:
                            conn.rollback()
                            st.error(str(exc))
                st.checkbox("Historisches Konto wirklich zurücksetzen", key="confirm_reset_settings")
                if st.button("Historisches Konto zurücksetzen", width="stretch", disabled=worker_is_alive(), key="settings_historical_reset"):
                    if st.session_state.confirm_reset_settings:
                        try:
                            reset_portfolio(conn)
                            conn.commit()
                            st.session_state.last_run_info = None
                            st.session_state.reset_confirmation_pending = True
                            st.rerun()
                        except Exception as exc:
                            conn.rollback()
                            st.error(f"Reset fehlgeschlagen: {exc}")
                    else:
                        st.warning("Bitte zuerst die Bestätigung aktivieren.")

        conn.commit()
    except Exception as exc:
        conn.rollback()
        st.error("Das Dashboard konnte diesen Bereich nicht anzeigen. Der Paper-Kontostand bleibt erhalten.")
        with st.expander("Technische Details"):
            st.code(str(exc))
        try:
            log_event(conn, "ui_error", f"UI-Fehler: {exc}")
            conn.commit()
        except Exception:
            pass
    finally:
        conn.close()


if __name__ == "__main__":
    main()
