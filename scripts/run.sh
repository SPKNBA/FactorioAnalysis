#!/usr/bin/env bash
# Convenience launcher. Rebuilds the recipe DB if missing, then starts the HUD.
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -d .venv ]]; then
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip >/dev/null
    .venv/bin/pip install -e . >/dev/null
fi

source .venv/bin/activate

if [[ ! -f data/recipes.json ]]; then
    echo "[run.sh] building recipe DB (one-time; requires Factorio installed)…"
    python3 scripts/build_recipe_db.py
fi

exec factorio-hud
