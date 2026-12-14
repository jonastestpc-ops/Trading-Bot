"""Always-visible emergency-stop controls for the dashboard."""
from __future__ import annotations

import streamlit as st

from src.live.kill_switch import (
    KILL_RESET_PHRASE,
    activate_kill_switch,
    default_kill_paths,
    kill_switch_status,
    reset_kill_switch,
)

# Tests replace this with temporary paths; production uses both approved paths.
KILL_PATHS = default_kill_paths()

_KILL_CSS = """
<style>
  .st-key-live_kill_button button {
    background: #b91c1c !important;
    color: #ffffff !important;
    border: 1px solid #7f1d1d !important;
    font-weight: 750 !important;
  }
  .st-key-live_kill_button button:hover {
    background: #991b1b !important;
    color: #ffffff !important;
  }
</style>
"""


def _activate() -> None:
    paths = activate_kill_switch(KILL_PATHS)
    st.session_state["live_kill_notice"] = (
        True,
        f"Not-Aus gesetzt in {len(paths)} Dateien. Alle neuen Orders sind blockiert.",
    )


def _reset() -> None:
    ok, _remaining, message = reset_kill_switch(
        st.session_state.get("live_kill_phrase", ""), KILL_PATHS
    )
    st.session_state["live_kill_phrase"] = ""
    st.session_state["live_kill_notice"] = (ok, message)


def render_live_risk_bar() -> None:
    """Render the red kill button, status and phrase-gated reset at the top."""
    st.html(_KILL_CSS)
    status = kill_switch_status(KILL_PATHS)

    with st.container(border=True):
        left, right = st.columns([1, 2], vertical_alignment="bottom")
        with left:
            st.markdown("**Sicherheitssteuerung**")
            if status.active:
                st.error("NOT-AUS AKTIV - neue Orders sind blockiert.")
            else:
                st.success("Kein Not-Aus aktiv - Paper bleibt Standard.")
            st.caption(
                "Geprüfte Dateien: "
                + (", ".join(status.paths) if status.paths else "KILL, data/LIVE_KILL")
            )
            st.caption("Reset nur mit dem exakten Satz: " + KILL_RESET_PHRASE)
        with right:
            st.button(
                "NOT-AUS",
                key="live_kill_button",
                type="primary",
                icon=":material/emergency:",
                width="stretch",
                on_click=_activate,
                help="Setzt beide Kill-Dateien und blockiert sofort alle neuen Orders.",
            )
            st.text_input(
                "Reset-Satz (exakt eingeben)",
                key="live_kill_phrase",
                type="password",
            )
            st.button(
                "Freigabe der Risiko-Schicht",
                key="live_kill_reset_button",
                width="stretch",
                disabled=not status.active,
                on_click=_reset,
                help="Freigabe erst nach Not-Aus und nur mit exaktem Reset-Satz.",
            )

    notice = st.session_state.pop("live_kill_notice", None)
    if notice is not None:
        ok, message = notice
        if ok:
            st.success(message)
        else:
            st.error(message)
