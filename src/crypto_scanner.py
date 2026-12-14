"""Top-market-cap crypto scanner, feature ranking and per-coin ML evaluation."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .crypto_indicators import add_crypto_indicators, explain_indicators, technical_score
from .crypto_market_data import fetch_candles_for_coins, fetch_top_market_coins
from .crypto_ml import forecast_crypto

STABLECOIN_SYMBOLS = {
    "USDT", "USDC", "USDE", "DAI", "FDUSD", "TUSD", "PYUSD", "USDS", "USDD",
    "USDE", "USDP", "FRAX", "GUSD", "EURC", "EURS", "USTC",
}


def load_liquid_crypto_markets(
    limit: int = 50,
    days: int = 730,
    min_volume_usd: float = 1_000_000.0,
) -> tuple[dict[str, tuple[str, pd.DataFrame]], dict[str, float], dict[str, str]]:
    """Fetch a current liquid top-N spot universe and its closed daily candles."""
    if limit not in {20, 50, 100}:
        raise ValueError("Limit muss 20, 50 oder 100 sein.")
    if not 60 <= days <= 730:
        raise ValueError("Der historische Umfang muss zwischen 60 und 730 Tagen liegen.")
    if not np.isfinite(min_volume_usd) or min_volume_usd < 0:
        raise ValueError("Mindestvolumen muss eine gültige Zahl ab 0 sein.")
    ranked = fetch_top_market_coins(limit=limit)
    selected = [
        coin for coin in ranked
        if coin["symbol"] not in STABLECOIN_SYMBOLS
        and float(coin.get("volume_24h_usd") or 0) >= min_volume_usd
    ]
    if not selected:
        raise RuntimeError("Kein Coin erfüllt die Liquiditätsgrenze; bitte Top-Limit oder Mindestvolumen anpassen.")
    candle_results, errors = fetch_candles_for_coins(selected, days=days)
    markets: dict[str, tuple[str, pd.DataFrame]] = {}
    liquidity: dict[str, float] = {}
    for coin in selected:
        coin_id = str(coin["coin_id"])
        result = candle_results.get(coin_id)
        if result is None:
            errors.setdefault(coin_id, "Kursdaten nicht verfügbar.")
            continue
        pair, frame = result
        if len(frame) < 60:
            errors[coin_id] = "Weniger als 60 abgeschlossene Tageskerzen."
            continue
        markets[coin_id] = (pair, frame)
        liquidity[coin_id] = float(coin.get("volume_24h_usd") or 0)
    if not markets:
        detail = "; ".join(list(errors.values())[:3])
        raise RuntimeError(f"Keine ausreichend liquiden Märkte mit Daten verfügbar. {detail}")
    return markets, liquidity, errors


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if np.isfinite(result) else None


def _analyze_coin(coin: dict[str, Any], pair: str, candles: pd.DataFrame) -> dict[str, Any]:
    indicators = add_crypto_indicators(candles)
    latest = indicators.iloc[-1]
    forecast = forecast_crypto(candles, horizon=7)
    p_up = forecast.probability_up
    tech = technical_score(latest)
    model_score = 2.0 * p_up - 1.0 if p_up is not None else 0.0
    if forecast.holdout_validated and p_up is not None:
        score = float(np.clip(0.65 * model_score + 0.35 * tech, -1.0, 1.0))
    else:
        # Keep a technical-only ranking visible, but do not present an unvalidated ML direction.
        score = float(0.35 * tech)

    if p_up is None or not forecast.holdout_validated:
        direction = "unklar"
    elif p_up >= 0.60 and score >= 0.15:
        direction = "aufwärts"
    elif p_up <= 0.40 and score <= -0.15:
        direction = "abwärts"
    else:
        direction = "unklar"

    return {
        "coin_id": coin["coin_id"],
        "name": coin["name"],
        "symbol": coin["symbol"],
        "market_cap_rank": coin["market_cap_rank"],
        "market_cap_usd": coin["market_cap_usd"],
        "price_usd": coin["price_usd"],
        "volume_24h_usd": coin["volume_24h_usd"],
        "change_24h_pct": _number(coin.get("change_24h_pct")),
        "pair": pair,
        "last_candle": pd.Timestamp(latest["timestamp"]).strftime("%Y-%m-%d"),
        "forecast": direction,
        "probability_up": p_up,
        "probability_down": (1.0 - p_up) if p_up is not None else None,
        "probability_direction": (p_up if direction == "aufwärts" else 1.0 - p_up if direction == "abwärts" else max(p_up, 1.0 - p_up)) if p_up is not None else None,
        "signal_score": score,
        "signal_strength": abs(score) * 100.0,
        "rsi_14": _number(latest.get("rsi_14")),
        "macd_hist_pct": _number(latest.get("macd_hist_pct")),
        "sma_20_usd": _number(latest.get("sma_20")),
        "sma_50_usd": _number(latest.get("sma_50")),
        "sma_200_usd": _number(latest.get("sma_200")),
        "sma20_above_sma50": bool(latest["sma_20"] > latest["sma_50"]) if pd.notna(latest.get("sma_20")) and pd.notna(latest.get("sma_50")) else None,
        "volatility_20d_annualized_pct": (100.0 * _number(latest.get("volatility_20d"))) if _number(latest.get("volatility_20d")) is not None else None,
        "volume_ratio_20d": _number(latest.get("volume_ratio_20d")),
        "backtest_accuracy": forecast.test_accuracy,
        "backtest_balanced_accuracy": forecast.test_balanced_accuracy,
        "backtest_baseline_accuracy": forecast.baseline_accuracy,
        "backtest_validated": forecast.holdout_validated,
        "backtest_rows": forecast.test_rows,
        "training_rows": forecast.training_rows,
        "explanation": explain_indicators(latest, p_up),
        "model_note": forecast.reason,
        "status": (
            "ML-Holdout bestanden" if forecast.holdout_validated
            else "ML-Holdout schlägt Baseline nicht" if forecast.test_accuracy is not None
            else forecast.reason
        ),
    }


def scan_top_cryptos(limit: int = 100, days: int = 730, min_volume_usd: float = 1_000_000.0) -> pd.DataFrame:
    """Analyze the current top-N by market cap; no order/execution calls are made."""
    if limit not in {20, 50, 100}:
        raise ValueError("Limit muss 20, 50 oder 100 sein.")
    if not 60 <= days <= 730:
        raise ValueError("Der historische Umfang muss zwischen 60 und 730 Tagen liegen.")
    if not np.isfinite(min_volume_usd) or min_volume_usd < 0:
        raise ValueError("Mindestvolumen muss eine gültige Zahl ab 0 sein.")
    coins = fetch_top_market_coins(limit=limit)
    coins = [
        coin for coin in coins
        if coin["symbol"] not in STABLECOIN_SYMBOLS
        and float(coin.get("volume_24h_usd") or 0) >= min_volume_usd
    ]
    if not coins:
        raise RuntimeError("Kein Coin erfüllt die Marktkapitalisierungs- und Mindestvolumenfilter.")
    candles_by_id, candle_errors = fetch_candles_for_coins(coins, days=days)
    rows: list[dict[str, Any]] = []
    for coin in coins:
        coin_id = coin["coin_id"]
        candle_result = candles_by_id.get(coin_id)
        if candle_result is None:
            rows.append({
                **coin,
                "pair": None,
                "last_candle": None,
                "forecast": "unklar",
                "probability_up": None,
                "probability_down": None,
                "probability_direction": None,
                "signal_score": 0.0,
                "signal_strength": 0.0,
                "rsi_14": None,
                "macd_hist_pct": None,
                "sma_20_usd": None,
                "sma_50_usd": None,
                "sma_200_usd": None,
                "sma20_above_sma50": None,
                "volatility_20d_annualized_pct": None,
                "volume_ratio_20d": None,
                "backtest_accuracy": None,
                "backtest_balanced_accuracy": None,
                "backtest_baseline_accuracy": None,
                "backtest_validated": False,
                "backtest_rows": 0,
                "training_rows": 0,
                "explanation": "Keine auswertbaren Binance-USDT-Tagesdaten.",
                "model_note": candle_errors.get(coin_id, "Kursdaten nicht verfügbar."),
                "status": candle_errors.get(coin_id, "Kursdaten nicht verfügbar."),
            })
            continue
        pair, candles = candle_result
        try:
            rows.append(_analyze_coin(coin, pair, candles))
        except Exception as exc:
            rows.append({
                **coin,
                "pair": pair,
                "last_candle": candles["timestamp"].iloc[-1].strftime("%Y-%m-%d"),
                "forecast": "unklar",
                "probability_up": None,
                "probability_down": None,
                "probability_direction": None,
                "signal_score": 0.0,
                "signal_strength": 0.0,
                "rsi_14": None,
                "macd_hist_pct": None,
                "sma_20_usd": None,
                "sma_50_usd": None,
                "sma_200_usd": None,
                "sma20_above_sma50": None,
                "volatility_20d_annualized_pct": None,
                "volume_ratio_20d": None,
                "backtest_accuracy": None,
                "backtest_balanced_accuracy": None,
                "backtest_baseline_accuracy": None,
                "backtest_validated": False,
                "backtest_rows": 0,
                "training_rows": 0,
                "explanation": "Analyse dieses Coins fehlgeschlagen.",
                "model_note": str(exc)[:240],
                "status": "Analysefehler",
            })

    result = pd.DataFrame(rows)
    result = result.sort_values(
        ["signal_strength", "market_cap_usd"], ascending=[False, False], kind="stable"
    ).reset_index(drop=True)
    result.insert(0, "signal_rank", np.arange(1, len(result) + 1))
    return result
