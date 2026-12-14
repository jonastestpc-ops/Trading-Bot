from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
import math

MONEY_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.000001")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def to_decimal(value: Any, default: str = "0") -> Decimal:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return Decimal(default)
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def money(value: Any) -> Decimal:
    return to_decimal(value).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def qty(value: Any) -> Decimal:
    return to_decimal(value).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def fmt_money(value: Any) -> str:
    return f"{money(value):,.2f} EUR".replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_pct(value: float | None) -> str:
    if value is None or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
        return "nicht verfuegbar"
    return f"{value * 100:.2f} %".replace(".", ",")


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        v = float(value)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except Exception:
        return default


@dataclass(frozen=True)
class AppDefaults:
    start_cash: Decimal = Decimal("1000.00")
    max_data_age_minutes: int = 60 * 24 * 3  # historical data may be older; user is warned


DEFAULTS = AppDefaults()
