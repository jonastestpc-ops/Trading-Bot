"""One-process worker coordination for the local paper simulation."""
from __future__ import annotations

from threading import Lock, Thread
from typing import Any, Callable

_LOCK = Lock()
_ACTIVE_WORKER: Thread | None = None


def worker_is_alive() -> bool:
    with _LOCK:
        return _ACTIVE_WORKER is not None and _ACTIVE_WORKER.is_alive()


def start_worker(target: Callable[..., Any], *args: Any) -> bool:
    """Start at most one simulation worker in this Streamlit process."""
    global _ACTIVE_WORKER
    with _LOCK:
        if _ACTIVE_WORKER is not None and _ACTIVE_WORKER.is_alive():
            return False
        _ACTIVE_WORKER = Thread(target=target, args=args, daemon=True, name="paper-simulation")
        _ACTIVE_WORKER.start()
        return True
