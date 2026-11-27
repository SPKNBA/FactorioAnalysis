#!/usr/bin/env python3
"""
Boots the HUD, drives a few recomputes, prints a screenshot and verified state.
Does not block — exits after a short event-loop run.
"""
from __future__ import annotations
import sys
from pathlib import Path

from PyQt6 import QtCore, QtWidgets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from factorio_hud.app import DB_PATH
from factorio_hud.db import load_db
from factorio_hud.theme import STYLE
from factorio_hud.ui import HudWindow

SHOT_DIR = Path(__file__).resolve().parent.parent / "data"


def dump_window(win: HudWindow, label: str):
    print(f"\n=== {label} ===")
    print(f"window size: {win.width()}x{win.height()}")
    print(f"product: {win.product_combo.currentData()}")
    print(f"rate: {win.rate_spin.value()} {win.unit_combo.currentText()}")
    print(f"recipe: {win.recipe_combo.currentData()}")
    print(f"raw totals label: {win.raw_lbl.text()}")
    print(f"machines label  : {win.machines_lbl.text()}")
    print(f"byproducts label: {win.byp_lbl.text()}")
    # Dump tree
    def walk(it, depth=0):
        if it is None: return
        pad = "  " * depth
        print(f"{pad}- {it.text(0)}  | {it.text(1)}  | {it.text(2)}  | {it.text(3)}")
        for i in range(it.childCount()):
            walk(it.child(i), depth + 1)
    walk(win.tree.topLevelItem(0))
    shot = SHOT_DIR / f"hud_{label}.png"
    pix = win.grab()
    pix.save(str(shot))
    print(f"screenshot: {shot}")


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    db = load_db(DB_PATH)
    win = HudWindow(db)
    win.show()
    app.processEvents()

    dump_window(win, "default_automation-science")

    # Change to electronic-circuit, 5/s
    idx = win.product_combo.findData("electronic-circuit")
    win.product_combo.setCurrentIndex(idx)
    win.unit_combo.setCurrentText("/s")
    win.rate_spin.setValue(5.0)
    app.processEvents()
    dump_window(win, "ec_5ps")

    # Rocket fuel, 1/s
    idx = win.product_combo.findData("rocket-fuel")
    win.product_combo.setCurrentIndex(idx)
    win.rate_spin.setValue(1.0)
    app.processEvents()
    dump_window(win, "rocket-fuel_1ps")

    QtCore.QTimer.singleShot(50, app.quit)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
