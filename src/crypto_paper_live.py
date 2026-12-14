"""Long-running local crypto paper trader using public prices only.

No wallet, exchange credentials, account access, or real order endpoint is used.
The worker marks a separate virtual USDT account and records simulated fills.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
import sqlite3
from threading import Lock, Thread, Event
import time
from typing import Any
import uuid

import numpy as np
import pandas as pd

from .crypto_indicators import add_crypto_indicators
from .crypto_market_data import fetch_spot_prices
from .crypto_paper import CryptoPaperConfig, _entry_signal, _exit_signal, _stop_pct
from .crypto_scanner import load_liquid_crypto_markets
from .db import get_connection
from .utils import utc_now_iso

LIVE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS crypto_live_account (
        id INTEGER PRIMARY KEY CHECK(id=1), start_cash REAL NOT NULL, cash REAL NOT NULL,
        realized_pnl REAL NOT NULL DEFAULT 0, fees_paid REAL NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'bereit', status_reason TEXT NOT NULL DEFAULT '',
        top_limit INTEGER NOT NULL DEFAULT 50, min_volume_usd REAL NOT NULL DEFAULT 1000000,
        poll_seconds INTEGER NOT NULL DEFAULT 30, stop_requested INTEGER NOT NULL DEFAULT 0,
        kill_switch INTEGER NOT NULL DEFAULT 0, kill_reason TEXT,
        high_water_equity REAL NOT NULL DEFAULT 100, day_start_equity REAL NOT NULL DEFAULT 100,
        active_day_utc TEXT, last_scan_utc TEXT, last_price_update_utc TEXT,
        last_equity_log_utc TEXT, started_at_utc TEXT, updated_at_utc TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crypto_live_positions (
        symbol TEXT PRIMARY KEY, pair TEXT NOT NULL, quantity REAL NOT NULL, entry_price REAL NOT NULL,
        stop_price REAL NOT NULL, cost_basis REAL NOT NULL, entry_timestamp_utc TEXT NOT NULL,
        signal_timestamp_utc TEXT NOT NULL, last_price REAL NOT NULL, last_price_timestamp_utc TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crypto_live_signals (
        symbol TEXT PRIMARY KEY, last_candle_utc TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crypto_live_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL UNIQUE,
        execution_timestamp_utc TEXT NOT NULL, signal_timestamp_utc TEXT NOT NULL,
        exchange TEXT NOT NULL, pair TEXT NOT NULL, side TEXT NOT NULL,
        quantity REAL NOT NULL, price_quote REAL NOT NULL, gross_value_quote REAL NOT NULL,
        fee_quote REAL NOT NULL, slippage_cost_quote REAL NOT NULL,
        quote_currency TEXT NOT NULL DEFAULT 'USDT', mode TEXT NOT NULL CHECK(mode='paper'),
        strategy TEXT NOT NULL, note TEXT NOT NULL, realized_pnl_quote REAL,
        cash_after REAL NOT NULL, position_quantity_after REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crypto_live_equity (
        id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp_utc TEXT NOT NULL,
        cash_quote REAL NOT NULL, invested_quote REAL NOT NULL, equity_quote REAL NOT NULL,
        drawdown_pct REAL NOT NULL, open_positions INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crypto_live_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp_utc TEXT NOT NULL,
        level TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL
    )""",
)

_WORKER: Thread | None = None
_WORKER_LOCK = Lock()
_WAKE_EVENT = Event()


def init_crypto_live_db(conn: sqlite3.Connection) -> None:
    for sql in LIVE_SCHEMA:
        conn.execute(sql)
    row = conn.execute("SELECT id FROM crypto_live_account WHERE id=1").fetchone()
    if row is None:
        conn.execute(
            """INSERT INTO crypto_live_account
            (id, start_cash, cash, status, status_reason, high_water_equity, day_start_equity, updated_at_utc)
            VALUES (1, 100, 100, 'bereit', 'Bereit für öffentliche Kurse und virtuelle Simulation.', 100, 100, ?)""",
            (utc_now_iso(),),
        )
    conn.commit()


def recover_crypto_live_db(conn: sqlite3.Connection, worker_alive: bool) -> None:
    init_crypto_live_db(conn)
    state = conn.execute("SELECT status FROM crypto_live_account WHERE id=1").fetchone()
    if not worker_alive and state and state["status"] in {"läuft", "kill_switch"}:
        conn.execute(
            """UPDATE crypto_live_account SET status='pausiert', stop_requested=0,
            status_reason='App wurde neu gestartet; Paper-Worker sicher pausiert.', updated_at_utc=? WHERE id=1""",
            (utc_now_iso(),),
        )
        _event(conn, "WARN", "worker_recovery", "Paper-Worker nach App-Neustart angehalten; Positionen bleiben erhalten.")
        conn.commit()


def get_crypto_live_state(conn) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM crypto_live_account WHERE id=1").fetchone()
    return dict(row) if row else {}


def list_crypto_live_positions(conn) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM crypto_live_positions ORDER BY pair").fetchall()
    return [dict(row) for row in rows]


def list_crypto_live_trades(conn, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM crypto_live_trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def list_crypto_live_events(conn, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM crypto_live_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def list_crypto_live_equity(conn, limit: int = 2000) -> pd.DataFrame:
    rows = conn.execute(
        "SELECT * FROM (SELECT * FROM crypto_live_equity ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (limit,),
    ).fetchall()
    return pd.DataFrame([dict(row) for row in rows])


def _event(conn, level: str, kind: str, message: str) -> None:
    conn.execute(
        "INSERT INTO crypto_live_events(timestamp_utc,level,kind,message) VALUES (?,?,?,?)",
        (utc_now_iso(), level, kind, message[:500]),
    )


def _status(conn, status: str, message: str) -> None:
    conn.execute(
        "UPDATE crypto_live_account SET status=?, status_reason=?, updated_at_utc=? WHERE id=1",
        (status, message[:500], utc_now_iso()),
    )


def reset_crypto_live_paper(conn, start_cash: float = 100.0) -> None:
    if not math.isfinite(float(start_cash)) or start_cash < 20 or start_cash > 100_000:
        raise ValueError("Virtuelles Startguthaben muss zwischen 20 und 100.000 USDT liegen.")
    state = get_crypto_live_state(conn)
    if worker_is_alive():
        raise ValueError("Bitte den laufenden Paper-Bot zuerst stoppen.")
    for table in ("crypto_live_positions", "crypto_live_signals", "crypto_live_trades", "crypto_live_equity", "crypto_live_events"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute(
        """UPDATE crypto_live_account SET start_cash=?, cash=?, realized_pnl=0, fees_paid=0,
        status='bereit', status_reason='Paper-Konto zurückgesetzt; bereit für einen neuen Lauf.',
        top_limit=50, min_volume_usd=1000000, poll_seconds=30, stop_requested=0,
        kill_switch=0, kill_reason=NULL, high_water_equity=?, day_start_equity=?, active_day_utc=NULL,
        last_scan_utc=NULL, last_price_update_utc=NULL, last_equity_log_utc=NULL, started_at_utc=NULL,
        updated_at_utc=? WHERE id=1""",
        (float(start_cash), float(start_cash), float(start_cash), utc_now_iso()),
    )
    _event(conn, "WARN", "reset", f"Virtuelles Krypto-Paper-Konto auf {start_cash:.2f} USDT zurückgesetzt.")


def worker_is_alive() -> bool:
    with _WORKER_LOCK:
        return _WORKER is not None and _WORKER.is_alive()


def start_crypto_live_paper(
    db_path: Path | str,
    *,
    top_limit: int = 50,
    min_volume_usd: float = 1_000_000.0,
    poll_seconds: int = 30,
) -> bool:
    global _WORKER
    if top_limit not in {20, 50, 100}:
        raise ValueError("Coin-Universum muss Top 20, 50 oder 100 sein.")
    if not math.isfinite(min_volume_usd) or min_volume_usd < 0:
        raise ValueError("Ungültiger Mindestumsatz.")
    if not 15 <= poll_seconds <= 300:
        raise ValueError("Kursabfrageintervall muss zwischen 15 und 300 Sekunden liegen.")
    with _WORKER_LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return False
        path = Path(db_path)
        conn = get_connection(path)
        init_crypto_live_db(conn)
        state = get_crypto_live_state(conn)
        if state["status"] == "kill_switch":
            conn.close()
            raise ValueError("Der Sicherheitsstopp ist aktiv. Bitte erst die Ursache prüfen und das Paper-Konto ausdrücklich zurücksetzen.")
        conn.execute(
            """UPDATE crypto_live_account SET status='läuft', status_reason='Kursabruf wird gestartet.',
            top_limit=?, min_volume_usd=?, poll_seconds=?, stop_requested=0,
            started_at_utc=COALESCE(started_at_utc, ?), updated_at_utc=? WHERE id=1""",
            (top_limit, min_volume_usd, poll_seconds, utc_now_iso(), utc_now_iso()),
        )
        _event(conn, "INFO", "start", f"Paper-Bot gestartet: Top {top_limit}, öffentliches Spot-Preisupdate alle {poll_seconds}s.")
        conn.commit()
        conn.close()
        _WAKE_EVENT.clear()
        _WORKER = Thread(target=_worker_loop, args=(str(path),), daemon=True, name="crypto-paper-live")
        _WORKER.start()
        return True


def pause_crypto_live_paper(conn) -> None:
    state = get_crypto_live_state(conn)
    if state["status"] in {"läuft", "kill_switch"}:
        _status(conn, "pausiert", "Vom Nutzer pausiert; Positionen bleiben bestehen.")
        _event(conn, "INFO", "pause", "Paper-Bot pausiert; keine neuen Orders, Kursmarkierung wird angehalten.")


def resume_crypto_live_paper(conn) -> None:
    state = get_crypto_live_state(conn)
    if state["status"] == "pausiert":
        _status(conn, "läuft", "Paper-Bot fortgesetzt; nächste öffentliche Kursabfrage läuft.")
        _event(conn, "INFO", "resume", "Paper-Bot fortgesetzt.")
        _WAKE_EVENT.set()


def stop_crypto_live_paper(conn) -> None:
    state = get_crypto_live_state(conn)
    if state["status"] in {"läuft", "kill_switch", "pausiert"}:
        if not worker_is_alive():
            _status(conn, "gestoppt", "Paper-Bot gestoppt. Virtuelle Positionen und Verlauf bleiben gespeichert.")
            conn.execute("UPDATE crypto_live_account SET stop_requested=0 WHERE id=1")
            _event(conn, "INFO", "stopped", "Paper-Bot ohne aktiven Worker gestoppt.")
            return
        conn.execute(
            "UPDATE crypto_live_account SET status='stoppt', stop_requested=1, status_reason=?, updated_at_utc=? WHERE id=1",
            ("Stop angefordert; der Worker schließt den aktuellen Abruf ab.", utc_now_iso()),
        )
        _event(conn, "WARN", "stop", "Stop angefordert; kein Echtgeld ist betroffen.")
        _WAKE_EVENT.set()


def _sell(
    conn, state: dict[str, Any], position: dict[str, Any], price: float, reason: str,
    signal_timestamp_utc: str | None = None,
) -> float:
    cfg_fee = 0.001
    cfg_slip = 0.001
    quantity = float(position["quantity"])
    raw_gross = quantity * price
    slippage = raw_gross * cfg_slip
    fee = max(0.0, (raw_gross - slippage) * cfg_fee)
    proceeds = raw_gross - slippage - fee
    realized = proceeds - float(position["cost_basis"])
    cash = float(state["cash"]) + proceeds
    conn.execute("DELETE FROM crypto_live_positions WHERE symbol=?", (position["symbol"],))
    conn.execute("UPDATE crypto_live_account SET cash=?, realized_pnl=realized_pnl+?, fees_paid=fees_paid+? WHERE id=1",
                 (cash, realized, fee))
    _record_trade(conn, position, "SELL", quantity, price, raw_gross, fee, slippage, reason,
                  signal_timestamp_utc or utc_now_iso(), realized, cash, 0.0)
    return cash


def _record_trade(conn, position, side, quantity, price, gross, fee, slippage, note, signal_ts, realized, cash, position_qty) -> None:
    order_id = f"PAPER-{uuid.uuid4().hex[:16].upper()}"
    conn.execute(
        """INSERT INTO crypto_live_trades
        (order_id,execution_timestamp_utc,signal_timestamp_utc,exchange,pair,side,quantity,price_quote,
         gross_value_quote,fee_quote,slippage_cost_quote,quote_currency,mode,strategy,note,realized_pnl_quote,
         cash_after,position_quantity_after)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (order_id, utc_now_iso(), signal_ts, "Binance public market data (simulated)", position["pair"], side,
         quantity, price, gross, fee, slippage, "USDT", "paper", "SMA20/SMA50 + MACD; 2x ATR stop", note,
         realized, cash, position_qty),
    )
    _event(conn, "INFO", "paper_trade", f"Paper {side}: {position['pair']} {quantity:.8g} @ {price:.8g} USDT; {note}")


def _portfolio_value(conn, prices: dict[str, dict[str, Any]]) -> tuple[float, float, list[dict[str, Any]]]:
    positions = list_crypto_live_positions(conn)
    invested = 0.0
    for position in positions:
        price = prices.get(position["pair"], {}).get("price", position["last_price"])
        invested += float(position["quantity"]) * float(price)
    state = get_crypto_live_state(conn)
    return float(state["cash"]) + invested, invested, positions


def _process_market_cycle(conn, markets, liquidity, prices) -> None:
    state = get_crypto_live_state(conn)
    if state["status"] not in {"läuft", "kill_switch"} or state["stop_requested"]:
        return
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    positions = list_crypto_live_positions(conn)
    missing_held = [p["pair"] for p in positions if p["pair"] not in prices]
    # Update persisted spot marks before calculating portfolio loss limits.
    for position in positions:
        ticker = prices.get(position["pair"])
        if ticker:
            conn.execute(
                "UPDATE crypto_live_positions SET last_price=?,last_price_timestamp_utc=? WHERE symbol=?",
                (ticker["price"], ticker["fetched_at"], position["symbol"]),
            )
    equity, invested, positions = _portfolio_value(conn, prices)
    state = get_crypto_live_state(conn)
    day_start = float(state["day_start_equity"])
    if state["active_day_utc"] != today:
        day_start = equity
        conn.execute("UPDATE crypto_live_account SET active_day_utc=?,day_start_equity=? WHERE id=1", (today, day_start))
    high_water = max(float(state["high_water_equity"]), equity)
    conn.execute("UPDATE crypto_live_account SET high_water_equity=? WHERE id=1", (high_water,))
    kill_reason = state["kill_reason"]
    if missing_held:
        _status(conn, state["status"], "Kurs fehlt für offene Position(en); neue Käufe bleiben gesperrt.")
    if equity <= day_start * 0.95:
        kill_reason = kill_reason or f"Tagesverlustlimit 5 % erreicht ({today} UTC)."
    if equity <= high_water * 0.85:
        kill_reason = kill_reason or "Gesamt-Drawdown-Limit 15 % erreicht."
    if kill_reason and not state["kill_switch"]:
        conn.execute("UPDATE crypto_live_account SET kill_switch=1,kill_reason=? WHERE id=1", (kill_reason,))
        _status(conn, "kill_switch", f"Kill-Switch: {kill_reason} Schutzverkäufe bleiben aktiv.")
        _event(conn, "ERROR", "kill_switch", kill_reason)
    state = get_crypto_live_state(conn)
    cfg = CryptoPaperConfig(
        initial_capital=float(state["start_cash"]),
        min_24h_volume_usd=float(state["min_volume_usd"]),
    )

    indicator_rows: dict[str, pd.Series] = {}
    for symbol, (_pair, candles) in markets.items():
        try:
            features = add_crypto_indicators(candles)
            if not features.empty:
                indicator_rows[symbol] = features.iloc[-1]
        except Exception:
            continue

    # Stops and completed daily exit signals may close existing paper positions.
    for position in list_crypto_live_positions(conn):
        ticker = prices.get(position["pair"])
        if not ticker:
            continue
        price = float(ticker["price"])
        latest = indicator_rows.get(position["symbol"])
        reason = None
        if price <= float(position["stop_price"]):
            reason = "Stop-Loss bei aktuellem öffentlichen Spot-Kurs ausgelöst."
            signal_timestamp = ticker["fetched_at"]
        elif latest is not None and _exit_signal(latest):
            reason = "Ausstiegssignal der letzten abgeschlossenen Tageskerze."
            signal_timestamp = pd.Timestamp(latest["timestamp"]).isoformat()
        if reason:
            fresh_state = get_crypto_live_state(conn)
            _sell(conn, fresh_state, position, price, reason, signal_timestamp)

    state = get_crypto_live_state(conn)
    positions = list_crypto_live_positions(conn)
    if positions and not state["kill_switch"] and not missing_held:
        equity, _invested, positions = _portfolio_value(conn, prices)
        cap = equity * 0.35
        for position in positions:
            price = prices.get(position["pair"], {}).get("price")
            if not price:
                continue
            value = float(position["quantity"]) * float(price)
            if value > cap:
                quantity = (value - cap) / float(price)
                _sell_partial(conn, position, float(price), quantity, "Positionslimit 35 %: Teilverkauf zum aktuellen Spot-Kurs.")

    # A daily signal is consumed once per completed candle, then executed at a
    # current public price. Signals are technical; experimental ML is not used.
    candidates = []
    for symbol, latest in indicator_rows.items():
        pair, candles = markets[symbol]
        signal_ts = pd.Timestamp(latest["timestamp"])
        if (now - signal_ts.to_pydatetime()).total_seconds() > 48 * 3600:
            continue
        previous = conn.execute("SELECT last_candle_utc FROM crypto_live_signals WHERE symbol=?", (symbol,)).fetchone()
        if previous and previous["last_candle_utc"] == signal_ts.isoformat():
            continue
        conn.execute(
            "INSERT INTO crypto_live_signals(symbol,last_candle_utc) VALUES (?,?) ON CONFLICT(symbol) DO UPDATE SET last_candle_utc=excluded.last_candle_utc",
            (symbol, signal_ts.isoformat()),
        )
        ticker = prices.get(pair)
        if ticker and _entry_signal(latest):
            score = float(latest.get("sma_gap_20", 0) or 0) + float(latest.get("macd_hist_pct", 0) or 0)
            candidates.append((score, symbol, pair, latest, signal_ts, float(ticker["price"])))
    candidates.sort(reverse=True, key=lambda row: row[0])

    state = get_crypto_live_state(conn)
    if state["status"] == "läuft" and not state["kill_switch"] and not missing_held:
        for _score, symbol, pair, latest, signal_ts, price in candidates:
            positions = list_crypto_live_positions(conn)
            if symbol in {p["symbol"] for p in positions} or len(positions) >= 3:
                continue
            state = get_crypto_live_state(conn)
            equity, _invested, _positions = _portfolio_value(conn, prices)
            stop_price = price * (1.0 - _stop_pct(latest, price))
            expected_entry = price * (1.001) * (1.001)
            expected_exit = stop_price * (0.999) * (0.999)
            risk_per_unit = expected_entry - expected_exit
            if risk_per_unit <= 0 or equity <= 0:
                continue
            risk_budget = equity * 0.01
            cost_factor = 1.001 * 1.001
            portfolio_cap_value = equity * 0.35 / (1.0 + 0.35 * (cost_factor - 1.0))
            max_value = min(portfolio_cap_value, float(state["cash"]) / cost_factor)
            quantity = math.floor(min(risk_budget / risk_per_unit, max_value / price) * 1e8) / 1e8
            gross = quantity * price
            slippage = gross * 0.001
            fee = (gross + slippage) * 0.001
            total_cost = gross + slippage + fee
            if quantity <= 0 or gross < 5 or total_cost > float(state["cash"]):
                continue
            cash = float(state["cash"]) - total_cost
            symbol_row = {
                "symbol": symbol, "pair": pair, "quantity": quantity, "entry_price": price,
                "stop_price": stop_price, "cost_basis": total_cost,
                "entry_timestamp_utc": utc_now_iso(), "signal_timestamp_utc": signal_ts.isoformat(),
                "last_price": price, "last_price_timestamp_utc": utc_now_iso(),
            }
            conn.execute(
                """INSERT INTO crypto_live_positions
                (symbol,pair,quantity,entry_price,stop_price,cost_basis,entry_timestamp_utc,
                 signal_timestamp_utc,last_price,last_price_timestamp_utc) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                tuple(symbol_row.values()),
            )
            conn.execute("UPDATE crypto_live_account SET cash=?,fees_paid=fees_paid+? WHERE id=1", (cash, fee))
            _record_trade(conn, symbol_row, "BUY", quantity, price, gross, fee, slippage,
                          f"Trend-Einstieg; Stop {stop_price:.8g}; Risiko-Budget ca. {risk_budget:.2f} USDT.",
                          signal_ts.isoformat(), None, cash, quantity)

    equity, invested, positions = _portfolio_value(conn, prices)
    state = get_crypto_live_state(conn)
    current_time = datetime.now(timezone.utc)
    last_equity = state.get("last_equity_log_utc")
    should_log = not last_equity or (current_time - pd.Timestamp(last_equity).to_pydatetime()).total_seconds() >= 60
    quote_gap_count = max(0, len(markets) - len(prices))
    message = (
        f"Kurs fehlt für {len(missing_held)} gehaltene Position(en); weitere Käufe bleiben gesperrt."
        if missing_held else
        f"{len(prices)} öffentliche Spot-Kurse aktualisiert; {quote_gap_count} Kurs(e) fehlen."
        if quote_gap_count else
        f"{len(prices)} öffentliche Spot-Kurse aktualisiert; {len(markets)} liquide Märkte geprüft."
    )
    conn.execute(
        """UPDATE crypto_live_account SET last_scan_utc=?,last_price_update_utc=?,
        status_reason=?,updated_at_utc=? WHERE id=1""",
        (current_time.isoformat(), current_time.isoformat(), message,
         current_time.isoformat()),
    )
    if should_log:
        drawdown = equity / high_water - 1.0 if high_water else 0.0
        conn.execute(
            "INSERT INTO crypto_live_equity(timestamp_utc,cash_quote,invested_quote,equity_quote,drawdown_pct,open_positions) VALUES (?,?,?,?,?,?)",
            (current_time.isoformat(), float(get_crypto_live_state(conn)["cash"]), invested, equity, drawdown, len(positions)),
        )
        conn.execute("UPDATE crypto_live_account SET last_equity_log_utc=? WHERE id=1", (current_time.isoformat(),))


def _sell_partial(conn, position, price, quantity, reason):
    old_quantity = float(position["quantity"])
    quantity = min(old_quantity, quantity)
    if quantity <= 0:
        return
    gross = quantity * price
    slippage = gross * 0.001
    fee = max(0, (gross - slippage) * 0.001)
    proceeds = gross - slippage - fee
    basis = float(position["cost_basis"]) * quantity / old_quantity
    realized = proceeds - basis
    state = get_crypto_live_state(conn)
    cash = float(state["cash"]) + proceeds
    remaining = old_quantity - quantity
    if remaining <= 1e-8:
        conn.execute("DELETE FROM crypto_live_positions WHERE symbol=?", (position["symbol"],))
    else:
        conn.execute("UPDATE crypto_live_positions SET quantity=?,cost_basis=? WHERE symbol=?",
                     (remaining, float(position["cost_basis"]) - basis, position["symbol"]))
    conn.execute("UPDATE crypto_live_account SET cash=?,realized_pnl=realized_pnl+?,fees_paid=fees_paid+? WHERE id=1",
                 (cash, realized, fee))
    position["signal_timestamp_utc"] = utc_now_iso()
    _record_trade(conn, position, "SELL", quantity, price, gross, fee, slippage, reason,
                  position["signal_timestamp_utc"], realized, cash, max(0.0, remaining))


def _update_worker_phase(db_path: str, message: str) -> None:
    """Publish the current automatic startup/scan step for the dashboard."""
    conn = None
    try:
        conn = get_connection(db_path)
        state = get_crypto_live_state(conn)
        if state.get("status") == "läuft" and not state.get("stop_requested"):
            _status(conn, "läuft", message)
            conn.commit()
    except Exception:
        if conn is not None:
            conn.rollback()
    finally:
        if conn is not None:
            conn.close()


def _worker_loop(db_path: str) -> None:
    try:
        while True:
            conn: sqlite3.Connection | None = get_connection(db_path)
            try:
                init_crypto_live_db(conn)
                state = get_crypto_live_state(conn)
                if state["stop_requested"] or state["status"] == "stoppt":
                    _status(conn, "gestoppt", "Paper-Bot gestoppt. Virtuelle Positionen und Verlauf bleiben gespeichert.")
                    conn.execute("UPDATE crypto_live_account SET stop_requested=0 WHERE id=1")
                    _event(conn, "INFO", "stopped", "Paper-Bot vollständig gestoppt.")
                    conn.commit()
                    return
                if state["status"] == "pausiert":
                    conn.close()
                    conn = None
                    _WAKE_EVENT.wait(1.0)
                    _WAKE_EVENT.clear()
                    continue
                if state["status"] not in {"läuft", "kill_switch"}:
                    conn.close()
                    return
                top_limit = int(state["top_limit"])
                min_volume = float(state["min_volume_usd"])
                poll_seconds = int(state["poll_seconds"])
                conn.close()
                conn = None

                _update_worker_phase(db_path, "Schritt 1/3: Coin-Rangliste und Tageskerzen der gewählten Märkte werden geladen.")
                markets, liquidity, errors = load_liquid_crypto_markets(
                    limit=top_limit, days=250, min_volume_usd=min_volume
                )
                _update_worker_phase(db_path, f"Schritt 2/3: {len(markets)} Märkte geladen; aktuelle Spotkurse werden abgefragt.")
                prices = fetch_spot_prices([pair for pair, _frame in markets.values()])
                if not prices:
                    raise RuntimeError("Die öffentliche Kursquelle lieferte keinen aktuellen Preis.")

                _update_worker_phase(db_path, "Schritt 3/3: Spotkurse sind da; Signale werden berechnet und das Paper-Portfolio wird aktualisiert.")
                conn = get_connection(db_path)
                # Respect controls that arrived while the public data request was
                # in flight; never execute a fresh simulated order after Stop/Pause.
                latest_state = get_crypto_live_state(conn)
                if latest_state["stop_requested"] or latest_state["status"] == "stoppt":
                    _status(conn, "gestoppt", "Paper-Bot gestoppt. Virtuelle Positionen und Verlauf bleiben gespeichert.")
                    conn.execute("UPDATE crypto_live_account SET stop_requested=0 WHERE id=1")
                    _event(conn, "INFO", "stopped", "Paper-Bot nach Kursabruf gestoppt; keine weitere Simulation ausgeführt.")
                    conn.commit()
                    conn.close()
                    return
                if latest_state["status"] == "pausiert":
                    conn.close()
                    conn = None
                    _WAKE_EVENT.wait(1.0)
                    _WAKE_EVENT.clear()
                    continue
                _process_market_cycle(conn, markets, liquidity, prices)
                if errors:
                    _event(conn, "WARN", "market_data_partial", f"{len(errors)} Märkte ohne verwertbare Candle-Daten.")
                conn.commit()
                conn.close()
                conn = None
                _WAKE_EVENT.wait(poll_seconds)
                _WAKE_EVENT.clear()
            except Exception as exc:
                if conn is None:
                    try:
                        conn = get_connection(db_path)
                    except Exception:
                        conn = None
                if conn is not None:
                    try:
                        conn.rollback()
                        state = get_crypto_live_state(conn)
                        if state.get("status") in {"läuft", "kill_switch"}:
                            _status(conn, state["status"], f"Kursabruf fehlgeschlagen: {str(exc)[:350]}. Neue Orders ausgesetzt.")
                            _event(conn, "ERROR", "market_data_error", str(exc)[:400])
                            conn.commit()
                    except Exception:
                        pass
                    finally:
                        conn.close()
                _WAKE_EVENT.wait(10.0)
                _WAKE_EVENT.clear()
    finally:
        _WAKE_EVENT.clear()
