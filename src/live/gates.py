"""Deterministic startup gates for sandbox and live execution."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import os

from dotenv import load_dotenv

from ..execution import LiveTradingBlocked
from .config import LIVE_CONFIRMATION_PHRASE, MAX_PHASE1_CAPITAL_LIMIT_EUR, LiveConfig
from .release_gate import ReleaseGateResult
from .release_gate_store import load_latest_release_gate_report


def evaluate_release_gate() -> ReleaseGateResult:
    """Read the persisted phase-5 report; no manual override exists."""
    try:
        result = load_latest_release_gate_report()
    except Exception as exc:
        return ReleaseGateResult(
            False,
            (f"Freigabe-Gate (Phase 5) nicht lesbar ({type(exc).__name__}).",),
            {"status": "nicht bestanden", "phase": "5"},
        )
    if result is None:
        return ReleaseGateResult(
            False,
            ("Freigabe-Gate (Phase 5) nicht bestanden: kein OOS-Nachweis gespeichert.",),
            {"status": "nicht bestanden", "phase": "5"},
        )
    return result


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    reasons: tuple[str, ...]


def _env_true(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() == "true"


def evaluate_gates(config: LiveConfig, confirmation_phrase: str | None = None) -> GateResult:
    """Check every required condition without contacting an exchange."""
    load_dotenv(override=False)
    reasons: list[str] = []
    phrase = confirmation_phrase if confirmation_phrase is not None else config.confirmation_phrase

    capital = Decimal(str(config.capital_limit_eur))
    if not capital.is_finite() or capital <= 0:
        reasons.append("Das Kapitallimit ist nicht gueltig gesetzt.")

    if config.mode == "live":
        if not _env_true("LIVE_TRADING_ENABLED"):
            reasons.append("LIVE_TRADING_ENABLED=true fehlt.")
        if phrase != LIVE_CONFIRMATION_PHRASE:
            reasons.append("Die manuelle Live-Bestaetigung fehlt oder ist falsch.")
        release = evaluate_release_gate()
        if not release.passed:
            detail = "; ".join(release.reasons) or "keine Begruendung"
            reasons.append(f"Freigabe-Gate (Phase 5) nicht bestanden: {detail}")
        if capital > MAX_PHASE1_CAPITAL_LIMIT_EUR:
            reasons.append("Das Kapitallimit ueberschreitet den gesetzten Startwert von 50 EUR.")
    elif config.mode == "sandbox":
        if not _env_true("SANDBOX_TRADING_ENABLED"):
            reasons.append("SANDBOX_TRADING_ENABLED=true fehlt.")
        if phrase != LIVE_CONFIRMATION_PHRASE:
            reasons.append("Die manuelle Sandbox-Bestaetigung fehlt oder ist falsch.")
    else:
        reasons.append("Unbekannter Ausfuehrungsmodus.")

    return GateResult(allowed=not reasons, reasons=tuple(reasons))


def require_gates(
    config: LiveConfig,
    confirmation_phrase: str | None = None,
    *,
    prefix: str = "",
) -> GateResult:
    """Raise before any order if a required condition is missing."""
    result = evaluate_gates(config, confirmation_phrase)
    if not result.allowed:
        detail = "; ".join(result.reasons)
        raise LiveTradingBlocked(f"{prefix}Start verweigert: {detail}".strip())
    return result
