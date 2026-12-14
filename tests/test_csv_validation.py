from __future__ import annotations

import pandas as pd
import pytest

from src.data_validation import validate_price_dataframe


def make_df():
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2024-01-01", periods=5, freq="D"),
            "open": [100, 101, 102, 103, 104],
            "high": [101, 102, 103, 104, 105],
            "low": [99, 100, 101, 102, 103],
            "close": [100.5, 101.5, 102.5, 103.5, 104.5],
            "volume": [1000, 1100, 1200, 1300, 1400],
        }
    )


def test_validate_accepts_valid_csv_dataframe():
    res = validate_price_dataframe(make_df())
    assert res.ok
    assert len(res.df) == 5
    assert list(res.df.columns) == ["timestamp", "open", "high", "low", "close", "volume"]


def test_validate_rejects_missing_columns():
    df = make_df().drop(columns=["close"])
    res = validate_price_dataframe(df)
    assert not res.ok
    assert any("Fehlende Pflichtspalten" in e for e in res.errors)


def test_validate_rejects_bad_timestamps_and_missing_values():
    df = make_df()
    df["timestamp"] = df["timestamp"].astype(object)
    df.loc[1, "timestamp"] = "not-a-date"
    df.loc[2, "close"] = None
    res = validate_price_dataframe(df)
    assert not res.ok
    assert any("Zeitstempel" in e for e in res.errors)
    assert any("Fehlende oder nicht numerische Werte" in e for e in res.errors)


def test_validate_rejects_duplicates_non_positive_and_inconsistent_rows():
    df = make_df()
    df.loc[2, "timestamp"] = df.loc[1, "timestamp"]  # duplicate
    df.loc[3, "low"] = -1  # non-positive
    df.loc[4, "open"] = 200  # outside high/low range
    res = validate_price_dataframe(df)
    assert not res.ok
    joined = " | ".join(res.errors)
    assert "doppelte Zeitstempel" in joined
    assert "nicht-positive Preise" in joined
    assert "inkonsistent" in joined


def test_validate_rejects_infinite_market_values():
    df = make_df()
    df["high"] = df["high"].astype(float)
    df.loc[0, "high"] = float("inf")
    res = validate_price_dataframe(df)
    assert not res.ok
    assert any("high" in e and "nicht numerische" in e for e in res.errors)
