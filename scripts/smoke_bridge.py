#!/usr/bin/env python3
"""End-to-end verify: fixture state.json → HUD switches to Linked mode → clear → fallback."""
from __future__ import annotations
import json
import sys
import tempfile
from pathlib import Path

from PyQt6 import QtCore, QtWidgets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from factorio_hud import bridge as bridge_mod
from factorio_hud.app import DB_PATH
from factorio_hud.db import load_db
from factorio_hud.theme import STYLE
from factorio_hud.ui import HudWindow

SHOT_DIR = Path(__file__).resolve().parent.parent / "data"


def write_state(path: Path, state: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state))


def dump(win: HudWindow, label: str):
    print(f"\n=== {label} ===")
    print(f" linked        : {win._linked}")
    print(f" link_strip vis: {win.link_strip.isVisible()}")
    print(f" product       : {win.product_combo.currentData()}")
    print(f" rate          : {win.rate_spin.value()} {win.unit_combo.currentText()}")
    print(f" recipe        : {win.recipe_combo.currentData()}")
    print(f" inputs enabled: {win.product_combo.isEnabled()}")
    print(f" machines      : {win.machines_lbl.text()}")
    shot = SHOT_DIR / f"hud_{label}.png"
    win.grab().save(str(shot))
    print(f" screenshot    : {shot}")


def main():
    # Redirect the Bridge to a temp state file for this test.
    with tempfile.TemporaryDirectory(prefix="hud-smoke-") as td:
        state_file = Path(td) / "state.json"
        bridge_mod.STATE_FILE = state_file     # overrides the default at import time

        app = QtWidgets.QApplication(sys.argv)
        app.setStyleSheet(STYLE)
        db = load_db(DB_PATH)
        win = HudWindow(db)
        win.show()
        app.processEvents()
        dump(win, "bridge_empty_fallback")

        # Simulate: player hovers an AM3 making electronic circuits with +30% prod, +50% speed
        write_state(state_file, {
            "version": 1,
            "tick": 100,
            "context": "entity",
            "entity": {
                "name": "assembling-machine-3",
                "type": "assembling-machine",
                "recipe": "electronic-circuit",
                "crafting_speed": 1.875,     # base 1.25 + 50%
                "productivity_bonus": 0.3,
                "speed_bonus": 0.5,
                "consumption_bonus": 0.0,
                "modules": [
                    {"name": "productivity-module-3", "count": 2},
                    {"name": "speed-module-3", "count": 2},
                ],
                "surface": "nauvis",
                "unit_number": 42,
                "opened": False,
            },
        })
        # Nudge the poll loop.
        for _ in range(4):
            QtCore.QThread.msleep(200)
            app.processEvents()
        dump(win, "bridge_linked_am3_ec")

        # Simulate player now hovering a Foundry making casting-iron with +50% prod
        write_state(state_file, {
            "version": 1,
            "tick": 200,
            "context": "entity",
            "entity": {
                "name": "foundry",
                "type": "assembling-machine",
                "recipe": "casting-iron",
                "crafting_speed": 4.0,
                "productivity_bonus": 0.5,
                "speed_bonus": 0.0,
                "consumption_bonus": 0.0,
                "modules": [{"name": "productivity-module-3", "count": 4}],
                "surface": "vulcanus",
                "unit_number": 43,
                "opened": True,
            },
        })
        for _ in range(4):
            QtCore.QThread.msleep(200)
            app.processEvents()
        dump(win, "bridge_linked_foundry_casting")

        # Simulate: player looks away, context cleared
        write_state(state_file, {"version": 1, "tick": 300, "context": "none"})
        for _ in range(4):
            QtCore.QThread.msleep(200)
            app.processEvents()
        dump(win, "bridge_cleared_fallback")

        QtCore.QTimer.singleShot(50, app.quit)
        return app.exec()


if __name__ == "__main__":
    sys.exit(main())
