"""ccxt exchange adapter behind the stable execution interface.

This module is the only place that can talk to an exchange. It lives outside
the paper modules and contains no wallet/private-key support. Live orders are
additionally blocked in Phase 1; only explicit sandbox/testnet use is possible.
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import os
import re
from typing import Any, Callable

import ccxt
from dotenv import load_dotenv

from ..execution import ExecutionOrder, LiveTradingBlocked
from .config import LiveConfig, load_live_config
from .gates import evaluate_gates

ExchangeFactory = Callable[[dict[str, Any]], Any]

_SANDBOX_URL_TOKENS = ("testnet", "sandbox", "paper")
_SECRET_PATTERN = re.compile(
    r"(?i)(api[_-]?key|api[_-]?secret|secret|password)([\"':=\s]+)([^\s\"',}]+)"
)


def _credential_env(exchange_id: str, name: str) -> str:
    return f"{exchange_id.upper()}_{name}"


def _masked_message(value: Any) -> str:
    """Mask known credential values before an exception text is shown/logged."""
    text = str(value)
    secret_names = ("API_KEY", "API_SECRET", "API_PASSWORD", "PRIVATE_KEY", "SEED", "SECRET")
    for name, secret in os.environ.items():
        if not secret or len(secret) < 4:
            continue
        if secret.lower() in {"true", "false", "none"}:
            continue
        if any(token in name.upper() for token in secret_names):
            text = text.replace(secret, "***")
    text = _SECRET_PATTERN.sub(lambda match: f"{match.group(1)}{match.group(2)}***", text)
    return text


def _has_sandbox_endpoint(exchange: Any) -> bool:
    urls = getattr(exchange, "urls", {}) or {}
    test_urls = urls.get("test") if isinstance(urls, dict) else None
    return isinstance(test_urls, dict) and bool(test_urls)


def _sandbox_active(exchange: Any) -> bool:
    urls = getattr(exchange, "urls", {}) or {}
    api = urls.get("api") if isinstance(urls, dict) else None
    if not isinstance(api, dict):
        return False
    values = [str(value).lower() for value in api.values() if isinstance(value, str)]
    return any(token in value for value in values for token in _SANDBOX_URL_TOKENS)


def _enable_sandbox(exchange: Any, exchange_id: str) -> None:
    if not _has_sandbox_endpoint(exchange):
        raise LiveTradingBlocked(
            f"{exchange_id} meldet keinen ccxt-Sandbox-/Testnet-Endpunkt. "
            "Sandbox-Modus ist fuer diese Boerse nicht verfuegbar."
        )
    setter = getattr(exchange, "setSandboxMode", None)
    if not callable(setter):
        raise LiveTradingBlocked(f"{exchange_id} unterstuetzt keinen Sandbox-Modus in ccxt.")
    try:
        setter(True)
    except Exception as exc:
        raise LiveTradingBlocked(
            f"Sandbox-Modus konnte nicht aktiviert werden: {_masked_message(exc)}"
        ) from None
    if not _sandbox_active(exchange):
        raise LiveTradingBlocked(
            f"{exchange_id} zeigt nach der Aktivierung keinen Testnet-Endpunkt. "
            "Aus Sicherheitsgruenden wird nichts gesendet."
        )


def _build_exchange(config: LiveConfig, exchange_factory: ExchangeFactory | None) -> Any:
    load_dotenv(override=False)
    exchange_id = config.exchange_id
    params: dict[str, Any] = {
        "enableRateLimit": config.enable_rate_limit,
        "timeout": config.request_timeout_ms,
    }

    factory = exchange_factory
    if factory is None:
        exchange_class = getattr(ccxt, exchange_id, None)
        if exchange_class is None:
            raise LiveTradingBlocked(f"Die Boerse {exchange_id} ist in ccxt nicht verfuegbar.")
        factory = exchange_class

    try:
        exchange = factory(params)
    except Exception as exc:
        raise LiveTradingBlocked(
            f"Exchange-Client konnte nicht erstellt werden: {_masked_message(exc)}"
        ) from None

    if config.sandbox:
        _enable_sandbox(exchange, exchange_id)

    prefix = exchange_id.upper()
    key_name = _credential_env(exchange_id, "TESTNET_API_KEY" if config.sandbox else "API_KEY")
    secret_name = _credential_env(
        exchange_id, "TESTNET_API_SECRET" if config.sandbox else "API_SECRET"
    )
    key = os.getenv(key_name) or (
        os.getenv(_credential_env(exchange_id, "API_KEY")) if config.sandbox else None
    )
    secret = os.getenv(secret_name) or (
        os.getenv(_credential_env(exchange_id, "API_SECRET")) if config.sandbox else None
    )
    if not key or not secret:
        raise LiveTradingBlocked(
            f"API-Schluessel fuer {exchange_id} fehlen. Nur Handel erlauben, "
            "niemals Abheben; keine Seed-Phrase und kein Private Key verwenden."
        )

    try:
        exchange.apiKey = key
        exchange.secret = secret
    except Exception as exc:
        raise LiveTradingBlocked(
            f"API-Schluessel konnten nicht gesetzt werden: {_masked_message(exc)}"
        ) from None
    return exchange


def _positive_float(value: Any, label: str) -> float:
    number = float(Decimal(str(value)))
    if not (number > 0):
        raise ValueError(f"{label} muss groesser als 0 sein.")
    return number


class CcxtExecutionAdapter:
    """Exchange adapter implementing the shared execution boundary."""

    def __init__(self, exchange: Any, config: LiveConfig, guard: Any | None = None) -> None:
        self._exchange = exchange
        self._config = config
        self._guard = guard

    def __repr__(self) -> str:  # never expose the exchange object in logs
        return (
            f"CcxtExecutionAdapter(mode={self._config.mode}, "
            f"exchange={self._config.exchange_id}, sandbox={self._config.sandbox})"
        )

    def _call(self, label: str, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except Exception as exc:
            raise RuntimeError(f"{label} fehlgeschlagen: {_masked_message(exc)}") from None

    def _check_guard(self, order: ExecutionOrder) -> None:
        if self._guard is None:
            return
        authorize = getattr(self._guard, "authorize", None)
        if not callable(authorize):
            raise LiveTradingBlocked("Die Risiko-Schicht stellt keine authorize(order)-Methode bereit.")
        verdict = authorize(order)
        if verdict is False:
            raise LiveTradingBlocked("Die Risiko-Schicht hat die Order blockiert.")
        if isinstance(verdict, dict) and not verdict.get("allowed", True):
            reason = verdict.get("reason", "keine Begruendung")
            raise LiveTradingBlocked(f"Die Risiko-Schicht hat die Order blockiert: {reason}")

    def submit(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        return self.place_order(order, client_order_id=client_order_id)

    def place_order(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        self._check_guard(order)
        side = str(order.side).strip().lower()
        if side not in {"buy", "sell"}:
            raise ValueError(f"Nicht unterstuetzte Orderseite: {order.side}")
        quantity = _positive_float(order.quantity, "Die Menge")
        price = _positive_float(order.price, "Der Preis")

        params: dict[str, Any] = {}
        if client_order_id:
            params["clientOrderId"] = client_order_id

        return self._call(
            "Orderplatzierung",
            self._exchange.createLimitOrder,
            order.symbol,
            side,
            quantity,
            price,
            params,
        )

    def cancel_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        return self._call("Stornierung", self._exchange.cancel_order, order_id, symbol)

    def get_order_status(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        return self._call("Orderstatus", self._exchange.fetch_order, order_id, symbol)

    def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return self._call("Offene Orders", self._exchange.fetch_open_orders, symbol)

    def get_balances(self) -> dict[str, Any]:
        return self._call("Salden", self._exchange.fetch_balance)

    def get_positions(self) -> list[dict[str, Any]]:
        has_positions = (getattr(self._exchange, "has", {}) or {}).get("fetchPositions")
        if not has_positions:
            return []
        return self._call("Positionen", self._exchange.fetch_positions)


def create_ccxt_adapter(
    config: LiveConfig | None = None,
    *,
    guard: Any | None = None,
    sandbox: bool = False,
    exchange_factory: ExchangeFactory | None = None,
) -> CcxtExecutionAdapter:
    """Create a guarded adapter. Paper mode never calls this function."""
    mode = "sandbox" if sandbox else "live"
    cfg = config or load_live_config(mode=mode)
    if cfg.mode != mode or cfg.sandbox != sandbox:
        cfg = replace(cfg, mode=mode, sandbox=sandbox)

    live_prefix = "Wallet-/Live-Ausführung ist gesperrt. "
    gate = evaluate_gates(cfg)
    if not gate.allowed:
        prefix = live_prefix if mode == "live" else "Sandbox-Start verweigert. "
        detail = "; ".join(gate.reasons)
        raise LiveTradingBlocked(f"{prefix}Start verweigert: {detail}".strip())
    if mode == "live":
        raise LiveTradingBlocked(
            live_prefix + "Echte Live-Orders bleiben bis Phase 6 deaktiviert (Phase 1)."
        )

    exchange = _build_exchange(cfg, exchange_factory)
    return CcxtExecutionAdapter(exchange, cfg, guard=guard)


# Explicit name from the phase-1 requirements. It is the same guarded ccxt
# adapter; real live order submission remains disabled until Phase 6.
LiveExecutionAdapter = CcxtExecutionAdapter
