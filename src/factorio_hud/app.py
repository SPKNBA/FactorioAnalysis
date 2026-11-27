"""Entry point for the Factorio HUD."""
from __future__ import annotations

import sys
from pathlib import Path

from PyQt6 import QtGui, QtWidgets

from .db import load_db
from .theme import STYLE
from .ui import HudWindow

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = REPO_ROOT / "data" / "recipes.json"


def main() -> int:
    if not DB_PATH.exists():
        sys.stderr.write(
            f"Recipe DB not found at {DB_PATH}.\n"
            "Run `python scripts/build_recipe_db.py` first.\n"
        )
        return 1

    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("Factorio HUD")
    app.setStyleSheet(STYLE)

    # Pre-set a Factorio-ish font if available.
    fdb_families = set(QtGui.QFontDatabase.families())
    for pref in ("Helvetica Neue", "San Francisco", "Arial"):
        if pref in fdb_families:
            app.setFont(QtGui.QFont(pref, 11))
            break

    db = load_db(DB_PATH)
    win = HudWindow(db)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
