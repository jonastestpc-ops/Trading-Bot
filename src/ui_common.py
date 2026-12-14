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

import os
APP_TITLE = "Paper Trading Dashboard (Simulation)"
DB_PATH = Path(os.environ.get("PAPER_TRADING_DB_PATH", str(ROOT / "data" / "paper_trading.db")))
SAMPLE_PATH = ROOT / "data" / "sample_prices.csv"
SAMPLE_DIR = ROOT / "data" / "samples"



def selected_symbol() -> str:
    if st.session_state.get("ui_source_mode") == "Beispieldatei":
        return st.session_state.get("ui_sample_market", "BTC-USD")
    return (st.session_state.get("ui_symbol") or "SAMPLE").strip() or "SAMPLE"


def get_eur_per_usdt() -> float:
    """Use Binance's public EURUSDT market to value the USDT paper ledger in EUR."""
    quote = fetch_spot_prices(["EURUSDT"]).get("EURUSDT", {}).get("price")
    if quote is None or float(quote) <= 0:
        raise RuntimeError("Öffentlicher EUR/USDT-Wechselkurs ist nicht verfügbar.")
    return 1.0 / float(quote)


def euro(value: float, eur_per_usdt: float, *, decimals: int = 2) -> str:
    amount = float(value) * float(eur_per_usdt)
    formatted = f"{amount:,.{decimals}f}".replace(",", "§").replace(".", ",").replace("§", ".")
    return f"{formatted} €"


def _add_directional_curve(fig, x_values, y_values, name: str) -> None:
    """Color every rising segment green and every falling segment red."""
    # Default: single calm line. Optional trend coloring can be enabled in settings.
    if not st.session_state.get("ui_trend_coloring", False):
        fig.add_trace(go.Scatter(x=x_values, y=y_values, mode="lines", name=name,
                                 line={"color": "#2563eb", "width": 2.5}, connectgaps=True))
        return
    up_x, up_y, down_x, down_y = [], [], [], []
    for i in range(1, len(y_values)):
        rising = float(y_values[i]) >= float(y_values[i - 1])
        xs, ys = (up_x, up_y) if rising else (down_x, down_y)
        xs.extend([x_values[i - 1], x_values[i], None])
        ys.extend([y_values[i - 1], y_values[i], None])
    if up_x:
        fig.add_trace(go.Scatter(x=up_x, y=up_y, mode="lines", name=f"{name} (steigend)",
                                 line={"color": "#16a34a", "width": 2.5}, connectgaps=False))
    if down_x:
        fig.add_trace(go.Scatter(x=down_x, y=down_y, mode="lines", name=f"{name} (fallend)",
                                 line={"color": "#dc2626", "width": 2.5}, connectgaps=False))


def _render_price_chart(title: str, *, key: str) -> None:
    """Show the selected dataset with a direction-colored price curve and SMAs."""
    frame = st.session_state.get("selected_df", pd.DataFrame())
    st.markdown(f"### {title}")
    if frame is None or frame.empty or not {"timestamp", "close"}.issubset(frame.columns):
        st.info("Lade Kursdaten in der Sidebar, damit hier ein Verlauf erscheint.")
        return
    close = pd.to_numeric(frame["close"], errors="coerce")
    valid = close.notna()
    chart = frame.loc[valid, ["timestamp"]].copy()
    chart["close"] = close.loc[valid]
    if chart.empty:
        st.info("Für diese Daten ist keine Kurskurve verfügbar.")
        return
    fig = go.Figure()
    _add_directional_curve(fig, chart["timestamp"].tolist(), chart["close"].tolist(), "Kurs")
    for window, line_color in ((int(st.session_state.get("ui_short_window", 10)), "#2563eb"),
                               (int(st.session_state.get("ui_long_window", 30)), "#f59e0b")):
        window = max(2, min(window, len(chart)))
        if len(chart) >= window:
            fig.add_trace(go.Scatter(x=chart["timestamp"], y=chart["close"].rolling(window).mean(),
                                     mode="lines", name=f"SMA {window}", line={"color": line_color, "width": 1.5}))
    fig.update_layout(height=300, margin=dict(l=8, r=8, t=16, b=8), xaxis_title="Zeit",
                      yaxis_title="Kurs (€)", legend=dict(orientation="h", y=1.08),
                      uirevision=key, hovermode="x unified")
    st.plotly_chart(fig, width="stretch", key=key)


def _render_equity_curve(frame: pd.DataFrame, *, x: str, y: str, title: str, key: str) -> None:
    st.markdown(f"### {title}")
    if frame is None or frame.empty or x not in frame or y not in frame:
        st.info("Noch kein Portfolioverlauf vorhanden. Er erscheint nach den ersten Simulationsdaten.")
        return
    values = pd.to_numeric(frame[y], errors="coerce").dropna()
    if values.empty:
        st.info("Für diesen Lauf ist keine Wertkurve verfügbar.")
        return
    fig = go.Figure()
    start_value = st.session_state.get("crypto_chart_start_value")
    if start_value is not None:
        fig.add_hline(y=float(start_value), line_dash="dash", line_color="#64748b",
                      annotation_text="Startkapital", annotation_position="top left")
    _add_directional_curve(fig, frame.loc[values.index, x].tolist(), values.tolist(), "Kontowert")
    if len(values) == 1:
        fig.add_trace(go.Scatter(x=frame.loc[values.index, x], y=values, mode="markers",
                                 marker={"color": "#247bb4", "size": 9}, name="Letzter Kontowert"))
    fig.update_layout(height=300, margin=dict(l=8, r=8, t=16, b=8), xaxis_title="Zeit",
                      yaxis_title="Kontowert (€)", hovermode="x unified", uirevision=key)
    st.plotly_chart(fig, width="stretch", key=key)


def init_app_state() -> None:
    defaults = {
        "selected_df": pd.DataFrame(),
        "data_meta": {
            "source": "Keine Daten geladen",
            "symbol": "SAMPLE",
            "status": "missing",
            "message": "Bitte zuerst Beispieldaten laden oder eine CSV hochladen.",
            "last_timestamp": None,
        },
        "last_run_info": None,
        "confirm_reset": False,
        "ui_dark_mode": False,
        "ui_symbol": "SAMPLE",
        "ui_source_mode": "Beispieldatei",
        "ui_sample_market": "BTC-USD",
        "ui_data_currency": "USD",
        "ui_public_symbol": "aapl.us",
        "ui_public_days": 365,
        "ui_max_data_age": 60 * 24 * 3,
        "ui_strategy": "sma_crossover",
        "ui_mode": "Historischer Paper-Backtest",
        "ui_start_index": 0,
        "ui_short_window": 10,
        "ui_long_window": 30,
        "ui_max_position_pct": 0.50,
        "ui_max_order_value": 500.0,
        "ui_daily_loss_limit": 100.0,
        "ui_total_loss_limit": 300.0,
        "ui_max_trades_per_day": 10,
        "ui_min_minutes_between_trades": 0,
        "ui_fee_pct": 0.10,
        "ui_slippage_pct": 0.05,
        "ui_execution_price": "next_open",
        "ui_target_mode": "portfolio_value",
        "ui_target_value": 0.0,
        "ui_target_action": "pause_new_buys",
        "ui_protect_amount": 0.0,
        "ui_ml_buy": 0.55,
        "ui_ml_sell": 0.45,
        "ui_confirm_start": False,
        "ui_confirm_sell_all": False,
        "ui_trend_coloring": False,
        "ui_table_compact": True,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
    # Widget-backed keys can only be changed before their widget is created.
    # Reset success schedules the checkbox clear for the next rerun here.
    if st.session_state.pop("reset_confirmation_pending", False):
        st.session_state["confirm_reset"] = False


def inject_style(dark: bool = False) -> None:
    if dark:
        bg, bg2, panel, panel2, border, text, muted = "#0c1424", "#14233a", "#182942", "#102038", "#2a4260", "#eff6ff", "#b8c9df"
    else:
        bg, bg2, panel, panel2, border, text, muted = "#edf3fa", "#e4edf7", "#ffffff", "#e3edf8", "#c5d3e2", "#14243a", "#5b6d84"

    st.markdown(
        f"""
<style>
  html, body, [class*="css"] {{ font-family: "Aptos", "Segoe UI Variable", "Inter", system-ui, sans-serif; }}
  .stApp {{ background: radial-gradient(ellipse at 12% 0%, #d8eaff 0%, transparent 35%), linear-gradient(145deg, {bg} 0%, {bg2} 100%); color: {text}; }}
  .block-container {{ padding-top: 1rem; padding-bottom: 2.5rem; max-width: 1540px; }}
  [data-testid="stMetric"] {{ background: linear-gradient(145deg, {panel} 10%, {panel2} 130%); border: 1px solid {border}; border-top: 3px solid #4086cb; border-radius: 16px; padding: 14px 16px; box-shadow: 0 5px 18px rgba(27,54,87,.07); }}
  [data-testid="stSidebar"] {{ background: linear-gradient(180deg, #10243d 0%, #172f4d 60%, #1b3859 100%); border-right: 1px solid #284665; }}
  [data-testid="stSidebar"] * {{ color: #eaf3ff; }}
  [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{ color: #c7d8eb !important; font-size: .9rem !important; line-height: 1.5 !important; }}
  [data-testid="stSidebar"] [data-testid="stMetric"] * {{ color: #14243a !important; }}
  [data-testid="stSidebar"] [data-testid="stAlert"] * {{ color: #14532d !important; }}
  [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p {{ color: #d5e4f4 !important; line-height: 1.5; }}
  [data-testid="stSidebar"] label, [data-testid="stSidebar"] [data-testid="stWidgetLabel"] {{ color: #f1f6fc !important; font-weight: 600; }}
  [data-testid="stSidebar"] input, [data-testid="stSidebar"] [data-baseweb="select"] > div {{ color: #17283e; background-color: #f7fbff; }}
  [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] h2 {{ color: #9bd6ff; font-size: 1.08rem; letter-spacing: .02em; border-bottom: 1px solid #395978; padding-bottom: .35rem; }}
  [data-testid="stSidebar"] hr {{ border-color: #395978; }}
  [data-testid="stSidebarCollapsedControl"] {{ background: #153655; border: 1px solid #3986b7; border-radius: 0 12px 12px 0; min-height: 3.2rem; }}
  [data-testid="stSidebarCollapsedControl"] svg {{ fill: #b7e5ff; }}
  .hero-card {{ background: linear-gradient(115deg, #102a48 0%, #17456c 55%, #176b76 100%); border: 1px solid #316789; border-radius: 22px; padding: 23px 26px; margin-bottom: 1.1rem; box-shadow: 0 10px 28px rgba(19,54,86,.18); }}
  .hero-title {{ font-size: 2.05rem; font-weight: 780; color: #ffffff; margin: 0; line-height: 1.1; letter-spacing: -.025em; }}
  .hero-sub {{ color: #d3eaff; margin-top: 0.5rem; font-size: 1rem; }}
  [data-baseweb="tab-list"], [role="tablist"] {{ gap: .55rem !important; background: {panel2} !important; border: 1px solid {border} !important; border-radius: 18px !important; padding: .5rem !important; margin-bottom: 1.2rem !important; box-shadow: 0 5px 14px rgba(29,60,92,.08); }}
  [data-baseweb="tab"], [role="tab"] {{ min-height: 3.35rem !important; padding: .8rem 1.15rem !important; font-size: 1rem !important; font-weight: 680 !important; border-radius: 12px !important; color: #35506c !important; border: 0 !important; }}
  [data-baseweb="tab"][aria-selected="true"], [role="tab"][aria-selected="true"] {{ color: #ffffff !important; background: linear-gradient(135deg, #176b76, #247bb4) !important; box-shadow: 0 4px 11px rgba(28,92,128,.25) !important; }}
  [data-baseweb="tab"]:hover, [role="tab"]:hover {{ color: #0e6079 !important; background-color: #c9dff0 !important; }}
  [data-baseweb="tab"][aria-selected="true"]:hover, [role="tab"][aria-selected="true"]:hover {{ color: #ffffff !important; background: linear-gradient(135deg, #176b76, #247bb4) !important; }}
  .status-pill {{ display:inline-block; padding:6px 12px; border-radius:999px; font-size:0.85rem; font-weight:600; border:1px solid {border}; }}
  .live-status {{ border-radius: 18px; padding: 18px 22px; margin: .25rem 0 1rem; border: 1px solid; }}
  .bot-status {{ position: sticky; top: .25rem; z-index: 90; }}
  .source-badge {{ display:inline-block; padding:.25rem .65rem; margin-right:.45rem; border-radius:999px; font-size:.78rem; font-weight:750; letter-spacing:.03em; }}
  .live-status-title {{ font-size: 1.35rem; font-weight: 780; margin: 0; }}
  .live-status-detail {{ margin: .35rem 0 0; opacity: .9; font-size: .97rem; }}
  .small-note {{ color: {muted}; font-size: 0.9rem; }}
  .step-card {{ background: {panel}; border: 1px solid {border}; border-radius: 14px; padding: 12px 14px; min-height: 90px; }}
  .step-title {{ font-weight: 700; color: {text}; margin-bottom: 4px; }}
  .step-text {{ color: {muted}; font-size: 0.9rem; line-height: 1.35; }}
  [data-testid="stCaptionContainer"] p {{ color: {muted} !important; }}
  .stButton > button {{ border-radius: 12px; min-height: 2.9rem; font-weight: 650; border: 1px solid #9db8d1; background: linear-gradient(180deg, #ffffff, #eaf3fb); color: #173a59; }}
  .stButton > button[kind="primary"] {{ background: linear-gradient(135deg, #137b72, #247bb4); color: #ffffff; border: 0; }}
  [data-testid="stDataFrame"] {{ border: 1px solid {border}; border-radius: 14px; overflow: hidden; }}
  [data-testid="stPlotlyChart"] {{ background: {panel}; border: 1px solid {border}; border-radius: 16px; padding: .35rem; box-shadow: 0 5px 18px rgba(27,54,87,.06); }}
</style>
        """,
        unsafe_allow_html=True,
    )


def status_pill(status: str) -> str:
    colors = {
        "Simulation aktiv": ("#e8f7ee", "#1f7a45", "#bfe7cd"),
        "pausiert": ("#f5f5f7", "#6e6e73", "#d2d2d7"),
        "gestoppt": ("#f5f5f7", "#6e6e73", "#d2d2d7"),
        "Fehler": ("#fff0f0", "#a12622", "#f4c7c3"),
        "Ziel erreicht": ("#eef5ff", "#0a5bd3", "#cfe2ff"),
        "Daten fehlen": ("#fff4e5", "#b35a00", "#ffd9a8"),
    }
    bg, fg, border = colors.get(status, ("#f5f5f7", "#6e6e73", "#d2d2d7"))
    return f'<span class="status-pill" style="background:{bg};color:{fg};border-color:{border};">{escape(status)}</span>'


def load_selected_sample():
    symbol = st.session_state.get("ui_sample_market", "BTC-USD")
    _label, filename = SAMPLE_MARKETS[symbol]
    sample_path = SAMPLE_DIR / filename
    if not sample_path.exists() and symbol == "BTC-USD":
        sample_path = SAMPLE_PATH
        symbol = "SAMPLE"
    return load_sample_source(sample_path, symbol=symbol)


def load_data_from_ui() -> None:
    mode = st.session_state.ui_source_mode
    symbol = selected_symbol()
    if mode == "Beispieldatei":
        res = load_selected_sample()
        symbol = res.symbol
    elif mode == "CSV-Upload":
        up = st.session_state.get("ui_csv_upload")
        if up is None:
            st.warning("Bitte zuerst eine CSV-Datei auswaehlen.")
            return
        res = load_csv_source(up, symbol=symbol)
    else:
        pub = (st.session_state.get("ui_public_symbol") or "aapl.us").strip()
        days = int(st.session_state.get("ui_public_days", 365))
        res = load_public_source(pub, days=days)
        # keep display symbol consistent
        res.symbol = symbol or getattr(res, "symbol", pub.upper())

    # The historical dashboard ledger is denominated in EUR. Normalize the
    # loaded OHLC prices before simulation when the source is USD/USDT quoted.
    source_currency = st.session_state.get("ui_data_currency", "USD")
    if source_currency in {"USD", "USDT"}:
        try:
            fx = get_eur_per_usdt()
            for column in ("open", "high", "low", "close"):
                if column in res.df:
                    res.df[column] = pd.to_numeric(res.df[column], errors="coerce") * fx
        except Exception as exc:
            st.error(f"Kurse konnten nicht sicher in Euro umgerechnet werden: {exc}")
            return
    res.message = f"{res.message} Kurswerte intern in Euro. Ausgangsnotierung: {source_currency}; Umrechnung näherungsweise mit aktuellem Wechselkurs."

    st.session_state.selected_df = res.df
    st.session_state.data_meta = {
        "source": res.source_label,
        "symbol": getattr(res, "symbol", symbol),
        "status": res.status,
        "message": res.message,
        "last_timestamp": res.last_timestamp,
    }
