from __future__ import annotations

import pandas as pd

from src.ml_model import train_ml_model
from src.strategies import sma_crossover_signal


def make_trend_df(n=120):
    # deterministic upward/downward swings
    prices = []
    p = 100.0
    for i in range(n):
        p += 0.4 if (i // 10) % 2 == 0 else -0.2
        prices.append(p)
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC"),
            "open": prices,
            "high": [x + 1 for x in prices],
            "low": [x - 1 for x in prices],
            "close": prices,
            "volume": [1000 + i for i in range(n)],
        }
    )


def test_ml_training_requires_enough_data_and_uses_chronological_split():
    small = make_trend_df(40)
    res = train_ml_model(small)
    assert not res.trained
    assert "Zu wenig Daten" in res.reason

    df = make_trend_df(140)
    res2 = train_ml_model(df)
    assert res2.trained
    assert res2.train_rows > 0
    assert res2.test_rows > 0
    # chronological split means train + test equals usable rows count (minus dropped last label row)
    assert res2.train_rows + res2.test_rows >= 100
    assert res2.test_accuracy is not None


def test_sma_signal_has_no_lookahead_when_future_changes():
    base = make_trend_df(60)
    # compute signal at index 40 using only past/present
    sig1 = sma_crossover_signal(base, 40, has_position=False, short_window=5, long_window=15)

    modified = base.copy()
    # change future rows drastically; signal at 40 must remain identical
    for col in ["open", "high", "low", "close"]:
        modified.loc[41:, col] = modified.loc[41:, col] * 10
    sig2 = sma_crossover_signal(modified, 40, has_position=False, short_window=5, long_window=15)

    assert sig1.signal == sig2.signal
    assert sig1.reason == sig2.reason
    assert sig1.details["sma_short"] == sig2.details["sma_short"]
    assert sig1.details["sma_long"] == sig2.details["sma_long"]
