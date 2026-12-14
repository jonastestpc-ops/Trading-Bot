"""Placeholder for the Phase 5 release gate.

Phase 1 must not invent a passed gate. This function is replaced in Phase 5 by
a real out-of-sample, cost-aware evaluation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ReleaseGateResult:
    passed: bool
    reasons: tuple[str, ...]
    report: dict[str, Any]


def evaluate_release_gate() -> ReleaseGateResult:
    """Return the current (deliberately failed) release status."""
    return ReleaseGateResult(
        passed=False,
        reasons=("Freigabe-Gate aus Phase 5 ist noch nicht implementiert.",),
        report={"status": "nicht bestanden", "phase": "5", "implemented": False},
    )
