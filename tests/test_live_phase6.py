"""Phase 6: fail-closed live pilot, per-order confirmation, and no silent sending."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile

import pytest
from streamlit.testing.v1 import AppTest

import src.app as app_module
import src.ui_common as ui_common
import src.ui_historical as ui_historical
from src.execution import LiveTradingBlocked, create_execution_adapter
from src.live.config import LIVE_CONFIRMATION_PHRASE, LiveConfig
from src.live.phase6 import authorize_live_order
from src.live.release_gate import ReleaseGateResult

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "app.py"


def test_live_order_authorization_requires_every_gate() -> None:
    denied = authorize_live_order(
        live_enabled=False,
        process_phrase=None,
        order_phrase=None,
        user_confirmed=False,
        limit_order_only=True,
        passed_phase5=False,
        kill_active=True,
    )
    assert not denied.allowed
    assert len(denied.reasons) >= 6

    allowed = authorize_live_order(
        live_enabled=True,
        process_phrase=LIVE_CONFIRMATION_PHRASE,
        order_phrase=LIVE_CONFIRMATION_PHRASE,
        user_confirmed=True,
        limit_order_only=True,
        passed_phase5=True,
        kill_active=False,
    )
    assert allowed.allowed

    wrong_order_phrase = authorize_live_order(
        live_enabled=True,
        process_phrase=LIVE_CONFIRMATION_PHRASE,
        order_phrase="falsche Phrase",
        user_confirmed=True,
        limit_order_only=True,
        passed_phase5=True,
        kill_active=False,
    )
    assert not wrong_order_phrase.allowed


def test_market_order_is_never_allowed_in_phase6() -> None:
    result = authorize_live_order(
        live_enabled=True,
        process_phrase=LIVE_CONFIRMATION_PHRASE,
        order_phrase=LIVE_CONFIRMATION_PHRASE,
        user_confirmed=True,
        limit_order_only=False,
        passed_phase5=True,
        kill_active=False,
    )
    assert not result.allowed
    assert any("nur Limit-Orders" in reason for reason in result.reasons)


def test_live_factory_always_requires_explicit_ui_authorization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    cfg = LiveConfig(
        mode="live",
        exchange_id="kraken",
        capital_limit_eur=Decimal("50"),
        confirmation_phrase=LIVE_CONFIRMATION_PHRASE,
    )
    monkeypatch.setattr(
        "src.live.gates.evaluate_release_gate",
        lambda: ReleaseGateResult(True, (), {"status": "bestanden"}),
    )

    with pytest.raises(LiveTradingBlocked, match="UI-Bestaetigung|Live-Pilot"):
        create_execution_adapter("live", object(), config=cfg)


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db_path = root / "paper_trading.db"
        monkeypatch.setenv("PAPER_TRADING_DB_PATH", str(db_path))
        monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
        for module in (app_module, ui_common, ui_historical):
            monkeypatch.setattr(module, "DB_PATH", db_path, raising=False)
        yield AppTest.from_file(str(APP_PATH), default_timeout=30)


def test_dashboard_live_panel_is_fail_closed_and_has_no_secret_fields(at: AppTest) -> None:
    at.run()
    assert not at.exception

    widgets = (
        list(at.button)
        + list(at.text_input)
        + list(at.checkbox)
        + list(at.selectbox)
        + list(at.number_input)
    )
    keys = {str(getattr(widget, "key", "") or "") for widget in widgets}
    banned = ("api_key", "api_secret", "wallet", "seed", "private_key")
    assert not [key for key in keys if any(term in key.lower() for term in banned)]
