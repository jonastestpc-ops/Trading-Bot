from __future__ import annotations

from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REQUIRED_COLUMNS = {"timestamp", "open", "high", "low", "close", "volume"}
MAX_CSV_BYTES = 20 * 1024 * 1024
MAX_DATA_ROWS = 50_000
COLUMN_ALIASES = {
    "date": "timestamp",
    "datetime": "timestamp",
    "time": "timestamp",
}


@dataclass
class ValidationResult:
    df: pd.DataFrame
    errors: list[str]
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0 and not self.df.empty


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    renamed = {c: COLUMN_ALIASES.get(str(c).strip().lower(), str(c).strip().lower()) for c in df.columns}
    return df.rename(columns=renamed)


def validate_price_dataframe(df_raw: pd.DataFrame) -> ValidationResult:
    errors: list[str] = []
    warnings: list[str] = []
    if df_raw is None or df_raw.empty:
        return ValidationResult(pd.DataFrame(), ["Die CSV-Datei enthaelt keine Datenzeilen."], warnings)
    if len(df_raw) > MAX_DATA_ROWS:
        return ValidationResult(pd.DataFrame(), [f"Die Datei überschreitet das Limit von {MAX_DATA_ROWS:,} Kurszeilen."], warnings)

    df = _normalize_columns(df_raw.copy())
    missing = sorted(REQUIRED_COLUMNS - set(df.columns))
    if missing:
        errors.append(
            "Fehlende Pflichtspalten: " + ", ".join(missing) + ". Erwartet werden u. a. timestamp/date, open, high, low, close, volume."
        )
        return ValidationResult(pd.DataFrame(), errors, warnings)

    # Keep only required columns in stable order (extra columns are allowed but ignored)
    df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()

    # Parse timestamps
    ts = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
    bad_ts = int(ts.isna().sum())
    if bad_ts:
        errors.append(f"{bad_ts} Zeitstempel konnten nicht gelesen werden. Bitte ISO-Datum/Zeit oder ein gaengiges Datumsformat verwenden.")
    df["timestamp"] = ts

    # Numeric columns
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
        finite = np.isfinite(df[col].to_numpy(dtype=float, na_value=np.nan))
        df.loc[~finite, col] = np.nan

    nan_counts = {col: int(df[col].isna().sum()) for col in ["timestamp", "open", "high", "low", "close", "volume"]}
    missing_value_cols = [c for c, n in nan_counts.items() if n > 0 and c != "timestamp"]
    if missing_value_cols:
        errors.append(
            "Fehlende oder nicht numerische Werte in: "
            + ", ".join(f"{c} ({nan_counts[c]})" for c in missing_value_cols)
            + "."
        )

    # Drop rows that are completely unusable for further checks but keep errors above
    work = df.dropna(subset=["timestamp", "open", "high", "low", "close", "volume"]).copy()
    if work.empty and not errors:
        errors.append("Nach der Pruefung sind keine gueltigen Datenzeilen uebrig.")
        return ValidationResult(pd.DataFrame(), errors, warnings)

    if not work.empty:
        # Duplicates and sorting
        dup_count = int(work["timestamp"].duplicated().sum())
        if dup_count:
            errors.append(f"{dup_count} doppelte Zeitstempel gefunden. Bitte eindeutige Zeitpunkte liefern.")

        if not work["timestamp"].is_monotonic_increasing:
            warnings.append("Zeitstempel waren nicht sortiert und wurden aufsteigend sortiert.")
            work = work.sort_values("timestamp").reset_index(drop=True)
        else:
            work = work.reset_index(drop=True)

        # Value checks
        non_positive_price = (work[["open", "high", "low", "close"]] <= 0).any(axis=1)
        if int(non_positive_price.sum()) > 0:
            errors.append(f"{int(non_positive_price.sum())} Zeilen enthalten nicht-positive Preise (open/high/low/close).")

        negative_volume = work["volume"] < 0
        if int(negative_volume.sum()) > 0:
            errors.append(f"{int(negative_volume.sum())} Zeilen enthalten negatives Volumen.")

        bad_high_low = work["high"] < work["low"]
        if int(bad_high_low.sum()) > 0:
            errors.append(f"{int(bad_high_low.sum())} Zeilen haben high < low.")

        outside_range = (work["high"] < work[["open", "close"]].max(axis=1)) | (
            work["low"] > work[["open", "close"]].min(axis=1)
        )
        if int(outside_range.sum()) > 0:
            errors.append(
                f"{int(outside_range.sum())} Zeilen sind inkonsistent (open/close ausserhalb des high/low-Bereichs)."
            )

    # Keep validated/sorted frame (even if errors exist, useful for preview)
    if not work.empty:
        work = work.reset_index(drop=True)
    return ValidationResult(work, errors, warnings)


def load_and_validate_csv(file_like_or_path: Any) -> ValidationResult:
    try:
        if hasattr(file_like_or_path, "read"):
            size = getattr(file_like_or_path, "size", None)
            if size is not None and size > MAX_CSV_BYTES:
                raise ValueError(f"CSV-Datei ist größer als {MAX_CSV_BYTES // (1024 * 1024)} MB.")
            # Streamlit UploadedFile or file-like
            content = file_like_or_path.read()
            if isinstance(content, bytes):
                if len(content) > MAX_CSV_BYTES:
                    raise ValueError(f"CSV-Datei ist größer als {MAX_CSV_BYTES // (1024 * 1024)} MB.")
                content = content.decode("utf-8-sig")
            elif len(content.encode("utf-8")) > MAX_CSV_BYTES:
                raise ValueError(f"CSV-Datei ist größer als {MAX_CSV_BYTES // (1024 * 1024)} MB.")
            df = pd.read_csv(StringIO(content))
        else:
            path = Path(file_like_or_path)
            if path.stat().st_size > MAX_CSV_BYTES:
                raise ValueError(f"CSV-Datei ist größer als {MAX_CSV_BYTES // (1024 * 1024)} MB.")
            df = pd.read_csv(file_like_or_path)
    except Exception as exc:
        return ValidationResult(pd.DataFrame(), [f"CSV konnte nicht gelesen werden: {exc}"], [])

    return validate_price_dataframe(df)
