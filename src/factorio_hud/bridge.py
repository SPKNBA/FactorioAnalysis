"""Watches script-output/factorio-hud/state.json written by the companion mod.

Emits Qt signals when the player's focus changes: `context_changed(EntityContext)`
when an entity is selected or opened, `context_cleared()` when there is no entity
context (menu, map view, no mod installed, mod disabled, Factorio not running).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PyQt6 import QtCore

STATE_FILE = Path.home() / "Library/Application Support/factorio/script-output/factorio-hud/state.json"
POLL_MS = 500          # fallback poll when QFileSystemWatcher misses a write


@dataclass(frozen=True)
class EntityContext:
    name: str                 # prototype name, e.g. "assembling-machine-3"
    type: str                 # "assembling-machine" | "furnace" | "rocket-silo" | "mining-drill"
    recipe: str | None        # e.g. "electronic-circuit"
    crafting_speed: float     # effective speed (incl. modules + beacons + research)
    speed_bonus: float
    productivity_bonus: float
    consumption_bonus: float
    modules: tuple[tuple[str, int], ...]
    surface: str
    unit_number: int
    opened: bool              # True if player opened the entity's GUI (not just hover)

    @property
    def is_crafter(self) -> bool:
        return self.type in ("assembling-machine", "furnace", "rocket-silo")


class Bridge(QtCore.QObject):
    context_changed = QtCore.pyqtSignal(object)   # EntityContext
    context_cleared = QtCore.pyqtSignal()
    status_changed = QtCore.pyqtSignal(str)       # human-readable status

    def __init__(self, state_file: Path | None = None, parent=None):
        super().__init__(parent)
        # Resolve at call-time so tests can monkey-patch bridge.STATE_FILE.
        self.state_file = state_file if state_file is not None else STATE_FILE
        self._last_mtime: float | None = None
        self._last_entity: EntityContext | None = None
        self._enabled = True

        self._watcher = QtCore.QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_file_changed)
        self._watcher.directoryChanged.connect(self._on_dir_changed)
        self._attach()

        # Polling fallback — QFileSystemWatcher is unreliable on macOS for files
        # the OS considers "just created" after rotation. 500ms is cheap.
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    # --- public API ---

    def set_enabled(self, on: bool) -> None:
        """Pause/resume signal emission (user toggles 'Follow in-game')."""
        self._enabled = on
        if on:
            self._poll()
        else:
            self.status_changed.emit("Follow off")

    def current(self) -> EntityContext | None:
        return self._last_entity

    # --- internals ---

    def _attach(self) -> None:
        # Watch the file if it exists, else the parent directory so we catch creation.
        if self.state_file.exists():
            if self.state_file.as_posix() not in self._watcher.files():
                self._watcher.addPath(self.state_file.as_posix())
        parent = self.state_file.parent
        parent.mkdir(parents=True, exist_ok=True)
        if parent.as_posix() not in self._watcher.directories():
            self._watcher.addPath(parent.as_posix())

    def _on_file_changed(self, _path: str) -> None:
        self._poll()
        # Re-add — QFileSystemWatcher drops the path after certain write patterns.
        self._attach()

    def _on_dir_changed(self, _path: str) -> None:
        self._attach()
        self._poll()

    def _poll(self) -> None:
        if not self._enabled:
            return
        if not self.state_file.exists():
            self._emit_cleared("waiting for mod (state file not found)")
            return
        try:
            stat = self.state_file.stat()
        except OSError:
            self._emit_cleared("state file unreadable")
            return
        if self._last_mtime is not None and stat.st_mtime == self._last_mtime:
            return
        self._last_mtime = stat.st_mtime
        try:
            state = json.loads(self.state_file.read_text())
        except (OSError, json.JSONDecodeError):
            # Could race with the mod rewriting the file. Try again next tick.
            return
        self._apply(state)

    def _apply(self, state: dict) -> None:
        context = state.get("context", "none")
        if context != "entity":
            self._emit_cleared("no entity in focus")
            return

        e = state.get("entity") or {}
        try:
            ctx = EntityContext(
                name=str(e["name"]),
                type=str(e["type"]),
                recipe=e.get("recipe"),
                crafting_speed=float(e.get("crafting_speed", 0.0)),
                speed_bonus=float(e.get("speed_bonus", 0.0)),
                productivity_bonus=float(e.get("productivity_bonus", 0.0)),
                consumption_bonus=float(e.get("consumption_bonus", 0.0)),
                modules=tuple((m["name"], int(m.get("count", 1))) for m in e.get("modules", [])),
                surface=str(e.get("surface", "")),
                unit_number=int(e.get("unit_number", 0)),
                opened=bool(e.get("opened", False)),
            )
        except (KeyError, TypeError, ValueError):
            self._emit_cleared("malformed entity payload")
            return

        if self._last_entity != ctx:
            self._last_entity = ctx
            self.status_changed.emit(f"Linked: {ctx.name}" + (f" → {ctx.recipe}" if ctx.recipe else ""))
            self.context_changed.emit(ctx)

    def _emit_cleared(self, status: str) -> None:
        if self._last_entity is not None:
            self._last_entity = None
            self.context_cleared.emit()
        self.status_changed.emit(status)
