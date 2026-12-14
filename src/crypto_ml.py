"""Chronological ML forecast and holdout evaluation for daily crypto data."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, balanced_accuracy_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .crypto_indicators import FEATURE_COLUMNS, add_crypto_indicators


@dataclass(frozen=True)
class CryptoForecast:
    probability_up: float | None
    test_accuracy: float | None
    test_balanced_accuracy: float | None
    baseline_accuracy: float | None
    holdout_validated: bool
    test_rows: int
    training_rows: int
    reason: str


def _model() -> Pipeline:
    return Pipeline([
        ("scale", StandardScaler()),
        ("classifier", LogisticRegression(max_iter=500, class_weight="balanced", random_state=42)),
    ])


def _supervised_data(candles: pd.DataFrame, horizon: int) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame]:
    features = add_crypto_indicators(candles)
    future_close = features["close"].shift(-horizon)
    labels = (future_close > features["close"]).astype("int64")
    valid = future_close.notna() & features[FEATURE_COLUMNS].notna().all(axis=1)
    return features, labels.loc[valid], features.loc[valid, FEATURE_COLUMNS].astype(float)


def forecast_crypto(candles: pd.DataFrame, horizon: int = 7) -> CryptoForecast:
    """Predict close direction over `horizon` days and score a strict time holdout."""
    if not 1 <= horizon <= 30:
        raise ValueError("Prognosehorizont muss zwischen 1 und 30 Tagen liegen.")
    if candles.empty:
        return CryptoForecast(None, None, None, None, False, 0, 0, "Keine Kerzendaten vorhanden.")
    features, labels, x = _supervised_data(candles, horizon)
    if len(features) < 100:
        return CryptoForecast(None, None, None, None, False, 0, 0, "Zu wenig tägliche Historie für ein belastbares Trainingsfenster.")

    n = len(features)
    split = int(n * 0.70)
    train_idx = {i for i in labels.index if i + horizon < split}
    test_idx = {i for i in labels.index if i >= split}
    x_train = x.loc[[i in train_idx for i in x.index]]
    y_train = labels.loc[x_train.index]
    x_test = x.loc[[i in test_idx for i in x.index]]
    y_test = labels.loc[x_test.index]

    test_accuracy = test_balanced = baseline_accuracy = None
    test_rows = len(x_test)
    if len(x_train) >= 60 and test_rows >= 20 and y_train.nunique() == 2:
        holdout_model = _model()
        holdout_model.fit(x_train, y_train)
        predicted = holdout_model.predict(x_test)
        test_accuracy = float(accuracy_score(y_test, predicted))
        test_balanced = float(balanced_accuracy_score(y_test, predicted))
        majority = int(y_train.mean() >= 0.5)
        baseline_accuracy = float((y_test == majority).mean())
    holdout_validated = bool(
        test_accuracy is not None
        and test_balanced is not None
        and baseline_accuracy is not None
        and y_test.nunique() == 2
        and test_balanced >= 0.52
        and test_accuracy >= baseline_accuracy + 0.02
    )

    # Current features can be predicted even though their future target is unknown.
    known_idx = {i for i in labels.index if i + horizon < n}
    x_all = x.loc[[i in known_idx for i in x.index]]
    y_all = labels.loc[x_all.index]
    latest = features.iloc[[-1]][FEATURE_COLUMNS]
    p_up: float | None = None
    reason = "Chronologischer 70/30-Holdout; Trainingslabel endet vor dem Testfenster."
    if test_accuracy is not None and baseline_accuracy is not None:
        if holdout_validated:
            reason += " Modell besteht die interne Mindestprüfung gegen die Mehrheits-Baseline."
        else:
            reason += " Modell schlägt die Mehrheits-Baseline im Holdout nicht ausreichend; Prognose wird als unklar eingestuft."
    if len(x_all) >= 60 and y_all.nunique() == 2 and latest.notna().all().all():
        current_model = _model()
        current_model.fit(x_all, y_all)
        classes = list(current_model.named_steps["classifier"].classes_)
        p_up = float(current_model.predict_proba(latest.astype(float))[0][classes.index(1)])
    else:
        reason = "Zu wenig nutzbare Historie oder nur eine Richtungsklasse; ML-Prognose nicht verfügbar."

    return CryptoForecast(
        probability_up=p_up,
        test_accuracy=test_accuracy,
        test_balanced_accuracy=test_balanced,
        baseline_accuracy=baseline_accuracy,
        holdout_validated=holdout_validated,
        test_rows=test_rows,
        training_rows=len(x_all),
        reason=reason,
    )
