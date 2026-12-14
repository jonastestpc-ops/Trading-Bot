from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import src.app as app_module
import src.ui_common as ui_common
import src.ui_crypto as ui_crypto
import src.ui_historical as ui_historical

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "app.py"


@pytest.fixture
def at(monkeypatch):
    """Fresh, isolated AppTest instance using a temporary paper-trading DB."""
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "paper_trading.db"
        monkeypatch.setenv("PAPER_TRADING_DB_PATH", str(db_path))
        # DB_PATH is a module-level constant; patch every module that uses it.
        for module in (app_module, ui_common, ui_historical, ui_crypto):
            monkeypatch.setattr(module, "DB_PATH", db_path, raising=False)
        yield AppTest.from_file(str(APP_PATH), default_timeout=30)


def _button(at: AppTest, *, label: str | None = None, key: str | None = None):
    for button in at.button:
        if (label is None or button.label == label) and (key is None or button.key == key):
            return button
    raise AssertionError(f"Button not found: label={label!r}, key={key!r}")


def test_app_smoke_renders_overview(at: AppTest) -> None:
    """The main entrypoint renders without an unhandled UI error."""
    at.run()

    assert not at.exception
    assert not at.error
    joined = "\n".join([element.value for element in at.markdown] + [element.value for element in at.caption])
    assert "PAPER-MODUS" in joined or "Paper Trading Cockpit" in joined
    assert "Übersicht" in joined or "Historischer Backtest" in joined


def test_data_load_and_strategy_preset_clicks(at: AppTest) -> None:
    """Core click paths stay error-free and presets update widget state."""
    at.run()

    _button(at, label="Daten laden / aktualisieren").click().run()
    assert not at.error

    _button(at, label="Preset: Experimentell (ML)").click().run()
    assert not at.error
    assert at.selectbox(key="ui_strategy").value == "ml"


def test_start_requires_safety_confirmation(at: AppTest) -> None:
    """The historical run stays locked until the paper-trading confirmation is checked."""
    at.run()

    start = _button(at, label="Start")
    assert start.disabled

    at.checkbox(key="ui_confirm_start").check().run()
    assert not at.error

    start = _button(at, label="Start")
    assert not start.disabled
    assert any("Start bereit" in element.value for element in at.success)


def test_historical_reset_requires_confirmation(at: AppTest) -> None:
    """A reset click without confirmation only warns and changes nothing."""
    at.run()

    _button(at, key="settings_historical_reset").click().run()
    assert not at.error
    assert any("Bitte zuerst die Bestätigung aktivieren" in element.value for element in at.warning)


def test_live_controls_are_safe_by_default(at: AppTest) -> None:
    """Live-paper controls cannot start, pause or stop before an active session."""
    at.run()

    for key in ("home_live_start", "home_live_pause", "home_live_stop"):
        assert _button(at, key=key).disabled, key
