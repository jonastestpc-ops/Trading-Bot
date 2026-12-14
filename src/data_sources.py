from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.request import urlopen

import pandas as pd

from .data_validation import load_and_validate_csv, validate_price_dataframe


@dataclass
class MarketDataResult:
    df: pd.DataFrame
    source_label: str
    symbol: str
    status: str  # ok | stale | missing | error
    message: str
    last_timestamp: pd.Timestamp | None


def _result(df: pd.DataFrame, source: str, symbol: str, status: str, message: str) -> MarketDataResult:
    last_ts = None
    if not df.empty and "timestamp" in df.columns:
        last_ts = pd.to_datetime(df["timestamp"].iloc[-1], utc=True)
    return MarketDataResult(df=df, source_label=source, symbol=symbol, status=status, message=message, last_timestamp=last_ts)


def load_csv_source(path_or_file: Any, symbol: str = "CSV") -> MarketDataResult:
    res = load_and_validate_csv(path_or_file)
    if not res.ok:
        msg = "CSV-Validierung fehlgeschlagen: " + " ".join(res.errors)
        return _result(res.df, "CSV-Upload", symbol, "error", msg)
    warn = (" Hinweise: " + " ".join(res.warnings)) if res.warnings else ""
    return _result(res.df, "CSV-Upload (lokal)", symbol, "ok", "CSV erfolgreich geladen und validiert." + warn)


def load_sample_source(sample_path: str | Path = "data/sample_prices.csv", symbol: str = "SAMPLE") -> MarketDataResult:
    path = Path(sample_path)
    if not path.exists():
        return _result(pd.DataFrame(), f"Beispieldatei ({path})", symbol, "missing", "Beispieldatei wurde nicht gefunden.")
    res = load_and_validate_csv(path)
    if not res.ok:
        return _result(res.df, f"Beispieldatei ({path})", symbol, "error", "Beispieldatei ist ungueltig: " + " ".join(res.errors))
    return _result(res.df, f"Beispieldatei ({path})", symbol, "ok", "Beispieldaten geladen.")


def load_public_source(symbol: str, days: int = 180) -> MarketDataResult:
    """Optional public source without API key (Stooq CSV endpoint).
    This may fail due to network restrictions or unavailable symbols; failures are handled gracefully.
    """
    symbol = (symbol or "").strip().upper()
    if not symbol:
        return _result(pd.DataFrame(), "Oeffentliche Quelle (Stooq)", symbol, "error", "Kein Symbol angegeben.")

    # Stooq uses lowercase symbols; for US stocks often suffix .us (user may provide either).
    stooq_symbol = symbol.lower()
    url = f"https://stooq.com/q/d/l/sss={stooq_symbol}&i=d"
    try:
        # Bound both wait time and response size for an optional third-party feed.
        with urlopen(url, timeout=10) as response:
            payload = response.read(10 * 1024 * 1024 + 1)
        if len(payload) > 10 * 1024 * 1024:
            raise ValueError("Antwort der Kursquelle überschreitet das Limit von 10 MB.")
        df = pd.read_csv(BytesIO(payload))
    except Exception as exc:
        return _result(
            pd.DataFrame(),
            "Oeffentliche Quelle (Stooq, ohne API-Key)",
            symbol,
            "missing",
            f"Oeffentliche Datenquelle nicht erreichbar oder nicht nutzbar: {exc}",
        )

    if df is None or df.empty:
        return _result(
            pd.DataFrame(),
            "Oeffentliche Quelle (Stooq, ohne API-Key)",
            symbol,
            "missing",
            "Keine Daten von der oeffentlichen Quelle erhalten. Symbol pruefen (z. B. 'aapl.us') oder CSV verwenden.",
        )

    # Stooq columns: Date,Open,High,Low,Close,Volume
    rename = {"Date": "timestamp", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    df = df.rename(columns=rename)
    validated = validate_price_dataframe(df)
    if not validated.ok:
        return _result(
            validated.df,
            "Oeffentliche Quelle (Stooq, ohne API-Key)",
            symbol,
            "error",
            "Daten von der oeffentlichen Quelle konnten nicht validiert werden: " + " ".join(validated.errors),
        )

    out = validated.df.copy()
    if days and len(out) > 0:
        cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)
        filtered = out[out["timestamp"] >= cutoff]
        if not filtered.empty:
            out = filtered.reset_index(drop=True)

    # Stooq daily data is typically delayed/end-of-day; mark as delayed/historical.
    msg = "Oeffentliche Daten geladen (ohne API-Key). Hinweis: Daten koennen verzoegert/historisch sein."
    if validated.warnings:
        msg += " Hinweise: " + " ".join(validated.warnings)
    return _result(out, "Oeffentliche Quelle (Stooq, ohne API-Key)", symbol, "ok", msg)


def evaluate_data_freshness(last_timestamp: pd.Timestamp | None, max_age_minutes: int) -> tuple[bool, str]:
    if last_timestamp is None:
        return False, "Kein letzter Kurszeitpunkt vorhanden."
    now = datetime.now(timezone.utc)
    ts = last_timestamp.to_pydatetime()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age = now - ts.astimezone(timezone.utc)
    if age > timedelta(minutes=max_age_minutes):
        mins = int(age.total_seconds() // 60)
        return False, f"Daten sind veraltet (Alter ca. {mins} Minuten). Letzter Zeitpunkt: {ts.isoformat()}."
    mins = int(age.total_seconds() // 60)
    return True, f"Datenzeitpunkt aktuell genug (Alter ca. {mins} Minuten)."
