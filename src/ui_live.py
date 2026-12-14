"""Optional Phase-6 live pilot UI. It renders no credentials or live defaults.

The module intentionally has no automatic submit and no live activation button.
A real submit path must pass process gate, release gate, kill gate, and an
exact per-order confirmation.
"""
from __future__ import annotations

import os

import streamlit as st

from src.live.config import load_live_config
from src.live.gates import evaluate_gates
from src.live.kill_switch import is_kill_active
from src.live.phase6 import authorize_live_order


def render_live_pilot_panel() -> None:
    with st.expander("Live-Pilot (Phase 6)", expanded=False):
        st.warning(
            "ECHTES GELD. Standardmäßig gesperrt. Kein automatischer Versand."
        )
        if (os.getenv("LIVE_TRADING_ENABLED") or "").strip().lower() != "true":
            st.info("LIVE_TRADING_ENABLED=true fehlt. Keine Live-Interaktion aktiviert.")
            return

        cfg_error = None
        try:
            cfg = load_live_config(mode="live")
        except Exception as exc:
            cfg_error = type(exc).__name__
            cfg = None
        if cfg is None:
            st.warning(f"Live-Konfiguration nicht lesbar ({cfg_error}).")
            return

        gate = evaluate_gates(cfg)
        if not gate.allowed:
            st.error("Live-Gates blockiert: " + "; ".join(gate.reasons))
            return

        st.success("System-Gates bestanden. Prozess- und Order-Bestaetigungen sind weiterhin erforderlich.")
        st.caption("Standard-Boerse: Kraken | Ordertyp: nur Limit | Kapitallimit: 50 EUR")

        symbol = st.text_input("Live-Symbol", value="BTC/USD", key="live_pilot_symbol")
        side = st.selectbox("Live-Seite", ["BUY", "SELL"], key="live_pilot_side")
        quantity = st.number_input("Menge", min_value=0.0, format="%.8f", key="live_pilot_quantity")
        price = st.number_input("Limitpreis", min_value=0.0, format="%.8f", key="live_pilot_price")
        process_phrase = st.text_input(
            "Exakte Prozess-Live-Phrase",
            value="",
            key="live_pilot_process_phrase",
        )
        order_phrase = st.text_input(
            "Exakte Bestaetigung fuer diese Order",
            value="",
            key="live_pilot_order_phrase",
        )
        confirmed = st.checkbox(
            "Ich bestaetige bewusst diese eine Live-Limit-Order.",
            key="live_pilot_order_confirmed",
        )

        if st.button(
            "Live-Order freigeben (kein automatischer Versand)",
            key="live_pilot_submit_button",
            disabled=(quantity <= 0 or price <= 0),
        ):
            auth = authorize_live_order(
                live_enabled=((os.getenv("LIVE_TRADING_ENABLED") or "").strip().lower() == "true"),
                process_phrase=process_phrase,
                order_phrase=order_phrase,
                user_confirmed=confirmed,
                limit_order_only=True,
                passed_phase5=gate.allowed,
                kill_active=is_kill_active(),
            )
            if not auth.allowed:
                st.error("Live-Order blockiert: " + "; ".join(auth.reasons))
            else:
                st.error(
                    "Phase-6-Pilot ist backend-seitig vorbereitet; diese UI sendet absichtlich "
                    "noch keine echte Order."
                )
