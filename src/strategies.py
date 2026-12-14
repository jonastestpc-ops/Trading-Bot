from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from .features import add_basic_features


@dataclass
class SignalResult:
    signal: str  # BUY | SELL | HOLD
    reason: str
    details: dict[str, Any]


def _hold(reason: str, **details: Any) -> SignalResult:
    return SignalResult("HOLD", reason, details)


def buy_and_hold_signal(df: pd.DataFrame, i: int, has_position: bool) -> SignalResult:
    # Buys once at first opportunity, then holds.
    if i < 0 or i >= len(df):
        return _hold("Ungueltiger Index.")
    if not has_position:
        return SignalResult("BUY", "Buy-and-Hold: Einstieg beim ersten verfuegbaren Zeitpunkt (Simulation).", {"index": i})
    return _hold("Buy-and-Hold: Position wird gehalten.", index=i)


def sma_crossover_signal(
    df: pd.DataFrame,
    i: int,
    has_position: bool,
    short_window: int = 10,
    long_window: int = 30,
    features: pd.DataFrame | None = None,
) -> SignalResult:
    if short_window <= 0 or long_window <= 0:
        return _hold("Ungueltige SMA-Fenster.")
    if short_window >= long_window:
        return _hold("Kurzfenster muss kleiner als Langfenster sein.")
    feat = features if features is not None else add_basic_features(df, short_window=short_window, long_window=long_window)
    if i < 1 or i >= len(feat):
        return _hold("Nicht genug Daten fuer SMA-Signal.", index=i)
    row = feat.iloc[i]
    prev = feat.iloc[i - 1]
    if pd.isna(row["sma_short"]) or pd.isna(row["sma_long"]) or pd.isna(prev["sma_short"]) or pd.isna(prev["sma_long"]):
        return _hold(
            "Nicht genug Historie fuer beide SMAs (Warte auf vollstaendige Fenster).",
            index=i,
            short_window=short_window,
            long_window=long_window,
        )

    prev_diff = float(prev["sma_short"] - prev["sma_long"])
    curr_diff = float(row["sma_short"] - row["sma_long"])
    crossed_up = prev_diff <= 0 and curr_diff > 0
    crossed_down = prev_diff >= 0 and curr_diff < 0

    details = {
        "index": i,
        "close": float(row["close"]),
        "sma_short": float(row["sma_short"]),
        "sma_long": float(row["sma_long"]),
        "prev_diff": prev_diff,
        "curr_diff": curr_diff,
    }
    if crossed_up and not has_position:
        return SignalResult("BUY", "SMA-Crossover: kurzer SMA kreuzt ueber langen SMA (bullisches Signal).", details)
    if crossed_down and has_position:
        return SignalResult("SELL", "SMA-Crossover: kurzer SMA kreuzt unter langen SMA (Exit-Signal).", details)
    if has_position:
        return _hold("SMA-Crossover: kein Exit-Kreuz, Position bleibt bestehen.", **details)
    return _hold("SMA-Crossover: kein Einstiegskreuz.", **details)
