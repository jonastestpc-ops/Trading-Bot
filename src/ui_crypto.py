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



from .ui_common import DB_PATH, euro, _add_directional_curve, _render_equity_curve

def _crypto_live_display_state(state: dict, now: datetime | None = None) -> dict:
    """Present lifecycle and market-data health as one honest dashboard state."""
    now = now or datetime.now(timezone.utc)
    status = state.get("status", "bereit")
    reason = str(state.get("status_reason") or "")
    last = state.get("last_price_update_utc")
    age = None
    if last:
        try:
            last_dt = pd.Timestamp(last).to_pydatetime()
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            age = max(0, int((now - last_dt).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            age = None
    stale_after = max(180, int(state.get("poll_seconds") or 30) * 3)
    data_error = any(token in reason.lower() for token in (
        "kursabruf fehlgeschlagen", "kurs fehlt für", "marktdaten nicht erreichbar", "keine öffentlichen spot-kurse",
    ))
    if status == "kill_switch":
        return {"tone": "error", "title": "Sicherheitsstopp aktiv – keine neuen Käufe", "detail": reason or state.get("kill_reason") or "Risikogrenze ausgelöst.", "age": age, "fresh": False}
    if status in {"bereit", "gestoppt"}:
        title = "Gestoppt" if status == "gestoppt" else "Bereit – noch nicht gestartet"
        return {"tone": "idle", "title": title, "detail": reason or "Der Paper-Bot ist inaktiv.", "age": age, "fresh": False}
    if status == "pausiert":
        return {"tone": "warning", "title": "Pausiert", "detail": "Keine neuen simulierten Orders. Positionen bleiben erhalten.", "age": age, "fresh": age is not None and age <= stale_after}
    if status == "stoppt":
        return {"tone": "warning", "title": "Stopp wird ausgeführt", "detail": "Der laufende Datenabruf wird beendet.", "age": age, "fresh": False}
    if data_error:
        return {"tone": "error", "title": "Fehler – Bot handelt nicht", "detail": reason, "age": age, "fresh": False}
    if age is None:
        return {"tone": "warning", "title": "Verbinde Kursdaten …", "detail": reason or "Der Bot wartet auf den ersten erfolgreichen Abruf. Bis dahin gibt es keine Orders.", "age": age, "fresh": False}
    if age > stale_after:
        return {"tone": "error", "title": "Kursdaten veraltet – Bot handelt nicht", "detail": f"Letzter erfolgreicher Abruf vor {age} Sekunden. Neue Orders sind ausgesetzt.", "age": age, "fresh": False}
    return {"tone": "ok", "title": f"Läuft – letzte Daten vor {age} Sekunden", "detail": reason or "Kurse werden geprüft und das virtuelle Portfolio aktualisiert.", "age": age, "fresh": True}


def _plain_error_message(message: str) -> str:
    lower = message.lower()
    if "größenlimit" in lower:
        return "Die Datenquelle hat zu viele Marktdaten auf einmal gesendet. Starte erneut; die Abfrage wurde inzwischen auf ausgewählte Coins begrenzt."
    if "429" in lower or "rate limit" in lower:
        return "Die Kursquelle bremst zu viele Anfragen. Warte kurz; der Bot versucht es automatisch erneut."
    if any(token in lower for token in ("timed out", "timeout", "urlopen error", "name or service", "connection")):
        return "Die Kursquelle ist gerade nicht erreichbar. Prüfe deine Internetverbindung; der Bot versucht es automatisch erneut."
    if "kurs fehlt für offene position" in lower:
        return "Für mindestens eine gehaltene Position fehlt ein aktueller Kurs. Neue Käufe bleiben ausgesetzt, bis alle nötigen Kurse eintreffen."
    return "Kursdaten konnten nicht vollständig aktualisiert werden. Prüfe die Internetverbindung und die Datenquelle; der Bot versucht es erneut."


def _live_source_badge(health: dict) -> str:
    if health.get("fresh"):
        label, bg, fg = "LIVE · AKTUELL", "#dcfce7", "#166534"
    elif health.get("tone") == "error":
        label, bg, fg = "LIVE-QUELLE · FEHLER", "#fee2e2", "#991b1b"
    else:
        label, bg, fg = "LIVE-QUELLE · NICHT AKTUELL", "#fef3c7", "#854d0e"
    return f'<span class="source-badge" style="background:{bg};color:{fg}">{label}</span>'


def _live_start_available(status: str, worker_active: bool) -> bool:
    """The single start action can launch or resume the complete paper flow."""
    return status == "pausiert" or (not worker_active and status in {"bereit", "gestoppt"})


def _init_live_start_settings(state: dict, eur_per_usdt: float | None) -> None:
    universe = int(state.get("top_limit") or 50)
    if universe not in {20, 50, 100}:
        universe = 50
    st.session_state.setdefault("live_top_limit", universe)
    volume_usd = float(state.get("min_volume_usd") or 1_000_000.0)
    volume_eur_m = volume_usd * (eur_per_usdt or 1.0) / 1_000_000.0
    st.session_state.setdefault("live_min_volume_m", min([1, 5, 10], key=lambda value: abs(value - volume_eur_m)))
    interval = int(state.get("poll_seconds") or 30)
    st.session_state.setdefault("live_poll_seconds", min([15, 30, 60], key=lambda value: abs(value - interval)))


def render_crypto_live_panel(panel_id: str = "home", *, detailed: bool = False, eur_per_usdt: float | None = None) -> None:
    """Auto-refreshing overview/history for the separate virtual crypto account."""
    conn = get_connection(DB_PATH)
    try:
        init_crypto_live_db(conn)
        recover_crypto_live_db(conn, live_worker_is_alive())
        state = get_crypto_live_state(conn)
        positions = list_crypto_live_positions(conn)
        trades = list_crypto_live_trades(conn, limit=100 if detailed else 8)
        events = list_crypto_live_events(conn, limit=30)
        equity_history = list_crypto_live_equity(conn)
        health = _crypto_live_display_state(state)
        tone_colors = {
            "ok": ("#dcfce7", "#166534", "#86efac", "🟢"),
            "warning": ("#fef3c7", "#854d0e", "#fcd34d", "🟡"),
            "error": ("#fee2e2", "#991b1b", "#fca5a5", "🔴"),
            "idle": ("#e2e8f0", "#334155", "#cbd5e1", "⚪"),
        }
        bg, fg, border, icon = tone_colors[health["tone"]]
        if detailed:
            detail_text = _plain_error_message(health["detail"]) if health["tone"] == "error" else health["detail"]
            st.markdown(f'<div class="live-status bot-status" style="background:{bg};color:{fg};border-color:{border}"><p class="live-status-title">{icon} {escape(health["title"])}</p><p class="live-status-detail">{escape(detail_text)}</p></div>', unsafe_allow_html=True)
            st.markdown(f'{_live_source_badge(health)} CoinPaprika-Marktrang + Binance-Spotkurse · Status alle 5 Sekunden', unsafe_allow_html=True)
            st.markdown("## Trades & Verlauf")
            st.caption("Paper-Konto · Live-Kurse werden alle 5 Sekunden angezeigt")
        else:
            st.markdown(f'<div class="live-status bot-status" style="background:{bg};color:{fg};border-color:{border}"><p class="live-status-title">{icon} {escape(health["title"])}</p><p class="live-status-detail">{escape(_plain_error_message(health["detail"]) if health["tone"] == "error" else health["detail"])}</p></div>', unsafe_allow_html=True)
            last_ok = state.get("last_price_update_utc")
            if last_ok:
                try:
                    last_label = pd.Timestamp(last_ok).to_pydatetime().astimezone().strftime("%d.%m.%Y %H:%M:%S")
                except Exception:
                    last_label = str(last_ok)
            else:
                last_label = "Noch kein erfolgreicher Abruf"
            st.markdown(f'{_live_source_badge(health)} CoinPaprika-Marktrang + Binance-Spotkurse · Letzter erfolgreicher Abruf: {escape(last_label)} · Aktualisierung alle 5 Sekunden', unsafe_allow_html=True)
            if state.get("status") == "läuft":
                checklist = st.columns(3)
                checklist[0].markdown(f"{'✅' if health['fresh'] else '❌'} Kursdaten {'verbunden' if health['fresh'] else 'nicht aktuell'}")
                checklist[1].markdown(f"{'✅' if bool(state.get('last_scan_utc')) and health['fresh'] else '⏳'} Analyse {'läuft' if health['fresh'] else 'wartet auf aktuelle Daten'}")
                checklist[2].markdown(f"{'✅' if health['fresh'] else '❌'} Paper-Bot {'aktiv' if health['fresh'] else 'Orders ausgesetzt'}")
            _render_crypto_live_controls(conn, state, panel_id, eur_per_usdt)

            cash = float(state.get("cash", 0))
            invested = sum(float(p["quantity"]) * float(p["last_price"]) for p in positions)
            equity = cash + invested
            start_cash = float(state.get("start_cash", 100))
            start_eur = start_cash * eur_per_usdt if eur_per_usdt is not None else None
            equity_eur = equity * eur_per_usdt if eur_per_usdt is not None else None
            pnl_quote = equity - start_cash
            today_pnl_quote = equity - float(state.get("day_start_equity", equity)) if state.get("active_day_utc") == datetime.now(timezone.utc).date().isoformat() else 0.0
            if eur_per_usdt is None:
                st.warning("Der öffentliche EUR/USDT-Kurs fehlt. Geldwerte werden erst nach erfolgreicher Umrechnung angezeigt.")
            p1, p2, p3, p4, p5, p6 = st.columns(6)
            p1.metric("Kontowert", euro(equity, eur_per_usdt) if eur_per_usdt else "— €", help="Verfügbares Guthaben plus aktueller Wert offener virtueller Positionen.")
            p2.metric("Seit Start", euro(pnl_quote, eur_per_usdt) if eur_per_usdt else "— €", delta=f"{'↗' if pnl_quote >= 0 else '↘'} {pnl_quote / start_cash * 100:+.2f}%" if start_cash else None)
            p3.metric("Heute", euro(today_pnl_quote, eur_per_usdt) if eur_per_usdt else "— €", delta=f"{today_pnl_quote / float(state.get('day_start_equity') or 1) * 100:+.2f}%")
            p4.metric("Verfügbar", euro(cash, eur_per_usdt) if eur_per_usdt else "— €")
            p5.metric("Investiert", euro(invested, eur_per_usdt) if eur_per_usdt else "— €")
            p6.metric("Gebühren", euro(float(state.get("fees_paid", 0)), eur_per_usdt) if eur_per_usdt else "— €")
            if start_eur is not None:
                no_simulated_activity = not trades and float(state.get("fees_paid", 0)) == 0 and float(state.get("realized_pnl", 0)) == 0
                if no_simulated_activity:
                    st.caption(f"Startkapital: {euro(start_cash, eur_per_usdt)} · Das Konto enthält {start_cash:.2f} USDT. Der Eurobetrag ändert sich mit dem Wechselkurs; bisher gab es keine Trades oder Gebühren.")
                else:
                    st.caption(f"Startkapital: {euro(start_cash, eur_per_usdt)} · Basis sind {start_cash:.2f} USDT, zum aktuellen EUR/USDT-Kurs umgerechnet. Seit-Start-Gewinn/Verlust berücksichtigt die simulierten Trades und Gebühren.")

            display_equity = equity_history.copy()
            if eur_per_usdt is not None:
                now_iso = datetime.now(timezone.utc).isoformat()
                if display_equity.empty:
                    initial_ts = state.get("started_at_utc") or now_iso
                    display_equity = pd.DataFrame([
                        {"timestamp_utc": initial_ts, "equity_eur": start_cash * eur_per_usdt},
                        {"timestamp_utc": now_iso, "equity_eur": equity * eur_per_usdt},
                    ])
                else:
                    display_equity["equity_eur"] = display_equity["equity_quote"] * eur_per_usdt
                    display_equity = pd.concat([display_equity, pd.DataFrame([{"timestamp_utc": now_iso, "equity_eur": equity * eur_per_usdt}])], ignore_index=True)
            st.session_state.crypto_chart_start_value = start_eur
            _render_equity_curve(display_equity, x="timestamp_utc", y="equity_eur", title="Kontowert in €", key=f"{panel_id}_equity_curve")

            st.markdown("### Was macht der Bot gerade?")
            if state.get("status_reason"):
                activity_ts = state.get("last_scan_utc") or state.get("updated_at_utc")
                try:
                    activity_time = pd.Timestamp(activity_ts).to_pydatetime().astimezone().strftime("%H:%M:%S") if activity_ts else "—"
                except Exception:
                    activity_time = "—"
                st.markdown(f"**{activity_time}** · {_plain_error_message(state['status_reason']) if health['tone'] == 'error' else escape(str(state['status_reason']))}")
            if positions:
                st.markdown("### Offene Positionen")
                _render_crypto_live_positions(positions, eur_per_usdt)
            if trades:
                st.markdown("### Letzte Trades")
                _render_crypto_live_trades(trades, compact=True, eur_per_usdt=eur_per_usdt)
            st.info("Paper-Modus: keine echten Orders. Es werden ausschließlich öffentliche Kursdaten gelesen.")
        if detailed:
            start_cash = float(state.get("start_cash", 100.0))
            cash = float(state.get("cash", 0.0))
            invested = sum(float(p["quantity"]) * float(p["last_price"]) for p in positions)
            equity = cash + invested
            display_equity = equity_history.copy()
            if eur_per_usdt is not None:
                now_iso = datetime.now(timezone.utc).isoformat()
                if display_equity.empty:
                    display_equity = pd.DataFrame([
                        {"timestamp_utc": state.get("started_at_utc") or now_iso, "equity_eur": start_cash * eur_per_usdt},
                        {"timestamp_utc": now_iso, "equity_eur": equity * eur_per_usdt},
                    ])
                else:
                    display_equity["equity_eur"] = display_equity["equity_quote"] * eur_per_usdt
                    display_equity = pd.concat([display_equity, pd.DataFrame([{"timestamp_utc": now_iso, "equity_eur": equity * eur_per_usdt}])], ignore_index=True)
                st.session_state.crypto_chart_start_value = start_cash * eur_per_usdt
            _render_equity_curve(display_equity, x="timestamp_utc", y="equity_eur", title="Kontowert im Zeitverlauf (€)", key=f"{panel_id}_equity_curve")
            if positions:
                st.markdown("### Offene Positionen")
                _render_crypto_live_positions(positions, eur_per_usdt)
            if trades:
                st.markdown("### Trades")
                csv_bytes = _crypto_live_trades_eur_frame(trades, eur_per_usdt).to_csv(index=False).encode("utf-8-sig")
                st.download_button("Verlauf als CSV herunterladen", csv_bytes, file_name="crypto_live_paper_trades.csv", mime="text/csv", key=f"{panel_id}_live_trade_export")
                _render_crypto_live_trades(trades, compact=False, eur_per_usdt=eur_per_usdt)
            if events:
                st.markdown("### Aktivität")
                event_rows = []
                for event in events:
                    try:
                        time_label = pd.Timestamp(event["timestamp_utc"]).to_pydatetime().astimezone().strftime("%d.%m. %H:%M:%S")
                    except Exception:
                        time_label = "—"
                    raw = str(event.get("message", ""))
                    if event.get("level") == "ERROR":
                        raw = _plain_error_message(raw)
                    if eur_per_usdt is not None:
                        raw = _convert_currency_mentions(raw, eur_per_usdt)
                    event_rows.append({"Zeit": time_label, "Status": event.get("level", "INFO"), "Ereignis": raw})
                st.dataframe(pd.DataFrame(event_rows), width="stretch", hide_index=True)
            st.caption("Alle Beträge werden mit dem aktuellen EUR/USDT-Kurs umgerechnet; historische Euro-Werte können deshalb leicht abweichen.")
    finally:
        conn.close()


def _render_crypto_live_positions(positions: list[dict], eur_per_usdt: float | None) -> None:
    if not positions:
        st.caption("Aktuell keine offenen simulierten Positionen. Nach einem qualifizierten Signal erscheint der Coin hier.")
        return
    rows = []
    for p in positions:
        qty = float(p["quantity"])
        mark = float(p["last_price"])
        value = qty * mark
        basis = float(p["cost_basis"])
        rows.append({
            "Coin / Markt": p["pair"], "Menge": qty,
            "Einstieg €": float(p["entry_price"]) * eur_per_usdt if eur_per_usdt else None,
            "Aktuell €": mark * eur_per_usdt if eur_per_usdt else None,
            "Stop-Loss €": float(p["stop_price"]) * eur_per_usdt if eur_per_usdt else None,
            "Einsatz €": basis * eur_per_usdt if eur_per_usdt else None,
            "Wert jetzt €": value * eur_per_usdt if eur_per_usdt else None,
            "Offener G/V €": (value - basis) * eur_per_usdt if eur_per_usdt else None,
            "Offener G/V %": ((value / basis - 1.0) * 100.0) if basis > 0 else None,
            "Kurszeit UTC": p["last_price_timestamp_utc"],
        })
    position_frame = pd.DataFrame(rows)
    position_style = position_frame.style.map(
        lambda value: "color: #16a34a; font-weight: 700" if isinstance(value, (int, float)) and value > 0
        else "color: #dc2626; font-weight: 700" if isinstance(value, (int, float)) and value < 0 else "",
        subset=["Offener G/V €", "Offener G/V %"],
    )
    st.dataframe(position_style, width="stretch", hide_index=True, column_config={
        "Menge": st.column_config.NumberColumn(format="%.8f"),
        "Einstieg €": st.column_config.NumberColumn(format="€ %.6g"),
        "Aktuell €": st.column_config.NumberColumn(format="€ %.6g"),
        "Stop-Loss €": st.column_config.NumberColumn(format="€ %.6g"),
        "Einsatz €": st.column_config.NumberColumn(format="€ %.2f"),
        "Wert jetzt €": st.column_config.NumberColumn(format="€ %.2f"),
        "Offener G/V €": st.column_config.NumberColumn(format="€ %.2f"),
        "Offener G/V %": st.column_config.NumberColumn(format="%.2f%%"),
    })


def _crypto_live_trades_eur_frame(trades: list[dict], eur_per_usdt: float | None) -> pd.DataFrame:
    frame = pd.DataFrame(trades).copy()
    value_columns = ["price_quote", "gross_value_quote", "fee_quote", "slippage_cost_quote",
                     "realized_pnl_quote", "cash_after"]
    if eur_per_usdt is None:
        for column in value_columns:
            if column in frame:
                frame[column] = pd.NA
    else:
        for column in value_columns:
            if column in frame:
                frame[column] = pd.to_numeric(frame[column], errors="coerce") * eur_per_usdt
    frame = frame.drop(columns=["quote_currency"], errors="ignore")
    if eur_per_usdt is not None and "note" in frame:
        frame["note"] = frame["note"].map(lambda text: _convert_currency_mentions(text, eur_per_usdt))
    return frame.rename(columns={
        "price_quote": "Preis €", "gross_value_quote": "Betrag €", "fee_quote": "Gebühr €",
        "slippage_cost_quote": "Slippage €", "realized_pnl_quote": "Realisierter G/V €",
        "cash_after": "Verfügbares Guthaben danach €",
    })


def _convert_currency_mentions(text: str, eur_per_usdt: float) -> str:
    text = re.sub(r"([0-9][0-9,.]*)\s*(?:USDT|USD)",
                  lambda match: euro(float(match.group(1).replace(",", "")), eur_per_usdt), str(text))
    return text.replace("USDT", "€ Näherungswert").replace("USD", "€ Näherungswert")


def _render_crypto_live_trades(trades: list[dict], *, compact: bool, eur_per_usdt: float | None) -> None:
    if not trades:
        st.caption("Noch keine simulierten Käufe oder Verkäufe.")
        return
    frame = _crypto_live_trades_eur_frame(trades, eur_per_usdt)
    frame["execution_timestamp_utc"] = pd.to_datetime(frame["execution_timestamp_utc"], utc=True, errors="coerce")
    frame = frame.rename(columns={
        "execution_timestamp_utc": "Zeit UTC", "pair": "Coin / Markt", "side": "Aktion",
        "quantity": "Menge", "note": "Grund",
    })
    frame = frame.head(8 if compact else 100)
    def color_trade_row(row):
        styles = [""] * len(row)
        if "Aktion" in row.index:
            styles[row.index.get_loc("Aktion")] = "color: #16a34a; font-weight: 700" if row["Aktion"] == "BUY" else "color: #dc2626; font-weight: 700"
        if "Realisierter G/V €" in row.index and pd.notna(row["Realisierter G/V €"]):
            value = float(row["Realisierter G/V €"])
            styles[row.index.get_loc("Realisierter G/V €")] = "color: #16a34a; font-weight: 700" if value > 0 else "color: #dc2626; font-weight: 700" if value < 0 else ""
        return styles
    st.dataframe(frame.style.apply(color_trade_row, axis=1), width="stretch", hide_index=True, column_config={
        "Zeit UTC": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm:ss"),
        "Menge": st.column_config.NumberColumn(format="%.8f"),
        "Preis €": st.column_config.NumberColumn(format="€ %.6g"),
        "Betrag €": st.column_config.NumberColumn(format="€ %.2f"),
        "Gebühr €": st.column_config.NumberColumn(format="€ %.4f"),
        "Slippage €": st.column_config.NumberColumn(format="€ %.4f"),
        "Realisierter G/V €": st.column_config.NumberColumn(format="€ %.2f"),
        "Verfügbares Guthaben danach €": st.column_config.NumberColumn(format="€ %.2f"),
    })


def _render_crypto_live_controls(conn, state: dict, panel_id: str, eur_per_usdt: float | None) -> None:
    status = state.get("status", "bereit")
    active = live_worker_is_alive()
    _init_live_start_settings(state, eur_per_usdt)
    with st.container(border=True):
        st.markdown("**Ein Startknopf für den ganzen Ablauf** · Er verbindet Kursdaten, Marktanalyse und Paper-Simulation automatisch.")
        confirmed = st.checkbox("Ich bestätige: nur Simulation, keine echten Orders", key=f"{panel_id}_live_confirm")
        can_start = _live_start_available(status, active)
        b1, b2, b3 = st.columns([2, 1, 1])
        with b1:
            if st.button("Alles starten", type="primary", width="stretch",
                         disabled=not confirmed or eur_per_usdt is None or not can_start,
                         key=f"{panel_id}_live_start"):
                try:
                    if status == "pausiert" and active:
                        resume_crypto_live_paper(conn)
                        conn.commit()
                    else:
                        start_crypto_live_paper(
                            DB_PATH,
                            top_limit=int(st.session_state.live_top_limit),
                            min_volume_usd=float(st.session_state.live_min_volume_m) * 1_000_000 / eur_per_usdt,
                            poll_seconds=int(st.session_state.live_poll_seconds),
                        )
                    st.rerun()
                except Exception as exc:
                    st.error(_plain_error_message(str(exc)))
        with b2:
            if st.button("Pause", width="stretch",
                         disabled=not active or status not in {"läuft", "kill_switch"}, key=f"{panel_id}_live_pause"):
                pause_crypto_live_paper(conn)
                conn.commit()
                st.rerun()
        with b3:
            if st.button("Stopp", width="stretch",
                         disabled=not active and status not in {"läuft", "pausiert", "kill_switch"}, key=f"{panel_id}_live_stop"):
                stop_crypto_live_paper(conn)
                conn.commit()
                st.rerun()


def render_crypto_paper_backtest(conn, eur_per_usdt: float | None) -> None:
    st.markdown("### Mehrcoin-Paper-Backtest")
    st.caption(
        "Simuliert die feste Trendstrategie chronologisch über historische Tageskerzen. "
        "Signale aus einem abgeschlossenen Tag werden frühestens am nächsten Open ausgeführt."
    )
    c1, c2, c3 = st.columns(3)
    with c1:
        paper_limit = st.selectbox("Top-Coins", [20, 50, 100], index=1, key="crypto_paper_limit")
    with c2:
        paper_days = st.selectbox("Historie", [365, 730], index=1, format_func=lambda d: f"{d} Tage", key="crypto_paper_days")
    with c3:
        capital = st.number_input("Virtuelles Startkapital (€)", min_value=20.0, max_value=90_000.0,
                                  value=100.0, step=10.0, key="crypto_paper_capital")
    min_volume_m = st.selectbox("Mindest-24h-Volumen", [1, 5, 10, 25], index=0,
                                format_func=lambda v: f"{v} Mio. € ungefähr", key="crypto_paper_min_volume")
    st.info(
        "Feste Schutzregeln: höchstens 1 % Risikobudget je Trade, Stop-Loss, maximal 3 Positionen, "
        "max. 35 % je Coin, Tageslimit 5 % und Drawdown-Limit 15 %. Bei Erreichen sperrt der Kill-Switch "
        "weitere Käufe; Schutzverkäufe bleiben aktiv."
    )
    if eur_per_usdt is None:
        st.warning("Für Euro-Werte fehlt gerade der öffentliche Umrechnungskurs.")
    if st.button("Mehrcoin-Paper-Backtest starten", type="primary", disabled=eur_per_usdt is None, key="run_crypto_paper_backtest"):
        st.session_state.pop("crypto_paper_result", None)
        st.session_state.crypto_paper_error = None
        try:
            with st.spinner(f"Lade liquide Top-{paper_limit}-Märkte und simuliere {paper_days} Tage …"):
                markets, liquidity, errors = load_liquid_crypto_markets(
                    int(paper_limit), int(paper_days), float(min_volume_m) * 1_000_000.0 / eur_per_usdt
                )
                config = CryptoPaperConfig(
                    initial_capital=float(capital) / eur_per_usdt, min_24h_volume_usd=float(min_volume_m) * 1_000_000.0 / eur_per_usdt
                )
                result = run_crypto_paper_backtest(markets, liquidity_usd=liquidity, config=config)
                save_crypto_paper_result(conn, result)
                conn.commit()
                st.session_state.crypto_paper_result = result
                st.session_state.crypto_paper_loaded_count = len(markets)
                st.session_state.crypto_paper_error_count = len(errors)
                st.session_state.crypto_paper_errors = errors
                st.session_state.crypto_paper_request = {
                    "top_limit": int(paper_limit), "days": int(paper_days),
                    "minimum_volume_usd": float(min_volume_m) * 1_000_000.0 / eur_per_usdt,
                    "eur_per_usdt": eur_per_usdt,
                }
                st.session_state.crypto_paper_error = None
        except Exception as exc:
            conn.rollback()
            st.session_state.crypto_paper_error = str(exc)[:500]

    if st.session_state.get("crypto_paper_error"):
        st.error(f"Paper-Backtest fehlgeschlagen: {st.session_state.crypto_paper_error}")
    result = st.session_state.get("crypto_paper_result")
    if result is None:
        st.caption("Der Lauf verändert nicht das separate Dashboard-Paper-Konto. Er wird mit Modus und UTC-Zeitstempeln lokal in SQLite protokolliert.")
        return

    metrics = result.metrics
    request_settings = st.session_state.get("crypto_paper_request", {})
    run_eur_rate = float(request_settings.get("eur_per_usdt") or eur_per_usdt or 0.0)
    if run_eur_rate <= 0:
        st.error("Für diesen gespeicherten Lauf ist keine Euro-Umrechnung verfügbar.")
        return
    st.caption(
        f"Lauf {result.run_id[:12]} · angefragte Top-{request_settings.get('top_limit', '?')} · "
        f"{request_settings.get('days', '?')} Tage · {st.session_state.get('crypto_paper_loaded_count', 0)} geladene Märkte · "
        f"{st.session_state.get('crypto_paper_error_count', 0)} übersprungen · "
        f"{metrics['history_start_utc'][:10]} bis {metrics['history_end_utc'][:10]} UTC · nur Paper"
    )
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("Endwert", euro(metrics["final_equity"], run_eur_rate))
    k2.metric("Rendite", f"{metrics['total_return_pct']:+.1%}", delta=f"{metrics['total_return_pct']:+.1%}")
    k3.metric("Max. Drawdown", f"{metrics['max_drawdown_pct']:.1%}")
    k4.metric("Trades / Trefferquote", f"{metrics['completed_trades']} / " + (f"{metrics['win_rate']:.0%}" if metrics["win_rate"] is not None else "n/a"))
    benchmark = result.benchmark
    k5.metric("Buy & Hold-Endwert", euro(benchmark["end_value"], run_eur_rate), delta=f"{benchmark['return_pct']:+.1%}")
    k6.metric("Gebühren + Slippage", euro(metrics["estimated_trading_costs"], run_eur_rate))
    st.caption(
        f"Buy-&-Hold-Baseline: {benchmark['assets']} Coins, gleichgewichtet. "
        "Bei unterschiedlich langer Coin-Historie können die Einzelzeiträume abweichen."
    )
    equity_display = result.equity.copy()
    equity_display["total_equity_eur"] = equity_display["total_equity_quote"] * run_eur_rate
    _render_equity_curve(equity_display, x="timestamp_utc", y="total_equity_eur",
                         title="Backtest-Kontowert (€)", key=f"crypto_backtest_curve_{result.run_id}")
    periods = metrics.get("chronological_periods", [])
    if periods:
        st.markdown("**Chronologische Quartalsauswertung**")
        period_display = pd.DataFrame(periods).rename(columns={
            "period_utc": "Zeitraum UTC", "start_equity_quote": "Startwert €",
            "end_equity_quote": "Endwert €", "return_pct": "Rendite",
            "max_drawdown_pct": "Max. Drawdown",
        })
        period_display["Startwert €"] *= run_eur_rate
        period_display["Endwert €"] *= run_eur_rate
        period_display["Rendite"] = period_display["Rendite"] * 100.0
        period_display["Max. Drawdown"] = period_display["Max. Drawdown"] * 100.0
        st.dataframe(period_display, width="stretch", hide_index=True,
                     column_config={
                         "Startwert €": st.column_config.NumberColumn(format="€ %.2f"),
                         "Endwert €": st.column_config.NumberColumn(format="€ %.2f"),
                         "Rendite": st.column_config.NumberColumn(format="%.1f%%"),
                         "Max. Drawdown": st.column_config.NumberColumn(format="%.1f%%"),
                     })
    if result.kill_switch_reason:
        st.error(f"Kill-Switch ausgelöst: {result.kill_switch_reason} Weitere Käufe wurden in diesem Lauf gesperrt.")
    skipped = st.session_state.get("crypto_paper_errors", {})
    if skipped:
        st.markdown(f"### Übersprungene Märkte und Gründe ({len(skipped)})")
        st.dataframe(
            pd.DataFrame([{"Coin-ID": coin_id, "Grund": reason} for coin_id, reason in skipped.items()]),
            width="stretch", hide_index=True,
        )
    if not result.open_positions.empty:
        st.markdown("**Offene simulierte Positionen am Laufende**")
        position_display = result.open_positions.copy()
        for column in ("entry_price_quote", "stop_price_quote", "mark_price_quote", "unrealized_pnl_quote"):
            if column in position_display:
                position_display[column] *= run_eur_rate
        position_display = position_display.drop(columns=["quote_currency"], errors="ignore").rename(columns={
            "entry_price_quote": "Einstieg €", "stop_price_quote": "Stop €",
            "mark_price_quote": "Aktueller Kurs €", "unrealized_pnl_quote": "Offener G/V €",
        })
        if "Offener G/V €" in position_display:
            position_display = position_display.style.map(
                lambda value: "color: #16a34a; font-weight: 700" if pd.notna(value) and value > 0 else "color: #dc2626; font-weight: 700" if pd.notna(value) and value < 0 else "",
                subset=["Offener G/V €"],
            )
        st.dataframe(position_display, width="stretch", hide_index=True,
                     column_config={name: st.column_config.NumberColumn(format="€ %.4f")
                                    for name in ("Einstieg €", "Stop €", "Aktueller Kurs €", "Offener G/V €")})
    if not result.trades.empty:
        trade_display = result.trades.copy()
        for column in ("price_quote", "gross_value_quote", "fee_quote", "slippage_cost_quote", "realized_pnl_quote"):
            if column in trade_display:
                trade_display[column] *= run_eur_rate
        if "note" in trade_display:
            trade_display["note"] = trade_display["note"].map(lambda text: _convert_currency_mentions(text, run_eur_rate))
        trade_display = trade_display.drop(columns=["quote_currency"], errors="ignore").rename(columns={
            "price_quote": "Preis €", "gross_value_quote": "Betrag €", "fee_quote": "Gebühr €",
            "slippage_cost_quote": "Slippage €", "realized_pnl_quote": "Realisierter G/V €",
        })
        csv_bytes = trade_display.to_csv(index=False).encode("utf-8-sig")
        st.download_button("Paper-Trade-Log als CSV herunterladen", csv_bytes,
                           file_name=f"crypto_paper_{result.run_id[:12]}.csv", mime="text/csv",
                           key=f"download_crypto_paper_{result.run_id}")
        trade_display = trade_display.sort_values("execution_timestamp_utc", ascending=False).head(100)
        def color_backtest_trade(row):
            styles = [""] * len(row)
            if "side" in row.index:
                styles[row.index.get_loc("side")] = "color: #16a34a; font-weight: 700" if row["side"] == "BUY" else "color: #dc2626; font-weight: 700"
            if "Realisierter G/V €" in row.index and pd.notna(row["Realisierter G/V €"]):
                value = float(row["Realisierter G/V €"])
                styles[row.index.get_loc("Realisierter G/V €")] = "color: #16a34a; font-weight: 700" if value > 0 else "color: #dc2626; font-weight: 700" if value < 0 else ""
            return styles
        st.dataframe(trade_display.style.apply(color_backtest_trade, axis=1),
                     width="stretch", hide_index=True)
    else:
        st.info("Die feste Einstiegskombination erzeugte im gewählten Zeitraum keine Trades.")
    st.warning(
        "Euro-Werte nutzen den Wechselkurs zum Start des Laufs; historische Umrechnungskurse werden nicht rekonstruiert. "
        "Der Export ist keine österreichische Steueraufstellung oder Steuerberatung. "
        "Backtests bleiben anfällig für Survivorship Bias, Datenlücken und vereinfachte Stop-Ausführung."
    )


def render_crypto_radar(conn, eur_per_usdt: float | None) -> None:
    render_crypto_paper_backtest(conn, eur_per_usdt)
    st.divider()
    st.subheader("Coin-Scanner, Prognose und historischer Prüfbereich")
    st.caption(
        "Nutzt öffentliche Kursdaten für Analyse und historische Paper-Orders mit virtuellem Geld. "
        "Es gibt keine echten Orders und keine Wallet- oder Brokerverbindung."
    )
    st.warning(
        "ML-Wahrscheinlichkeiten sind Modellwerte, nicht verlässlich kalibrierte Gewinnchancen. "
        "Der 7-Tage-Holdout misst Richtungstreffer und ist kein Rendite- oder Gebühren-Backtest."
    )
    limit = st.selectbox("Universum nach Marktkapitalisierung", [20, 50, 100], index=2, key="crypto_scan_limit")
    if st.button("Top-Coins analysieren", type="primary", key="run_crypto_scan"):
        try:
            with st.spinner(f"Bis zu {limit} Coins laden, Indikatoren berechnen und zeitlich testen …"):
                st.session_state.crypto_scan_result = scan_top_cryptos(limit=int(limit), days=730)
                st.session_state.crypto_scan_limit_loaded = int(limit)
                st.session_state.crypto_scan_error = None
        except Exception as exc:
            st.session_state.crypto_scan_error = str(exc)[:500]

    if st.session_state.get("crypto_scan_error"):
        st.error(f"Coin-Scan fehlgeschlagen: {st.session_state.crypto_scan_error}")
    result = st.session_state.get("crypto_scan_result")
    if result is None or result.empty:
        st.info("Starte den Scan, um das aktuelle Top-20/50/100-Universum auszuwerten.")
        return

    limit_loaded = st.session_state.get("crypto_scan_limit_loaded", len(result))
    candle_count = int(result["pair"].notna().sum())
    forecast_count = int(result["probability_up"].notna().sum())
    up_count = int((result["forecast"] == "aufwärts").sum())
    down_count = int((result["forecast"] == "abwärts").sum())
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Coins im Universum", f"{len(result)} / {limit_loaded}")
    m2.metric("Mit Candles", str(candle_count))
    m3.metric("ML-Prognosen verfügbar", str(forecast_count))
    m4.metric("Aufwärts / Abwärts", f"{up_count} / {down_count}")
    chart_data = result[result["signal_strength"].notna()].nlargest(15, "signal_strength").copy()
    if not chart_data.empty:
        chart_data["Richtung"] = chart_data["forecast"].map({"aufwärts": "Plus", "abwärts": "Minus"}).fillna("Unklar")
        colors = {"Plus": "#16a34a", "Minus": "#dc2626", "Unklar": "#64748b"}
        st.markdown("### Stärkste Signale")
        signal_fig = px.bar(chart_data.sort_values("signal_strength"), x="signal_strength", y="symbol",
                            color="Richtung", orientation="h", color_discrete_map=colors,
                            labels={"signal_strength": "Signalstärke", "symbol": "Coin"})
        signal_fig.update_layout(height=390, margin=dict(l=8, r=8, t=12, b=8),
                                 legend=dict(orientation="h", y=1.08), xaxis_range=[0, 100])
        st.plotly_chart(signal_fig, width="stretch", key="crypto_signal_strength_chart")
    st.caption(
        "Marktkapitalisierung und 24h-Volumen stammen von CoinPaprika und werden näherungsweise in Euro umgerechnet. "
        "Tageskurse stammen aus öffentlichen Binance-Spotdaten, bis zu 730 abgeschlossene Tage. "
        "Datenquellen können verzögert sein, Assets auslassen oder ausfallen."
    )

    display = result.rename(columns={
        "signal_rank": "Signalrang",
        "name": "Coin",
        "symbol": "Ticker",
        "market_cap_rank": "MC-Rang",
        "market_cap_usd": "Marktkapitalisierung €",
        "price_usd": "Kurs €",
        "volume_24h_usd": "24h-Volumen €",
        "change_24h_pct": "24h %",
        "forecast": "7T-Prognose",
        "probability_up": "P(aufwärts)",
        "probability_down": "P(abwärts)",
        "signal_strength": "Signalstärke",
        "rsi_14": "RSI 14",
        "macd_hist_pct": "MACD-Hist %",
        "sma_20_usd": "SMA 20 €",
        "sma_50_usd": "SMA 50 €",
        "sma_200_usd": "SMA 200 €",
        "sma20_above_sma50": "SMA20 > SMA50",
        "volatility_20d_annualized_pct": "Volatilität 20T p.a. %",
        "volume_ratio_20d": "Volumen / 20T-Mittel",
        "backtest_accuracy": "Holdout Trefferquote",
        "backtest_balanced_accuracy": "Holdout Balanced Acc.",
        "backtest_baseline_accuracy": "Baseline Trefferquote",
        "backtest_rows": "Holdout Fälle",
        "last_candle": "Letzte Candle",
        "pair": "Datenpaar",
        "explanation": "Begründung / Indikatoren",
        "status": "Datenstatus",
    }).copy()
    for column in ("Marktkapitalisierung €", "Kurs €", "24h-Volumen €", "SMA 20 €", "SMA 50 €", "SMA 200 €"):
        if column in display:
            display[column] = (pd.to_numeric(display[column], errors="coerce") * eur_per_usdt
                               if eur_per_usdt is not None else pd.Series(float("nan"), index=display.index))
    display["SMA20 > SMA50"] = display["SMA20 > SMA50"].map({True: "Ja", False: "Nein"}).fillna("n/a")
    for pct_column in [
        "P(aufwärts)", "P(abwärts)",
        "Holdout Trefferquote", "Holdout Balanced Acc.", "Baseline Trefferquote",
    ]:
        if pct_column in display:
            display[pct_column] = display[pct_column] * 100.0
    display["MACD-Hist %"] = display["MACD-Hist %"] * 100.0
    columns = [
        "Signalrang", "Coin", "Ticker", "MC-Rang", "Kurs €", "Marktkapitalisierung €",
        "24h-Volumen €", "24h %", "7T-Prognose", "P(aufwärts)",
        "P(abwärts)", "Signalstärke", "RSI 14", "MACD-Hist %", "SMA 20 €",
        "SMA 50 €", "SMA 200 €", "SMA20 > SMA50",
        "Volatilität 20T p.a. %", "Volumen / 20T-Mittel", "Holdout Trefferquote",
        "Baseline Trefferquote", "Holdout Fälle", "Begründung / Indikatoren", "Datenpaar",
        "Letzte Candle", "Datenstatus",
    ]
    radar_view = display[columns]
    def color_radar_row(row):
        styles = [""] * len(row)
        for column in ("24h %", "MACD-Hist %"):
            if column in row.index and pd.notna(row[column]):
                value = float(row[column])
                styles[row.index.get_loc(column)] = "color: #16a34a; font-weight: 700" if value > 0 else "color: #dc2626; font-weight: 700" if value < 0 else ""
        if "7T-Prognose" in row.index:
            forecast = str(row["7T-Prognose"]).lower()
            styles[row.index.get_loc("7T-Prognose")] = "color: #16a34a; font-weight: 700" if forecast == "aufwärts" else "color: #dc2626; font-weight: 700" if forecast == "abwärts" else "color: #64748b"
        return styles
    st.dataframe(
        radar_view.style.apply(color_radar_row, axis=1),
        width="stretch",
        hide_index=True,
        column_config={
            "Kurs €": st.column_config.NumberColumn(format="€ %.6g"),
            "Marktkapitalisierung €": st.column_config.NumberColumn(format="€ %.3e"),
            "24h-Volumen €": st.column_config.NumberColumn(format="€ %.3e"),
            "24h %": st.column_config.NumberColumn(format="%.2f%%"),
            "P(aufwärts)": st.column_config.NumberColumn(format="%.1f%%"),
            "P(abwärts)": st.column_config.NumberColumn(format="%.1f%%"),
            "Signalstärke": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.1f"),
            "RSI 14": st.column_config.NumberColumn(format="%.1f"),
            "MACD-Hist %": st.column_config.NumberColumn(format="%.3f%%"),
            "SMA 20 €": st.column_config.NumberColumn(format="€ %.6g"),
            "SMA 50 €": st.column_config.NumberColumn(format="€ %.6g"),
            "SMA 200 €": st.column_config.NumberColumn(format="€ %.6g"),
            "Volatilität 20T p.a. %": st.column_config.NumberColumn(format="%.1f%%"),
            "Volumen / 20T-Mittel": st.column_config.NumberColumn(format="%.2f×"),
            "Holdout Trefferquote": st.column_config.NumberColumn(format="%.1f%%"),
            "Holdout Balanced Acc.": st.column_config.NumberColumn(format="%.1f%%"),
            "Baseline Trefferquote": st.column_config.NumberColumn(format="%.1f%%"),
        },
    )
    st.caption(
        "Sortierung: absolute Signalstärke absteigend. P(aufwärts)/P(abwärts) stammen aus einer "
        "Logistic-Regression für die Richtung des Schlusskurses in 7 Tagen; bei neutralem Signal kann "
        "die Modellwahrscheinlichkeit trotzdem leicht auf eine Seite zeigen."
    )
