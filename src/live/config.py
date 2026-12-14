"""Configuration for the guarded exchange boundary.

Credentials are intentionally not part of :class:`LiveConfig`. They are read
from the environment in the adapter factory so that repr/logs stay secret-free.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import os

from dotenv import load_dotenv

DEFAULT_EXCHANGE_ID = "kraken"
DEFAULT_SANDBOX_EXCHANGE_ID = "binance"
DEFAULT_CAPITAL_LIMIT_EUR = Decimal("50.00")
MAX_PHASE1_CAPITAL_LIMIT_EUR = Decimal("50.00")
LIVE_CONFIRMATION_PHRASE = "ICH BESTÄTIGE LIVE-HANDEL MIT ECHTEM GELD"


@dataclass(frozen=True)
class LiveConfig:
    mode: str = "live"  # sandbox | live
    exchange_id: str = DEFAULT_EXCHANGE_ID
    sandbox: bool = False
    capital_limit_eur: Decimal = DEFAULT_CAPITAL_LIMIT_EUR
    confirmation_phrase: str | None = None
    request_timeout_ms: int = 10_000
    enable_rate_limit: bool = True
    quote_currency: str = "USDT"
    max_slippage_pct: Decimal = Decimal("0.005")
    protective_stop_pct: Decimal = Decimal("0.02")
    max_order_attempts: int = 3
    retry_base_delay_seconds: float = 0.1
    min_request_interval_seconds: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", str(self.mode).strip().lower())
        if self.mode not in {"sandbox", "live"}:
            raise ValueError("Modus muss sandbox oder live sein.")
        exchange_id = str(self.exchange_id).strip().lower()
        if not exchange_id:
            raise ValueError("Die Boerse darf nicht leer sein.")
        object.__setattr__(self, "exchange_id", exchange_id)

        capital = Decimal(str(self.capital_limit_eur))
        if not capital.is_finite() or capital <= 0:
            raise ValueError("Das Kapitallimit muss eine positive Zahl sein.")
        object.__setattr__(self, "capital_limit_eur", capital)

        if not 1_000 <= int(self.request_timeout_ms) <= 60_000:
            raise ValueError("Der API-Timeout muss zwischen 1000 und 60000 ms liegen.")

        slippage = Decimal(str(self.max_slippage_pct))
        if not slippage.is_finite() or not (0 <= slippage < Decimal("0.05")):
            raise ValueError("Die maximale Slippage muss zwischen 0 und 5 % liegen.")
        object.__setattr__(self, "max_slippage_pct", slippage)

        stop_pct = Decimal(str(self.protective_stop_pct))
        if not stop_pct.is_finite() or not (Decimal("0") < stop_pct < Decimal("0.5")):
            raise ValueError("Der Schutz-Stopp muss zwischen 0 und 50 % liegen.")
        object.__setattr__(self, "protective_stop_pct", stop_pct)

        if not 1 <= int(self.max_order_attempts) <= 5:
            raise ValueError("Die Anzahl der Order-Versuche muss zwischen 1 und 5 liegen.")
        if float(self.retry_base_delay_seconds) < 0:
            raise ValueError("Die Retry-Verzoegerung darf nicht negativ sein.")
        if float(self.min_request_interval_seconds) < 0:
            raise ValueError("Das minimale Anfrageintervall darf nicht negativ sein.")


def load_live_config(*, mode: str = "live") -> LiveConfig:
    """Build config from environment. No secrets are returned or stored here."""
    load_dotenv(override=False)
    mode = mode.strip().lower()
    if mode not in {"sandbox", "live"}:
        raise ValueError("Modus muss sandbox oder live sein.")

    exchange_env = "SANDBOX_EXCHANGE_ID" if mode == "sandbox" else "LIVE_EXCHANGE_ID"
    default_exchange = DEFAULT_SANDBOX_EXCHANGE_ID if mode == "sandbox" else DEFAULT_EXCHANGE_ID

    raw_capital = os.getenv("LIVE_CAPITAL_LIMIT_EUR")
    try:
        capital = Decimal(raw_capital) if raw_capital else DEFAULT_CAPITAL_LIMIT_EUR
    except InvalidOperation as exc:
        raise ValueError("LIVE_CAPITAL_LIMIT_EUR muss eine gueltige Zahl sein.") from exc

    raw_timeout = os.getenv("EXCHANGE_TIMEOUT_MS", "10000")
    try:
        timeout_ms = int(raw_timeout)
    except ValueError as exc:
        raise ValueError("EXCHANGE_TIMEOUT_MS muss eine ganze Zahl sein.") from exc

    def decimal_env(name: str, default: Decimal) -> Decimal:
        raw = os.getenv(name)
        if not raw:
            return default
        try:
            return Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(f"{name} muss eine gueltige Zahl sein.") from exc

    def float_env(name: str, default: float) -> float:
        raw = os.getenv(name)
        if not raw:
            return default
        try:
            return float(raw)
        except ValueError as exc:
            raise ValueError(f"{name} muss eine Zahl sein.") from exc

    return LiveConfig(
        mode=mode,
        exchange_id=os.getenv(exchange_env, default_exchange),
        sandbox=(mode == "sandbox"),
        capital_limit_eur=capital,
        request_timeout_ms=timeout_ms,
        quote_currency=os.getenv("LIVE_QUOTE_CURRENCY", "USDT").upper(),
        max_slippage_pct=decimal_env("LIVE_MAX_SLIPPAGE_PCT", Decimal("0.005")),
        protective_stop_pct=decimal_env("LIVE_PROTECTIVE_STOP_PCT", Decimal("0.02")),
        max_order_attempts=int(os.getenv("LIVE_MAX_ORDER_ATTEMPTS", "3")),
        retry_base_delay_seconds=float_env("LIVE_RETRY_BASE_DELAY_SECONDS", 0.1),
        min_request_interval_seconds=float_env("LIVE_MIN_REQUEST_INTERVAL_SECONDS", 0.0),
    )
