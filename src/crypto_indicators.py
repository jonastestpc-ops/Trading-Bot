"""Backward-looking technical features and compact signal explanations."""

from __future__ import annotations

import numpy as np
import pandas as pd

FEATURE_COLUMNS = [
    "return_1d", "return_7d", "sma_gap_20", "sma_gap_50",
    "rsi_14", "macd_hist_pct", "volatility_20d", "volume_ratio_20d",
]


def add_crypto_indicators(candles: pd.DataFrame) -> pd.DataFrame:
    """Calculate indicators only from the current and prior completed candles."""
    if candles.empty:
        return candles.copy()
    out = candles.copy().sort_values("timestamp").reset_index(drop=True)
    close = pd.to_numeric(out["close"], errors="coerce").astype(float)
    volume = pd.to_numeric(out["volume"], errors="coerce").astype(float)

    out["return_1d"] = close.pct_change()
    out["return_7d"] = close.pct_change(7)
    out["sma_20"] = close.rolling(20, min_periods=20).mean()
    out["sma_50"] = close.rolling(50, min_periods=50).mean()
    out["sma_200"] = close.rolling(200, min_periods=200).mean()
    out["sma_gap_20"] = close / out["sma_20"] - 1.0
    out["sma_gap_50"] = close / out["sma_50"] - 1.0

    delta = close.diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    relative_strength = avg_gain / avg_loss.replace(0, np.nan)
    out["rsi_14"] = 100.0 - (100.0 / (1.0 + relative_strength))
    out.loc[(avg_loss == 0) & (avg_gain > 0), "rsi_14"] = 100.0
    out.loc[(avg_loss == 0) & (avg_gain == 0), "rsi_14"] = 50.0

    ema_12 = close.ewm(span=12, min_periods=12, adjust=False).mean()
    ema_26 = close.ewm(span=26, min_periods=26, adjust=False).mean()
    out["macd"] = ema_12 - ema_26
    out["macd_signal"] = out["macd"].ewm(span=9, min_periods=9, adjust=False).mean()
    out["macd_hist"] = out["macd"] - out["macd_signal"]
    out["macd_hist_pct"] = out["macd_hist"] / close

    high = pd.to_numeric(out["high"], errors="coerce").astype(float)
    low = pd.to_numeric(out["low"], errors="coerce").astype(float)
    previous_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()], axis=1
    ).max(axis=1)
    out["atr_14"] = true_range.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()

    out["volatility_20d"] = out["return_1d"].rolling(20, min_periods=20).std() * np.sqrt(365.0)
    prior_volume_average = volume.shift(1).rolling(20, min_periods=20).mean()
    out["volume_ratio_20d"] = volume / prior_volume_average.replace(0, np.nan)
    out[FEATURE_COLUMNS] = out[FEATURE_COLUMNS].replace([np.inf, -np.inf], np.nan)
    return out


def technical_score(latest: pd.Series) -> float:
    """Return a bounded, deliberately simple confirmation score in [-1, 1]."""
    close = float(latest.get("close", np.nan))
    sma20 = float(latest.get("sma_20", np.nan))
    sma50 = float(latest.get("sma_50", np.nan))
    macd_hist = float(latest.get("macd_hist_pct", np.nan))
    rsi = float(latest.get("rsi_14", np.nan))
    trend = 0.0
    if np.isfinite(close) and np.isfinite(sma20) and np.isfinite(sma50):
        if close > sma20 > sma50:
            trend = 1.0
        elif close < sma20 < sma50:
            trend = -1.0
    macd = float(np.sign(macd_hist)) if np.isfinite(macd_hist) else 0.0
    rsi_signal = 0.0
    if np.isfinite(rsi):
        if 52.0 <= rsi <= 70.0:
            rsi_signal = 1.0
        elif 30.0 <= rsi < 48.0:
            rsi_signal = -1.0
    return float(np.clip(0.50 * trend + 0.30 * macd + 0.20 * rsi_signal, -1.0, 1.0))


def explain_indicators(latest: pd.Series, p_up: float | None = None) -> str:
    parts: list[str] = []
    if p_up is not None:
        parts.append(f"ML: P↑ {p_up:.0%}, P↓ {1-p_up:.0%}")
    rsi = latest.get("rsi_14")
    if pd.notna(rsi):
        parts.append(f"RSI14 {float(rsi):.1f}")
    close, sma20, sma50 = latest.get("close"), latest.get("sma_20"), latest.get("sma_50")
    if pd.notna(close) and pd.notna(sma20) and pd.notna(sma50):
        if close > sma20 > sma50:
            parts.append("Kurs > SMA20 > SMA50")
        elif close < sma20 < sma50:
            parts.append("Kurs < SMA20 < SMA50")
        else:
            parts.append("SMA-Trend gemischt")
    hist = latest.get("macd_hist_pct")
    if pd.notna(hist):
        parts.append("MACD positiv" if hist > 0 else "MACD negativ" if hist < 0 else "MACD neutral")
    volume_ratio = latest.get("volume_ratio_20d")
    if pd.notna(volume_ratio):
        parts.append(f"Volumen {float(volume_ratio):.1f}× 20-Tage-Mittel")
    return "; ".join(parts) or "Zu wenig abgeschlossene Historie für Indikatoren."
