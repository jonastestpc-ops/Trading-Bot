from __future__ import annotations

import pandas as pd


def add_basic_features(df: pd.DataFrame, short_window: int = 10, long_window: int = 30) -> pd.DataFrame:
    """Create features using only information available up to each row.
    Rolling calculations are backward-looking by default (no centered windows).
    """
    if df.empty:
        return df.copy()
    out = df.copy().sort_values("timestamp").reset_index(drop=True)
    close = out["close"].astype(float)

    out["return_1"] = close.pct_change().fillna(0.0)
    out["sma_short"] = close.rolling(window=short_window, min_periods=short_window).mean()
    out["sma_long"] = close.rolling(window=long_window, min_periods=long_window).mean()
    out["sma_diff"] = (out["sma_short"] - out["sma_long"]) / out["sma_long"]
    out["volatility_10"] = out["return_1"].rolling(window=10, min_periods=10).std()
    out["momentum_5"] = close.pct_change(5)
    out["volume_change_1"] = out["volume"].astype(float).pct_change().replace([float("inf"), float("-inf")], 0.0).fillna(0.0)

    # Target for ML: next-step direction (uses future close only as label during training dataset creation)
    out["target_up_next"] = (close.shift(-1) > close).astype(int)
    return out


def ml_feature_columns() -> list[str]:
    return ["return_1", "sma_diff", "volatility_10", "momentum_5", "volume_change_1"]
