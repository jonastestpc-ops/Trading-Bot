"""Refresh built-in daily OHLCV examples from Yahoo Finance's public chart feed.

This is a convenience downloader for local paper-trading examples, not a
trading feed. The endpoint is unofficial, may be rate-limited, and can change.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.data_validation import validate_price_dataframe
from src.sample_markets import SAMPLE_MARKETS

START = datetime(2020, 1, 1, tzinfo=timezone.utc)
END = datetime.now(timezone.utc)
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
OUT_DIR = ROOT / "data" / "samples"


def fetch_daily(symbol: str) -> pd.DataFrame:
    query = urlencode({
        "period1": int(START.timestamp()),
        "period2": int(END.timestamp()),
        "interval": "1d",
        "events": "history",
        "includeAdjustedClose": "true",
    })
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}"
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; PaperTradingSamples/1.0)"})
    with urlopen(request, timeout=25) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError(f"Antwort für {symbol} überschreitet das Limit.")
    payload = json.loads(raw)
    chart = payload.get("chart", {})
    if chart.get("error"):
        raise ValueError(str(chart["error"]))
    results = chart.get("result") or []
    if not results:
        raise ValueError("Die Datenquelle lieferte keine Kurszeilen.")

    result = results[0]
    quote = result["indicators"]["quote"][0]
    timestamps = result.get("timestamp") or []
    rows = []
    for index, timestamp in enumerate(timestamps):
        values = {name: quote.get(name, [None] * len(timestamps))[index] for name in ("open", "high", "low", "close", "volume")}
        if any(value is None for value in values.values()):
            continue
        values["timestamp"] = datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()
        rows.append(values)

    frame = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    checked = validate_price_dataframe(frame)
    if not checked.ok:
        raise ValueError("Datenprüfung fehlgeschlagen: " + " ".join(checked.errors))
    return checked.df


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    for symbol, (_label, filename) in SAMPLE_MARKETS.items():
        path = OUT_DIR / filename
        try:
            frame = fetch_daily(symbol)
            frame.to_csv(path, index=False, date_format="%Y-%m-%d", float_format="%.10g")
            print(f"{symbol}: {len(frame)} Tageszeilen -> {path.relative_to(ROOT)}")
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError, IndexError) as exc:
            failures.append(f"{symbol}: {exc}")
            print(f"FEHLER {symbol}: {exc}", file=sys.stderr)
        time.sleep(0.25)

    if failures:
        print("\nNicht aktualisierte Märkte:\n- " + "\n- ".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
