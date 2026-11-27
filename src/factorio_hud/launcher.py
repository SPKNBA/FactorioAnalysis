"""Launch the installed Factorio.app without blocking the HUD."""
from __future__ import annotations

import subprocess
from pathlib import Path

FACTORIO_APP = Path("/Applications/factorio.app")


def is_installed() -> bool:
    return FACTORIO_APP.exists()


def launch() -> bool:
    if not is_installed():
        return False
    # macOS `open -a` detaches from this process so the HUD stays alive and responsive.
    subprocess.Popen(["open", "-a", str(FACTORIO_APP)])
    return True


def is_running() -> bool:
    try:
        out = subprocess.check_output(["pgrep", "-x", "factorio"], text=True)
        return bool(out.strip())
    except subprocess.CalledProcessError:
        return False
