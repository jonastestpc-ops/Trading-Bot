"""Gates for read-only sandbox diagnostics.

Phase 4 deliberately has no live activation control in the UI. Read-only
checks require only the explicit environment switch, a positive capital limit
and the approved testnet exchange. They never authorize an order.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import os

from dotenv import load_dotenv

from .config import LiveConfig

APPROVED_SANDBOX_EXCHANGE = "binance"


@dataclass(frozen=True)
class SandboxGateResult:
    allowed: bool
    reasons: tuple[str, ...]


def evaluate_readonly_sandbox_gates(config: LiveConfig) -> SandboxGateResult:
    load_dotenv(override=False)
    reasons: list[str] = []

    if config.mode != "sandbox" or not config.sandbox:
        reasons.append("Nur der Sandbox-Modus darf lesend geprüft werden.")
    if (os.getenv("SANDBOX_TRADING_ENABLED") or "").strip().lower() != "true":
        reasons.append("SANDBOX_TRADING_ENABLED=true fehlt.")
    if str(config.exchange_id).lower() != APPROVED_SANDBOX_EXCHANGE:
        reasons.append("Für Sandbox ist nur Binance-Testnet freigegeben.")
    capital = Decimal(str(config.capital_limit_eur))
    if not capital.is_finite() or capital <= 0:
        reasons.append("Das Kapitallimit ist nicht gueltig gesetzt.")

    return SandboxGateResult(allowed=not reasons, reasons=tuple(reasons))
