"""Generic retry and rate-limit helpers for the ccxt boundary."""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Callable

import ccxt

_RETRY_ERROR_NAMES = (
    "NetworkError",
    "RequestTimeout",
    "ExchangeNotAvailable",
    "DDoSProtection",
    "RateLimitExceeded",
    "ConnectionError",
)
_RETRY_ERROR_TYPES: tuple[type[BaseException], ...] = tuple(
    error
    for name in _RETRY_ERROR_NAMES
    if isinstance((error := getattr(ccxt, name, None)), type) and issubclass(error, BaseException)
)
_RETRY_TEXT = (
    "timeout",
    "timed out",
    "network",
    "connection",
    "temporarily unavailable",
    "rate limit",
    "ddos protection",
)


def is_retryable_error(exc: BaseException) -> bool:
    """Only transient transport errors may be retried; rejections never are."""
    if getattr(exc, "retryable", False):
        return True
    if _RETRY_ERROR_TYPES and isinstance(exc, _RETRY_ERROR_TYPES):
        return True
    text = str(exc).lower()
    return any(token in text for token in _RETRY_TEXT)


@dataclass
class RateLimiter:
    """Simple generic spacing between exchange calls (ccxt rate limiting stays on)."""

    min_interval_seconds: float = 0.0
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    _last_call: float = field(default=0.0, init=False, repr=False)

    def wait(self) -> None:
        if self.min_interval_seconds <= 0:
            return
        remaining = self._last_call + self.min_interval_seconds - time.monotonic()
        if remaining > 0:
            self.sleep(remaining)
        self._last_call = time.monotonic()


@dataclass
class RetryPolicy:
    attempts: int = 3
    base_delay_seconds: float = 0.1
    max_delay_seconds: float = 2.0
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)

    def __post_init__(self) -> None:
        if not 1 <= int(self.attempts) <= 5:
            raise ValueError("Die Anzahl der Versuche muss zwischen 1 und 5 liegen.")
        if self.base_delay_seconds < 0 or self.max_delay_seconds < 0:
            raise ValueError("Retry-Verzoegerungen duerfen nicht negativ sein.")

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        last: BaseException | None = None
        for attempt in range(int(self.attempts)):
            try:
                return fn(*args, **kwargs)
            except BaseException as exc:
                last = exc
                retryable = is_retryable_error(exc)
                if not retryable or attempt == int(self.attempts) - 1:
                    raise
                delay = min(
                    self.max_delay_seconds,
                    self.base_delay_seconds * (2**attempt),
                )
                if delay > 0:
                    self.sleep(delay)
        assert last is not None
        raise last
