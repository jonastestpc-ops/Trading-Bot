"""Read-only sandbox diagnostics and order preview for the dashboard.

Phase 4 has no live activation control and no credential fields. Exchange
access happens only after an explicit button press and only through read
methods.
"""
from __future__ import annotations

from decimal import Decimal
from datetime import datetime, timezone
from typing import Any

import streamlit as st

from src.execution import ExecutionOrder
from src.live.config import load_live_config
from src.live.preview import OrderPreview, build_order_preview
from src.live.sandbox_gates import evaluate_readonly_sandbox_gates


def probe_sandbox(config: Any, *, symbol: str) -> Any:
    """Indirection so tests can replace the exchange-backed probe."""
    from src.live.sandbox import probe_sandbox as impl

    return impl(config, symbol=symbol)


def _load_config() -> tuple[Any | None, str | None]:
    try:
        return load_live_config(mode="sandbox"), None
    except Exception as exc:
        return None, type(exc).__name__


def _show_probe(result: Any) -> None:
    if result.ok:
        st.success("Read-only Prüfung erfolgreich. Es wurden keine Orders gesendet.")
    else:
        st.error("Read-only Prüfung unvollständig: " + "; ".join(result.reasons))

    st.markdown(
        f"- Börse: `{result.exchange_id}` (Sandbox)\n"
        f"- Symbol: `{result.symbol}`\n"
        f"- Märkte: `{result.market_count}`\n"
        f"- Letzter Preis: `{result.price}`\n"
        f"- 24h-Volumen (Quote): `{result.volume_quote_24h}`\n"
        f"- Spread: `{result.spread_pct}`\n"
        f"- Quote-Saldo: `{result.quote_balance}`\n"
        f"- Offene Orders (gelesen): `{result.open_orders}`\n"
        f"- Positionen (gelesen): `{result.position_count}`"
    )


def _show_preview(preview: OrderPreview) -> None:
    if preview.allowed:
        st.success("Vorschau: Die Risiko-Schicht würde diese Order zulassen.")
    else:
        st.error("Vorschau: Die Risiko-Schicht würde diese Order blockieren.")
    st.markdown(
        f"- Symbol/Seite: `{preview.symbol}` / `{preview.side}`\n"
        f"- Menge / Preis: `{preview.quantity}` / `{preview.price}`\n"
        f"- Geschätzter Orderwert: `{preview.estimated_quote_value}`\n"
        f"- Gebührenannahme (0,1 %): `{preview.estimated_fee}`\n"
        f"- Stop-Preis: `{preview.stop_price}`\n"
        f"- Maximal zulässige Menge: `{preview.max_quantity}`\n"
        f"- Order gesendet: **Nein**"
    )
    if preview.reasons:
        st.caption("Gründe: " + "; ".join(preview.reasons))


def render_sandbox_panel() -> None:
    """Render the sandbox/read-only section without changing the paper default."""
    with st.expander("Sandbox & Order-Vorschau (read-only)", expanded=False):
        st.caption(
            "Paper bleibt Standard. Diese Prüfung liest nur Markt-, Salden- und Orderdaten "
            "aus dem Binance-Testnet. Es gibt keine Live-Schaltfläche, keine API-Key-Felder "
            "und keinen Orderversand."
        )
        config, error = _load_config()
        if config is None:
            st.error(f"Sandbox-Konfiguration nicht lesbar ({error}).")
            return

        gate = evaluate_readonly_sandbox_gates(config)
        if gate.allowed:
            st.success("Read-only Sandbox ist über die Umgebung freigegeben.")
        else:
            st.info("Read-only Sandbox nicht freigegeben: " + "; ".join(gate.reasons))

        probe_symbol = st.text_input(
            "Symbol für die read-only Prüfung",
            value="BTC/USDT",
            key="sandbox_probe_symbol",
        )
        probe_shown = False
        if st.button(
            "Sandbox lesend prüfen",
            key="sandbox_probe_button",
            disabled=not gate.allowed,
        ):
            try:
                result = probe_sandbox(config, symbol=probe_symbol)
            except Exception as exc:
                st.error(f"Prüfung fehlgeschlagen ({type(exc).__name__}).")
            else:
                st.session_state["sandbox_probe"] = result
                st.session_state.pop("sandbox_preview", None)
                _show_probe(result)
                probe_shown = True

        stored = st.session_state.get("sandbox_probe")
        if stored is not None and not probe_shown:
            _show_probe(stored)

        st.divider()
        st.markdown("**Order-Vorschau (sendet nichts)**")
        c1, c2, c3, c4 = st.columns(4)
        symbol = c1.text_input("Symbol", value="BTC/USDT", key="sandbox_preview_symbol")
        side = c2.selectbox("Seite", ["BUY", "SELL"], key="sandbox_preview_side")
        quantity = c3.number_input(
            "Menge",
            min_value=0.0,
            format="%.6f",
            key="sandbox_preview_quantity",
        )
        price = c4.number_input(
            "Limitpreis",
            min_value=0.0,
            format="%.2f",
            key="sandbox_preview_price",
        )

        preview_shown = False
        if st.button("Risiko-Vorschau berechnen", key="sandbox_preview_button"):
            probe = st.session_state.get("sandbox_probe")
            if probe is None or not getattr(probe, "ok", False):
                st.error("Für die Vorschau ist zuerst eine erfolgreiche read-only Prüfung nötig.")
            elif probe.market is None or probe.state is None:
                st.error("Die Risikodaten der Prüfung sind unvollständig.")
            else:
                order = ExecutionOrder(
                    symbol=str(symbol).upper(),
                    side=side,
                    ts=datetime.now(timezone.utc).isoformat(),
                    price=Decimal(str(price)),
                    quantity=Decimal(str(quantity)),
                    fee=Decimal("0"),
                    slippage_cost=Decimal("0"),
                    strategy="preview",
                    reason="phase-4",
                )
                preview = build_order_preview(
                    order=order,
                    state=probe.state,
                    market=probe.market,
                )
                st.session_state["sandbox_preview"] = preview
                _show_preview(preview)
                preview_shown = True

        stored_preview = st.session_state.get("sandbox_preview")
        if stored_preview is not None and not preview_shown:
            _show_preview(stored_preview)
