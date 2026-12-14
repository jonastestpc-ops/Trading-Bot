"""File-based emergency stop shared by the risk layer and the dashboard.

Both accepted paths are checked on every order. The files contain no secrets and
are gitignored. A reset is only accepted with the exact manual phrase chosen for
phase 3.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KILL_RESET_PHRASE = "ICH BESTÄTIGE DIE FREIGABE DER RISIKO-SCHICHT"
_KILL_CONTENT = "NOT-AUS aktiv. Freigabe nur mit dem exakten Reset-Satz.\n"


@dataclass(frozen=True)
class KillSwitchStatus:
    active: bool
    paths: tuple[str, ...]

    @property
    def description(self) -> str:
        if not self.active:
            return "Kein Not-Aus aktiv."
        return "NOT-AUS AKTIV: neue Orders sind blockiert. Dateien: " + ", ".join(self.paths)


def default_kill_paths() -> tuple[Path, ...]:
    """Both locations are accepted; either one stops trading immediately."""
    return (ROOT / "KILL", ROOT / "data" / "LIVE_KILL")


def _relative_label(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except ValueError:
        return path.name


def active_kill_paths(paths: tuple[Path, ...] | list[Path] | None = None) -> tuple[Path, ...]:
    candidates = tuple(paths) if paths is not None else default_kill_paths()
    return tuple(path for path in candidates if path.is_file())


def is_kill_active(paths: tuple[Path, ...] | list[Path] | None = None) -> bool:
    return bool(active_kill_paths(paths))


def activate_kill_switch(paths: tuple[Path, ...] | list[Path] | None = None) -> tuple[Path, ...]:
    """Create both kill files so either path can be used to stop the bot."""
    targets = tuple(paths) if paths is not None else default_kill_paths()
    created: list[Path] = []
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_KILL_CONTENT, encoding="utf-8")
        created.append(path)
    return tuple(created)


def clear_kill_switch(paths: tuple[Path, ...] | list[Path] | None = None) -> tuple[Path, ...]:
    """Remove all active kill files. Call only after the exact reset phrase."""
    removed: list[Path] = []
    for path in active_kill_paths(paths):
        path.unlink()
        removed.append(path)
    return tuple(removed)


def reset_kill_switch(
    phrase: str | None,
    paths: tuple[Path, ...] | list[Path] | None = None,
) -> tuple[bool, tuple[str, ...], str]:
    """Return (ok, remaining path labels, message); never accept a near miss."""
    if phrase != KILL_RESET_PHRASE:
        labels = tuple(_relative_label(path) for path in active_kill_paths(paths))
        return False, labels, "Reset verweigert: der Reset-Satz ist nicht exakt."
    removed = clear_kill_switch(paths)
    if not removed:
        return True, (), "Kein aktiver Not-Aus vorhanden."
    return True, (), "Not-Aus zurückgesetzt. Neue Orders sind wieder möglich."


def kill_switch_status(paths: tuple[Path, ...] | list[Path] | None = None) -> KillSwitchStatus:
    active = active_kill_paths(paths)
    return KillSwitchStatus(
        active=bool(active),
        paths=tuple(_relative_label(path) for path in active),
    )
