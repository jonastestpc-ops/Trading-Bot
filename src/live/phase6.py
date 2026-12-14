"""Phase-6 live pilot authorization.

This module is intentionally strict: it adds a per-order confirmation in front
of the existing exchange adapter. It does not weaken Phase 5, risk, kill, or
capital gates.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import LIVE_CONFIRMATION_PHRASE


@dataclass(frozen=True)
class LivePilotAuthorization:
    allowed: bool
    reasons: tuple[str, ...]


def authorize_live_order(
    *,
    live_enabled: bool,
    process_phrase: str | None,
    order_phrase: str | None,
    user_confirmed: bool,
    limit_order_only: bool = True,
    passed_phase5: bool,
    kill_active: bool,
) -> LivePilotAuthorization:
    """Fail closed for every missing Phase-6 condition."""
    reasons: list[str] = []
    if not live_enabled:
        reasons.append("LIVE_TRADING_ENABLED=true fehlt.")
    if process_phrase != LIVE_CONFIRMATION_PHRASE:
        reasons.append("Die Prozess-Live-Bestaetigung fehlt oder ist falsch.")
    if not user_confirmed:
        reasons.append("Die manuelle Bestaetigung fuer diese Order fehlt.")
    if order_phrase != LIVE_CONFIRMATION_PHRASE:
        reasons.append("Die exakte Live-Phrase fuer diese Order fehlt oder ist falsch.")
    if not limit_order_only:
        reasons.append("Phase 6 erlaubt nur Limit-Orders.")
    if not passed_phase5:
        reasons.append("Das gespeicherte Phase-5-Gate ist nicht bestanden.")
    if kill_active:
        reasons.append("NOT-AUS ist aktiv.")
    return LivePilotAuthorization(allowed=not reasons, reasons=tuple(reasons))
