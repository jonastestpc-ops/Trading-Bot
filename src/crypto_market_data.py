"""Read-only crypto market data adapters for CoinPaprika and Binance public APIs."""

from __future__ import annotations

import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from threading import Lock
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import pandas as pd

COINPAPRIKA_BASE = "https://api.coinpaprika.com/v1"
BINANCE_BASE = "https://data-api.binance.vision/api/v3"
REQUEST_TIMEOUT_SECONDS = 12
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_CANDLE_DAYS = 730
_JSON_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = Lock()


def _get_json(url: str, *, ttl_seconds: int = 0) -> Any:
    now = time.monotonic()
    if ttl_seconds:
        with _CACHE_LOCK:
            cached = _JSON_CACHE.get(url)
            if cached and now - cached[0] < ttl_seconds:
                return cached[1]
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "LocalPaperTradingDashboard/1.0"})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = response.read(MAX_JSON_BYTES + 1)
            if len(payload) > MAX_JSON_BYTES:
                raise ValueError("Antwort überschreitet das Größenlimit.")
            data = json.loads(payload)
            if ttl_seconds:
                with _CACHE_LOCK:
                    _JSON_CACHE[url] = (time.monotonic(), data)
            return data
        except HTTPError as exc:
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
        except (URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            last_error = exc
            if attempt == 2:
                break
        time.sleep(0.35 * (attempt + 1))
    # Include the endpoint (never its query string) so size/rate-limit failures
    # can be attributed without exposing request parameters in the UI/logs.
    endpoint = urlsplit(url)
    safe_endpoint = f"{endpoint.netloc}{endpoint.path}"
    raise RuntimeError(f"Öffentliche Marktdaten ({safe_endpoint}) nicht erreichbar: {last_error}") from last_error


def fetch_top_market_coins(limit: int = 100) -> list[dict[str, Any]]:
    """Fetch and sort currently ranked coins by USD market capitalization."""
    if limit not in {20, 50, 100}:
        raise ValueError("Limit muss 20, 50 oder 100 sein.")
    payload = _get_json(f"{COINPAPRIKA_BASE}/tickers?quotes=USD", ttl_seconds=300)
    if not isinstance(payload, list):
        raise RuntimeError("CoinPaprika lieferte kein gültiges Coin-Verzeichnis.")
    coins: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        quote = (item.get("quotes") or {}).get("USD") or {}
        try:
            market_cap = float(quote.get("market_cap") or 0)
            price = float(quote.get("price") or 0)
            volume_24h = float(quote.get("volume_24h") or 0)
            rank = int(item.get("rank") or 0)
        except (TypeError, ValueError):
            continue
        if market_cap <= 0 or price <= 0 or rank <= 0:
            continue
        coins.append({
            "coin_id": str(item.get("id", "")),
            "name": str(item.get("name", "Unbekannt")),
            "symbol": str(item.get("symbol", "")).upper(),
            "market_cap_rank": rank,
            "market_cap_usd": market_cap,
            "price_usd": price,
            "volume_24h_usd": volume_24h,
            "change_24h_pct": quote.get("percent_change_24h"),
            "last_updated": item.get("last_updated"),
        })
    coins.sort(key=lambda coin: coin["market_cap_usd"], reverse=True)
    return coins[:limit]


def _binance_symbols_by_base(bases: list[str]) -> dict[str, list[str]]:
    """Resolve selected USDT spot markets from Binance's compact price list.

    The full `exchangeInfo` response contains extensive filters for every
    market and can exceed the response cap. The price list is only symbol and
    price pairs; it is small and contains currently available spot symbols.
    Candle requests below still fetch data only for selected coins.
    """
    clean_bases = sorted({str(base).upper() for base in bases if re.fullmatch(r"[A-Z0-9]{2,20}", str(base).upper())})
    if not clean_bases:
        return {}
    payload = _get_json(f"{BINANCE_BASE}/ticker/price", ttl_seconds=1800)
    if not isinstance(payload, list):
        raise RuntimeError("Binance lieferte keine gültige Spot-Symbolübersicht.")
    listed_symbols = {
        str(item.get("symbol", "")).upper()
        for item in payload if isinstance(item, dict)
    }
    by_base: dict[str, list[str]] = {}
    for base in clean_bases:
        symbol = f"{base}USDT"
        if symbol in listed_symbols:
            by_base[base] = [symbol]
    return by_base


def fetch_daily_candles(pair: str, days: int = MAX_CANDLE_DAYS) -> pd.DataFrame:
    """Fetch closed daily OHLCV candles from Binance's public market-data host."""
    if not re.fullmatch(r"[A-Z0-9]{2,30}", pair):
        raise ValueError("Ungültiges Handelspaar.")
    if not 60 <= days <= MAX_CANDLE_DAYS:
        raise ValueError(f"Tagesumfang muss zwischen 60 und {MAX_CANDLE_DAYS} liegen.")
    query = urlencode({"symbol": pair, "interval": "1d", "limit": days + 1})
    payload = _get_json(f"{BINANCE_BASE}/klines?{query}", ttl_seconds=300)
    if not isinstance(payload, list):
        raise RuntimeError("Binance lieferte keine Candles.")
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    rows = []
    for candle in payload:
        if not isinstance(candle, list) or len(candle) < 8:
            continue
        # Ignore the current, still-forming daily bar to prevent partial-day look-ahead.
        if int(candle[6]) >= now_ms:
            continue
        rows.append({
            "timestamp": datetime.fromtimestamp(int(candle[0]) / 1000, timezone.utc).date().isoformat(),
            "open": float(candle[1]),
            "high": float(candle[2]),
            "low": float(candle[3]),
            "close": float(candle[4]),
            "volume": float(candle[5]),
            "quote_volume_usdt": float(candle[7]),
        })
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    return frame.sort_values("timestamp").reset_index(drop=True)


def fetch_spot_prices(pairs: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch current public Binance spot prices for a bounded list of pairs.

    This endpoint is public market data only. It cannot read balances or submit
    orders, and returned prices are used solely to mark the local paper book.
    """
    clean_pairs = sorted({str(pair).upper() for pair in pairs})
    if not clean_pairs or len(clean_pairs) > 100:
        raise ValueError("Für einen Kursabruf werden 1 bis 100 Handelspaare benötigt.")
    if any(not re.fullmatch(r"[A-Z0-9]{2,30}", pair) for pair in clean_pairs):
        raise ValueError("Ungültiges Handelspaar in der Kursabfrage.")
    query = urlencode({"symbols": json.dumps(clean_pairs, separators=(",", ":"))})
    payload = _get_json(f"{BINANCE_BASE}/ticker/price?{query}", ttl_seconds=5)
    if not isinstance(payload, list):
        raise RuntimeError("Binance lieferte keine gültige Spot-Kursliste.")
    fetched_at = datetime.now(timezone.utc).isoformat()
    requested = set(clean_pairs)
    result: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        pair = str(item.get("symbol", "")).upper()
        if pair not in requested:
            continue
        try:
            price = float(item.get("price"))
        except (TypeError, ValueError):
            continue
        if not (price > 0 and math.isfinite(price)):
            continue
        result[pair] = {"price": price, "fetched_at": fetched_at}
    return result


def fetch_candles_for_coins(
    coins: list[dict[str, Any]], days: int = MAX_CANDLE_DAYS
) -> tuple[dict[str, tuple[str, pd.DataFrame]], dict[str, str]]:
    """Fetch available USDT spot markets with a bounded worker pool and report gaps."""
    pair_map = _binance_symbols_by_base([coin["symbol"] for coin in coins])
    symbol_counts: dict[str, int] = {}
    for coin in coins:
        symbol_counts[coin["symbol"]] = symbol_counts.get(coin["symbol"], 0) + 1
    pairs: dict[str, str] = {}
    errors: dict[str, str] = {}
    for coin in coins:
        symbol, key = coin["symbol"], coin["coin_id"]
        if symbol_counts.get(symbol, 0) > 1:
            errors[key] = "Ticker ist im Top-100-Verzeichnis nicht eindeutig."
            continue
        matches = pair_map.get(symbol, [])
        if not matches:
            errors[key] = "Kein handelbares Binance-USDT-Spotpaar gefunden."
            continue
        pairs[key] = matches[0]
    results: dict[str, tuple[str, pd.DataFrame]] = {}
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="crypto-market") as pool:
        futures = {pool.submit(fetch_daily_candles, pair, days): (coin_id, pair) for coin_id, pair in pairs.items()}
        for future in as_completed(futures):
            coin_id, pair = futures[future]
            try:
                frame = future.result()
                if frame.empty:
                    errors[coin_id] = "Keine abgeschlossenen Tageskerzen verfügbar."
                else:
                    results[coin_id] = (pair, frame)
            except Exception as exc:  # Each market should fail independently.
                errors[coin_id] = str(exc)[:240]
    return results, errors
