"""SQLite persistence for phase-5 release-gate reports (no secrets, no override)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..db import DEFAULT_DB_PATH, get_connection
from ..utils import utc_now_iso
from .release_gate import ReleaseGateResult


def default_gate_db_path() -> Path:
    import os

    configured = os.getenv("PAPER_TRADING_DB_PATH")
    return Path(configured) if configured else Path(DEFAULT_DB_PATH)


def save_release_gate_report(conn, result: ReleaseGateResult) -> int:
    payload = json.dumps(result.report, sort_keys=True, ensure_ascii=False, default=str)
    reasons = json.dumps(list(result.reasons), sort_keys=True, ensure_ascii=False)
    evidence = result.report.get("evidence")
    fingerprint = ""
    if isinstance(evidence, dict):
        fingerprint = str(evidence.get("config_fingerprint", "") or "")
    cursor = conn.execute(
        """
        INSERT INTO release_gate_reports (ts, passed, reasons, report, fingerprint)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            utc_now_iso(),
            1 if result.passed else 0,
            reasons,
            payload,
            fingerprint,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def load_latest_release_gate_report(db_path: Path | str | None = None) -> ReleaseGateResult | None:
    path = Path(db_path) if db_path is not None else default_gate_db_path()
    try:
        conn = get_connection(path)
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT passed, reasons, report FROM release_gate_reports ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except Exception:
        return None
    finally:
        conn.close()
    if row is None:
        return None

    try:
        reasons = tuple(json.loads(row["reasons"]))
        report = json.loads(row["report"])
    except (TypeError, ValueError, KeyError):
        return None
    if not isinstance(reasons, tuple) or not isinstance(report, dict):
        return None
    return ReleaseGateResult(passed=bool(row["passed"]), reasons=reasons, report=report)
