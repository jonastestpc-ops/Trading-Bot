from __future__ import annotations

import sqlite3
from threading import Event
import time

import pandas as pd
import pytest

import src.crypto_market_data as market_data
import src.crypto_paper_live as live


def indicators_frame() -> pd.DataFrame:
    ts = pd.Timestamp.now(tz="UTC").floor("D") - pd.Timedelta(days=1)
    return pd.DataFrame([{
        "timestamp": ts, "close": 100.0, "sma_20": 99.0, "sma_50": 98.0,
        "macd_hist": 0.5, "macd_hist_pct": 0.005, "rsi_14": 55.0,
        "volume_ratio_20d": 1.0, "atr_14": 1.0, "sma_gap_20": 0.01,
    }])


def make_conn():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    live.init_crypto_live_db(conn)
    conn.execute("UPDATE crypto_live_account SET status='läuft' WHERE id=1")
    conn.commit()
    return conn


def test_public_spot_price_fetch_validates_and_returns_timestamp(monkeypatch):
    monkeypatch.setattr(market_data, "_get_json", lambda url, ttl_seconds=0: [{"symbol": "BTCUSDT", "price": "70000.5"}])
    result = market_data.fetch_spot_prices(["BTCUSDT"])
    assert result["BTCUSDT"]["price"] == 70000.5
    assert result["BTCUSDT"]["fetched_at"].endswith("+00:00")
    with pytest.raises(ValueError, match="Ungültiges Handelspaar"):
        market_data.fetch_spot_prices(["BTC/USDT?bad"])


def test_pair_lookup_uses_compact_price_endpoint_and_only_selected_bases(monkeypatch):
    requested_urls = []

    def fake_json(url, ttl_seconds=0):
        requested_urls.append(url)
        return [
            {"symbol": "BTCUSDT", "price": "70000"},
            {"symbol": "ETHUSDT", "price": "3500"},
            {"symbol": "DOGEEUR", "price": "0.1"},
        ]

    monkeypatch.setattr(market_data, "_get_json", fake_json)
    result = market_data._binance_symbols_by_base(["BTC", "ETH", "NOPE"])
    assert result == {"BTC": ["BTCUSDT"], "ETH": ["ETHUSDT"]}
    assert len(requested_urls) == 1
    assert requested_urls[0].endswith("/ticker/price")
    assert "exchangeInfo" not in requested_urls[0]


def test_market_cycle_opens_once_marks_current_price_and_triggers_stop(monkeypatch):
    conn = make_conn()
    monkeypatch.setattr(live, "add_crypto_indicators", lambda candles: indicators_frame())
    monkeypatch.setattr(live, "_exit_signal", lambda latest: False)
    markets = {"btc-bitcoin": ("BTCUSDT", pd.DataFrame({"timestamp": [pd.Timestamp.now(tz="UTC")]}))}
    quotes = {"BTCUSDT": {"price": 100.0, "fetched_at": pd.Timestamp.now(tz="UTC").isoformat()}}

    live._process_market_cycle(conn, markets, {"btc-bitcoin": 10_000_000}, quotes)
    live._process_market_cycle(conn, markets, {"btc-bitcoin": 10_000_000}, quotes)
    trades = live.list_crypto_live_trades(conn)
    positions = live.list_crypto_live_positions(conn)
    assert len(trades) == 1
    assert trades[0]["side"] == "BUY"
    assert trades[0]["mode"] == "paper"
    assert len(positions) == 1
    assert positions[0]["pair"] == "BTCUSDT"

    quotes["BTCUSDT"]["price"] = positions[0]["stop_price"] - 0.5
    live._process_market_cycle(conn, markets, {"btc-bitcoin": 10_000_000}, quotes)
    trades = live.list_crypto_live_trades(conn)
    assert [row["side"] for row in trades] == ["SELL", "BUY"]
    assert not live.list_crypto_live_positions(conn)
    conn.close()


def test_controls_pause_resume_and_stop_only_change_local_status():
    conn = make_conn()
    live.pause_crypto_live_paper(conn)
    assert live.get_crypto_live_state(conn)["status"] == "pausiert"
    live.resume_crypto_live_paper(conn)
    assert live.get_crypto_live_state(conn)["status"] == "läuft"
    live.stop_crypto_live_paper(conn)
    state = live.get_crypto_live_state(conn)
    assert state["status"] == "gestoppt"
    assert state["stop_requested"] == 0
    conn.close()


def test_single_live_start_action_launches_or_resumes_the_complete_worker():
    from src.app import _live_start_available

    assert _live_start_available("bereit", False)
    assert _live_start_available("gestoppt", False)
    assert _live_start_available("pausiert", True)
    assert _live_start_available("pausiert", False)
    assert not _live_start_available("läuft", True)
    assert not _live_start_available("stoppt", False)


def test_dashboard_status_requires_fresh_data_for_green():
    from datetime import datetime, timedelta, timezone

    from src.app import _crypto_live_display_state

    now = datetime.now(timezone.utc)
    running = {"status": "läuft", "status_reason": "Kurse aktualisiert", "poll_seconds": 30,
               "last_price_update_utc": (now - timedelta(seconds=12)).isoformat()}
    assert _crypto_live_display_state(running, now)["tone"] == "ok"
    running["status_reason"] = "Kursabruf fehlgeschlagen: Antwort überschreitet das Größenlimit. Neue Orders ausgesetzt."
    assert _crypto_live_display_state(running, now)["tone"] == "error"
    running["status_reason"] = "Kurse aktualisiert"
    running["last_price_update_utc"] = (now - timedelta(minutes=5)).isoformat()
    result = _crypto_live_display_state(running, now)
    assert result["tone"] == "error"
    assert result["fresh"] is False


def test_background_worker_starts_pauses_and_stops_without_network(tmp_path, monkeypatch):
    candles = pd.DataFrame({"timestamp": [pd.Timestamp.now(tz="UTC")]})
    monkeypatch.setattr(live, "load_liquid_crypto_markets", lambda **kwargs: ({"btc": ("BTCUSDT", candles)}, {"btc": 10_000_000}, {}))
    monkeypatch.setattr(live, "fetch_spot_prices", lambda pairs: {"BTCUSDT": {"price": 100.0, "fetched_at": pd.Timestamp.now(tz="UTC").isoformat()}})
    monkeypatch.setattr(live, "add_crypto_indicators", lambda frame: indicators_frame())
    monkeypatch.setattr(live, "_exit_signal", lambda latest: False)
    db_path = tmp_path / "live.db"
    conn = live.get_connection(db_path)
    live.init_crypto_live_db(conn)
    conn.close()

    assert live.start_crypto_live_paper(db_path, top_limit=20, min_volume_usd=1_000_000, poll_seconds=15)
    deadline = time.monotonic() + 5
    count = 0
    while time.monotonic() < deadline:
        conn = live.get_connection(db_path)
        count = len(live.list_crypto_live_trades(conn))
        conn.close()
        if count:
            break
        Event().wait(0.02)
    assert count == 1

    conn = live.get_connection(db_path)
    live.pause_crypto_live_paper(conn)
    conn.commit()
    assert live.get_crypto_live_state(conn)["status"] == "pausiert"
    live.stop_crypto_live_paper(conn)
    conn.commit()
    conn.close()

    deadline = time.monotonic() + 5
    while live.worker_is_alive() and time.monotonic() < deadline:
        Event().wait(0.02)
    conn = live.get_connection(db_path)
    assert live.get_crypto_live_state(conn)["status"] == "gestoppt"
    conn.close()
