from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .features import add_basic_features, ml_feature_columns
from .strategies import SignalResult


@dataclass
class MLTrainResult:
    model: Pipeline | None
    trained: bool
    reason: str
    train_rows: int
    test_rows: int
    test_accuracy: float | None


def _time_split(df: pd.DataFrame, train_ratio: float = 0.7) -> tuple[pd.DataFrame, pd.DataFrame]:
    n = len(df)
    split = int(n * train_ratio)
    split = max(1, min(split, n - 1)) if n >= 2 else n
    return df.iloc[:split].copy(), df.iloc[split:].copy()


def train_ml_model(df: pd.DataFrame, short_window: int = 10, long_window: int = 30) -> MLTrainResult:
    feat = add_basic_features(df, short_window=short_window, long_window=long_window)
    cols = ml_feature_columns()
    # Need next-step label, so last row has no valid target
    model_df = feat.dropna(subset=cols + ["target_up_next"]).copy()
    model_df = model_df.iloc[:-1].copy() if len(model_df) > 0 else model_df  # drop row whose label points beyond data

    min_rows = max(60, long_window + 20)
    if len(model_df) < min_rows:
        return MLTrainResult(
            model=None,
            trained=False,
            reason=(
                f"Zu wenig Daten fuer ML-Training ({len(model_df)} nutzbare Zeilen, benoetigt ca. {min_rows}). "
                "Bitte mehr historische Daten laden."
            ),
            train_rows=0,
            test_rows=0,
            test_accuracy=None,
        )

    train_df, test_df = _time_split(model_df, train_ratio=0.7)
    # Ensure both classes appear in train set; if not, still allow but warn via reason later in UI if needed
    X_train = train_df[cols].astype(float)
    y_train = train_df["target_up_next"].astype(int)
    X_test = test_df[cols].astype(float)
    y_test = test_df["target_up_next"].astype(int)

    if y_train.nunique() < 2:
        return MLTrainResult(
            model=None,
            trained=False,
            reason="Trainingsdaten enthalten nur eine Zielklasse (nur Up oder nur Down). Modell wird nicht trainiert.",
            train_rows=len(train_df),
            test_rows=len(test_df),
            test_accuracy=None,
        )

    model = Pipeline(
        steps=[
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(max_iter=500, random_state=42)),
        ]
    )
    model.fit(X_train, y_train)
    acc = float(accuracy_score(y_test, model.predict(X_test))) if len(test_df) > 0 else None
    return MLTrainResult(
        model=model,
        trained=True,
        reason="ML-Modell trainiert (chronologischer Split, keine zufaellige Durchmischung).",
        train_rows=len(train_df),
        test_rows=len(test_df),
        test_accuracy=acc,
    )


def ml_signal(
    df: pd.DataFrame,
    i: int,
    has_position: bool,
    model: Pipeline | None,
    short_window: int = 10,
    long_window: int = 30,
    buy_threshold: float = 0.55,
    sell_threshold: float = 0.45,
    features: pd.DataFrame | None = None,
) -> SignalResult:
    if model is None:
        return SignalResult("HOLD", "ML-Modell nicht verfuegbar/trainiert. Kein Signal.", {"index": i})
    feat = features if features is not None else add_basic_features(df, short_window=short_window, long_window=long_window)
    if i < 0 or i >= len(feat):
        return SignalResult("HOLD", "Ungueltiger Index fuer ML-Signal.", {"index": i})
    row = feat.iloc[[i]].copy()  # keep as DataFrame for sklearn
    cols = ml_feature_columns()
    if row[cols].isna().any().any():
        return SignalResult(
            "HOLD",
            "Nicht genug Historie fuer ML-Merkmale an diesem Zeitpunkt.",
            {"index": i, "required_features": cols},
        )
    # Use only current-row features (known at time i)
    prob_up = float(model.predict_proba(row[cols].astype(float))[0][1])
    details = {
        "index": i,
        "prob_up_next_step": prob_up,
        "buy_threshold": buy_threshold,
        "sell_threshold": sell_threshold,
        "features": {c: float(row.iloc[0][c]) for c in cols},
    }
    if prob_up >= buy_threshold and not has_position:
        return SignalResult("BUY", f"ML: Aufwaertswahrscheinlichkeit {prob_up:.2%} >= Schwelle {buy_threshold:.2%}.", details)
    if prob_up <= sell_threshold and has_position:
        return SignalResult("SELL", f"ML: Aufwaertswahrscheinlichkeit {prob_up:.2%} <= Schwelle {sell_threshold:.2%}.", details)
    if has_position:
        return SignalResult("HOLD", f"ML: Kein Exit (p_up={prob_up:.2%}). Position bleibt.", details)
    return SignalResult("HOLD", f"ML: Kein Einstieg (p_up={prob_up:.2%}).", details)
