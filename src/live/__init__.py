"""Guarded exchange adapters.

No wallet, seed phrase or private key support exists here by design.
Secrets are read from environment variables only and are never stored in config
objects that can be logged.
"""
from .config import (
    DEFAULT_CAPITAL_LIMIT_EUR,
    DEFAULT_EXCHANGE_ID,
    DEFAULT_SANDBOX_EXCHANGE_ID,
    LIVE_CONFIRMATION_PHRASE,
    LiveConfig,
    load_live_config,
)
from .gates import GateResult, evaluate_gates, require_gates

__all__ = [
    "DEFAULT_CAPITAL_LIMIT_EUR",
    "DEFAULT_EXCHANGE_ID",
    "DEFAULT_SANDBOX_EXCHANGE_ID",
    "LIVE_CONFIRMATION_PHRASE",
    "LiveConfig",
    "GateResult",
    "evaluate_gates",
    "require_gates",
    "load_live_config",
]
