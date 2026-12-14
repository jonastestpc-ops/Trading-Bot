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
from .kill_switch import KILL_RESET_PHRASE, activate_kill_switch, is_kill_active, reset_kill_switch
from .risk import (
    LiveRiskConfig,
    LiveRiskGuard,
    MarketSnapshot,
    RiskState,
    evaluate_order,
)

__all__ = [
    "DEFAULT_CAPITAL_LIMIT_EUR",
    "DEFAULT_EXCHANGE_ID",
    "DEFAULT_SANDBOX_EXCHANGE_ID",
    "LIVE_CONFIRMATION_PHRASE",
    "LiveConfig",
    "GateResult",
    "KILL_RESET_PHRASE",
    "LiveRiskConfig",
    "LiveRiskGuard",
    "MarketSnapshot",
    "RiskState",
    "activate_kill_switch",
    "evaluate_gates",
    "evaluate_order",
    "is_kill_active",
    "require_gates",
    "reset_kill_switch",
    "load_live_config",
]
