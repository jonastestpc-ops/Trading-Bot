from __future__ import annotations

import pandas as pd

import src.crypto_scanner as scanner


def test_liquid_market_loader_excludes_stablecoins_and_low_volume(monkeypatch):
    coins = [
        {"coin_id": "btc-bitcoin", "symbol": "BTC", "volume_24h_usd": 20_000_000},
        {"coin_id": "usd-tether", "symbol": "USDT", "volume_24h_usd": 80_000_000_000},
        {"coin_id": "small-coin", "symbol": "SMOL", "volume_24h_usd": 99_000},
    ]
    candles = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=60, freq="D", tz="UTC"),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000.0,
    })
    monkeypatch.setattr(scanner, "fetch_top_market_coins", lambda limit: coins)

    def fake_fetch(selected, days):
        assert [coin["coin_id"] for coin in selected] == ["btc-bitcoin"]
        assert days == 730
        return {"btc-bitcoin": ("BTCUSDT", candles)}, {}

    monkeypatch.setattr(scanner, "fetch_candles_for_coins", fake_fetch)
    markets, liquidity, errors = scanner.load_liquid_crypto_markets(limit=50, days=730)

    assert list(markets) == ["btc-bitcoin"]
    assert liquidity == {"btc-bitcoin": 20_000_000.0}
    assert errors == {}


def test_liquidity_loader_rejects_bad_limits_before_network(monkeypatch):
    def fail_if_called(**kwargs):
        raise AssertionError("network function must not run")

    monkeypatch.setattr(scanner, "fetch_top_market_coins", fail_if_called)
    try:
        scanner.load_liquid_crypto_markets(limit=10, days=730)
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "Limit" in str(exc)
