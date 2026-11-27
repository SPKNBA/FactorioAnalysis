#!/usr/bin/env bash
# Symlinks the factorio-hud-bridge mod into the user's Factorio mods directory
# so local edits take effect without copying each time.
set -euo pipefail

MODS_DIR="$HOME/Library/Application Support/factorio/mods"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO_ROOT/mod/factorio-hud-bridge"
DEST="$MODS_DIR/factorio-hud-bridge"

if [[ ! -d "$SRC" ]]; then
    echo "mod source not found: $SRC" >&2
    exit 1
fi

mkdir -p "$MODS_DIR"

if [[ -L "$DEST" ]]; then
    if [[ "$(readlink "$DEST")" == "$SRC" ]]; then
        echo "mod already linked at $DEST"
        exit 0
    fi
    echo "replacing existing symlink: $DEST"
    rm "$DEST"
elif [[ -e "$DEST" ]]; then
    echo "refusing to clobber existing non-symlink at $DEST" >&2
    echo "move or delete it first, then re-run." >&2
    exit 1
fi

ln -s "$SRC" "$DEST"
echo "linked: $DEST -> $SRC"
echo
echo "Next: start Factorio, open the Mods screen, and enable 'Factorio HUD Bridge'."
echo "Then load a save. The HUD's 'Follow in-game' toggle will light up."
