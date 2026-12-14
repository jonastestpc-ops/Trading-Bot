"""ccxt exchange adapter behind the stable execution interface.

This module is the only exchange-facing part of the live path. It is generic:
all rules come from ccxt markets and all calls go through ccxt methods. There
is no exchange-specific strategy or risk logic here, and no wallet support.
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import os
from pathlib import Path
import re
from typing import Any, Callable
import uuid

import ccxt
from dotenv import load_dotenv

from ..execution import ExecutionOrder, LiveTradingBlocked
from .config import LiveConfig, load_live_config
from .gates import evaluate_gates
from .kill_switch import active_kill_paths, default_kill_paths
from .order_lifecycle import (
    CANCELED,
    EXPIRED,
    FILLED,
    NEW,
    PARTIALLY_FILLED,
    REJECTED,
    UNKNOWN,
    OrderLifecycle,
    normalize_status,
)
from .order_validation import (
    SymbolRules,
    ValidatedOrder,
    load_symbol_rules,
    validate_and_round,
)
from .reconciliation import ReconciliationResult, compare_positions
from .retry import RateLimiter, RetryPolicy, is_retryable_error
from .stops import build_stop_plan, place_protective_stop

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

    key_name = _credential_env(
        exchange_id, "TESTNET_API_KEY" if config.sandbox else "API_KEY"
    )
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


def build_readonly_exchange(config: LiveConfig, exchange_factory: ExchangeFactory | None = None) -> Any:
    """Build a sandbox exchange client for read-only diagnostics.

    Callers must only use read methods on the returned object. Order creation
    is never performed or authorized by this helper.
    """
    if not config.sandbox or config.mode != "sandbox":
        raise LiveTradingBlocked("Read-only-Prüfung ist nur im Sandbox-Modus erlaubt.")
    return _build_exchange(config, exchange_factory)


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


class CcxtExecutionAdapter:
    """Generic, idempotent exchange adapter implementing the shared boundary."""

    def __init__(
        self,
        exchange: Any,
        config: LiveConfig,
        guard: Any | None = None,
        *,
        retry_policy: RetryPolicy | None = None,
        rate_limiter: RateLimiter | None = None,
        local_positions_provider: Callable[[], list[dict[str, Any]]] | None = None,
        alert: Callable[[str], None] | None = None,
        kill_paths: tuple[Path, ...] | list[Path] | None = None,
    ) -> None:
        self._exchange = exchange
        self._config = config
        self._guard = guard
        self._orders = OrderLifecycle()
        self._rules_cache: dict[str, SymbolRules] = {}
        self._retry = retry_policy or RetryPolicy(
            attempts=config.max_order_attempts,
            base_delay_seconds=config.retry_base_delay_seconds,
        )
        self._rate_limiter = rate_limiter or RateLimiter(config.min_request_interval_seconds)
        self._local_positions_provider = local_positions_provider
        self._alert = alert
        self._halted_reason: str | None = None
        self._stops: dict[str, list[dict[str, Any]]] = {}
        self._stop_covered: dict[str, Decimal] = {}
        self._stop_fallback: dict[str, str] = {}
        self._kill_paths = tuple(kill_paths) if kill_paths is not None else default_kill_paths()

    def __repr__(self) -> str:  # never expose the exchange object in logs
        return (
            f"CcxtExecutionAdapter(mode={self._config.mode}, "
            f"exchange={self._config.exchange_id}, sandbox={self._config.sandbox})"
        )

    @property
    def halted(self) -> bool:
        return self._halted_reason is not None

    @property
    def halted_reason(self) -> str | None:
        return self._halted_reason

    def _invoke(self, method: Callable[..., Any], *args: Any, retry: bool = True, **kwargs: Any) -> Any:
        self._rate_limiter.wait()
        if retry:
            return self._retry.call(method, *args, **kwargs)
        return method(*args, **kwargs)

    def _call(
        self,
        label: str,
        method: Callable[..., Any],
        *args: Any,
        retry: bool = True,
        **kwargs: Any,
    ) -> Any:
        try:
            return self._invoke(method, *args, retry=retry, **kwargs)
        except Exception as exc:
            raise RuntimeError(f"{label} fehlgeschlagen: {_masked_message(exc)}") from None

    def _halt(self, reason: str) -> None:
        self._halted_reason = reason
        if self._alert is not None:
            self._alert(_masked_message(f"HANDELSSTOPP: {reason}"))

    def _ensure_trading_allowed(self) -> None:
        if active_kill_paths(self._kill_paths):
            raise LiveTradingBlocked("NOT-AUS aktiv: neue Orders sind blockiert.")
        if self._halted_reason is not None:
            raise LiveTradingBlocked(f"Handel ist gestoppt: {self._halted_reason}")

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

    @staticmethod
    def _new_client_id(order: ExecutionOrder) -> str:
        safe = "".join(char if char.isalnum() else "-" for char in order.symbol)[:24]
        return f"LC-{safe}-{uuid.uuid4().hex[:12].upper()}"

    def _symbol_rules(self, symbol: str) -> SymbolRules:
        if symbol not in self._rules_cache:
            self._rules_cache[symbol] = self._call(
                "Marktregeln", load_symbol_rules, self._exchange, symbol
            )
        return self._rules_cache[symbol]

    @staticmethod
    def _matches_client_id(payload: dict[str, Any], client_order_id: str) -> bool:
        values = (
            payload.get("clientOrderId"),
            payload.get("client_order_id"),
            payload.get("client_id"),
            (payload.get("params") or {}).get("clientOrderId")
            if isinstance(payload.get("params"), dict)
            else None,
        )
        return any(value == client_order_id for value in values)

    def _find_exchange_order(self, symbol: str, client_order_id: str) -> dict[str, Any] | None:
        """Check exchange state first after an unclear submit; never resend blindly."""
        try:
            payload = self._call(
                "Ordersuche",
                self._exchange.fetch_order,
                client_order_id,
                symbol,
                {"clientOrderId": client_order_id},
            )
            if isinstance(payload, dict) and self._matches_client_id(payload, client_order_id):
                return payload
        except RuntimeError:
            pass
        try:
            orders = self._call("Offene Orders", self._exchange.fetch_open_orders, symbol)
        except RuntimeError:
            return None
        if isinstance(orders, list):
            for payload in orders:
                if isinstance(payload, dict) and self._matches_client_id(payload, client_order_id):
                    return payload
        return None

    @staticmethod
    def _reject_terminal(record: Any) -> None:
        if record.status in {REJECTED, EXPIRED}:
            raise LiveTradingBlocked(f"Order wurde nicht ausgefuehrt: {record.status} ({record.client_order_id}).")

    def _record_result(
        self,
        record: Any,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        base = {
            "id": record.exchange_order_id or record.client_order_id,
            "client_order_id": record.client_order_id,
            "status": record.status,
            "symbol": record.symbol,
            "side": record.side,
            "requested_quantity": str(record.requested_quantity),
            "filled_quantity": str(record.filled_quantity),
            "remaining_quantity": str(record.remaining_quantity),
            "limit_price": str(record.limit_price),
        }
        return {**(payload or {}), **base}

    def _validated(self, order: ExecutionOrder, side: str, rules: SymbolRules) -> ValidatedOrder:
        price = _decimal(order.price)
        quantity = _decimal(order.quantity)
        reference = _decimal(order.reference_price) if order.reference_price is not None else price
        return validate_and_round(
            symbol=order.symbol,
            side=side,
            amount=quantity,
            price=price,
            rules=rules,
            max_slippage_pct=self._config.max_slippage_pct,
            reference_price=reference,
        )

    def _maybe_place_stop(self, record: Any, rules: SymbolRules) -> None:
        if active_kill_paths(self._kill_paths):
            # A protective stop is still an exchange order. After a Not-Aus no
            # new exchange order may be submitted, even if it reduces risk.
            self._stop_fallback[record.client_order_id] = "NOT-AUS aktiv"
            if self._alert is not None:
                self._alert("Schutz-Stopp nach NOT-AUS nicht gesetzt.")
            return
        if record.side != "buy" or record.filled_quantity <= 0:
            return
        covered = self._stop_covered.get(record.client_order_id, Decimal("0"))
        extra = record.filled_quantity - covered
        if extra <= 0:
            return
        entry_price = record.average_price or record.limit_price
        plan = build_stop_plan(
            record,
            covered_quantity=extra,
            entry_price=entry_price,
            stop_loss_pct=self._config.protective_stop_pct,
            price_step=rules.price_step,
        )
        result = place_protective_stop(self._exchange, plan, call=self._call)
        if result.placed:
            self._stops.setdefault(record.client_order_id, []).append(result.payload or {})
            self._stop_covered[record.client_order_id] = record.filled_quantity
        else:
            self._stop_fallback[record.client_order_id] = result.reason
            if self._alert is not None:
                self._alert(f"Kein boersenzeitiger Schutz-Stopp: {result.reason}")

    def submit(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        return self.place_order(order, client_order_id=client_order_id)

    def place_order(self, order: ExecutionOrder, client_order_id: str | None = None) -> dict[str, Any]:
        """Place one idempotent limit order; recover state before any retry."""
        self._ensure_trading_allowed()
        self._check_guard(order)

        client_id = client_order_id or self._new_client_id(order)
        existing = self._orders.get(client_order_id=client_id)
        if existing is not None:
            self._reject_terminal(existing)
            return self._record_result(existing, existing.raw)

        side = str(order.side).strip().lower()
        rules = self._symbol_rules(order.symbol)
        try:
            validated = self._validated(order, side, rules)
        except ValueError as exc:
            raise LiveTradingBlocked(f"Order vor dem Senden abgelehnt: {exc}") from None

        record, created = self._orders.get_or_create(
            client_id,
            validated.symbol,
            validated.side,
            validated.amount,
            validated.price,
        )
        if not created:
            return self._record_result(record, record.raw)

        params = {"clientOrderId": client_id}
        try:
            payload = self._invoke(
                self._exchange.createLimitOrder,
                validated.symbol,
                validated.side,
                float(validated.amount),
                float(validated.price),
                params,
                retry=False,
            )
        except Exception as exc:
            if is_retryable_error(exc):
                found = self._find_exchange_order(validated.symbol, client_id)
                if found is not None:
                    updated = self._orders.update(client_id, payload=found)
                    self._reject_terminal(updated)
                    self._maybe_place_stop(updated, rules)
                    return self._record_result(updated, payload=found)
                self._orders.update(client_id, status=UNKNOWN)
                raise LiveTradingBlocked(
                    f"Orderstatus nach Netzwerkfehler unklar ({client_id}); nicht erneut gesendet. "
                    f"{_masked_message(exc)}"
                ) from None
            self._orders.update(client_id, status=REJECTED)
            raise RuntimeError(f"Order abgelehnt: {_masked_message(exc)}") from None

        if not isinstance(payload, dict):
            self._orders.update(client_id, status=UNKNOWN)
            raise RuntimeError("Die Boerse lieferte keine lesbare Order-Antwort.")
        updated = self._orders.update(client_id, payload=payload)
        self._reject_terminal(updated)
        if updated.status == NEW or (updated.status == UNKNOWN and not updated.exchange_order_id):
            updated = self._orders.update(client_id, status="submitted")
        if updated.exchange_order_id is None:
            updated = self._orders.update(client_id, exchange_order_id=client_id)
        self._maybe_place_stop(updated, rules)
        return self._record_result(updated, payload=payload)

    def cancel_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        payload = self._call("Stornierung", self._exchange.cancel_order, order_id, symbol)
        record = self._orders.get(exchange_order_id=order_id) or self._orders.get(client_order_id=order_id)
        if record is not None:
            updated = self._orders.update(record.client_order_id, status=CANCELED, payload=payload)
            return self._record_result(updated, payload if isinstance(payload, dict) else None)
        return {"id": order_id, "status": CANCELED, "cancelled": True}

    def get_order_status(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        record = self._orders.get(exchange_order_id=order_id) or self._orders.get(client_order_id=order_id)
        lookup_id = record.exchange_order_id or order_id if record is not None else order_id
        payload = self._call("Orderstatus", self._exchange.fetch_order, lookup_id, symbol)
        if not isinstance(payload, dict):
            raise RuntimeError("Die Boerse lieferte keinen lesbaren Orderstatus.")
        if record is None:
            return {**payload, "status": normalize_status(payload.get("status"))}
        updated = self._orders.update(record.client_order_id, payload=payload)
        self._maybe_place_stop(updated, self._symbol_rules(updated.symbol))
        return self._record_result(updated, payload)

    def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        orders = self._call("Offene Orders", self._exchange.fetch_open_orders, symbol)
        if not isinstance(orders, list):
            raise RuntimeError("Die Boerse lieferte keine Liste offener Orders.")
        for payload in orders:
            if not isinstance(payload, dict):
                continue
            exchange_id = payload.get("id") or payload.get("orderId")
            record = None
            if exchange_id is not None:
                record = self._orders.get(exchange_order_id=str(exchange_id))
            client_id = payload.get("clientOrderId") or payload.get("client_order_id")
            if record is None and client_id is not None:
                record = self._orders.get(client_order_id=str(client_id))
            if record is not None:
                self._orders.update(record.client_order_id, payload=payload)
        return orders

    def get_balances(self) -> dict[str, Any]:
        return self._call("Salden", self._exchange.fetch_balance)

    def get_positions(self) -> list[dict[str, Any]]:
        has_positions = (getattr(self._exchange, "has", {}) or {}).get("fetchPositions")
        if not has_positions:
            return []
        return self._call("Positionen", self._exchange.fetch_positions)

    def reconcile(
        self,
        local_positions: list[dict[str, Any]] | None = None,
        *,
        local_cash: Decimal | None = None,
    ) -> ReconciliationResult:
        """Compare exchange balances with local positions; halt and alert on mismatch."""
        balances = self.get_balances()
        if local_positions is None and self._local_positions_provider is not None:
            local_positions = self._local_positions_provider()
        result = compare_positions(
            local_positions,
            balances,
            quote_currency=self._config.quote_currency,
            local_cash=local_cash,
        )
        if not result.ok:
            self._halt("; ".join(result.mismatches))
        return result


def create_ccxt_adapter(
    config: LiveConfig | None = None,
    *,
    guard: Any | None = None,
    sandbox: bool = False,
    exchange_factory: ExchangeFactory | None = None,
    local_positions_provider: Callable[[], list[dict[str, Any]]] | None = None,
    alert: Callable[[str], None] | None = None,
    retry_policy: RetryPolicy | None = None,
    rate_limiter: RateLimiter | None = None,
    reconcile_on_start: bool = True,
    require_guard: bool = False,
    kill_paths: tuple[Path, ...] | list[Path] | None = None,
) -> CcxtExecutionAdapter:
    """Create an adapter. Paper mode never calls this function.

    ``require_guard=True`` is the supported path for any future exchange use:
    it refuses to run without an independent risk guard. The default is kept
    only for the phase-1/2 low-level tests.
    """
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
            live_prefix + "Live-Pilot ist nicht aktiviert. Nur eine explizite Phase-6-Bestaetigung je Order ist erlaubt."
        )
    if require_guard and guard is None:
        raise LiveTradingBlocked("Eine unabhängige Risiko-Schicht ist erforderlich.")

    exchange = _build_exchange(cfg, exchange_factory)
    adapter = CcxtExecutionAdapter(
        exchange,
        cfg,
        guard=guard,
        retry_policy=retry_policy,
        rate_limiter=rate_limiter,
        local_positions_provider=local_positions_provider,
        alert=alert,
        kill_paths=kill_paths,
    )
    if reconcile_on_start:
        adapter.reconcile()
    return adapter


def create_guarded_ccxt_adapter(
    config: LiveConfig | None = None,
    *,
    guard: Any,
    sandbox: bool = False,
    exchange_factory: ExchangeFactory | None = None,
    local_positions_provider: Callable[[], list[dict[str, Any]]] | None = None,
    alert: Callable[[str], None] | None = None,
    retry_policy: RetryPolicy | None = None,
    rate_limiter: RateLimiter | None = None,
    reconcile_on_start: bool = True,
    kill_paths: tuple[Path, ...] | list[Path] | None = None,
) -> CcxtExecutionAdapter:
    """Supported adapter factory: an independent risk guard is mandatory."""
    if guard is None:
        raise LiveTradingBlocked("Eine unabhängige Risiko-Schicht ist erforderlich.")
    return create_ccxt_adapter(
        config,
        guard=guard,
        sandbox=sandbox,
        exchange_factory=exchange_factory,
        local_positions_provider=local_positions_provider,
        alert=alert,
        retry_policy=retry_policy,
        rate_limiter=rate_limiter,
        reconcile_on_start=reconcile_on_start,
        require_guard=True,
        kill_paths=kill_paths,
    )


# Explicit name from the phase-1 requirements. It is the same guarded ccxt
# adapter; real live order submission remains disabled until Phase 6.
LiveExecutionAdapter = CcxtExecutionAdapter
