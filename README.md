# Factorio HUD

Always-on-top, Factorio-themed HUD + ratio calculator for **Factorio: Space Age**.
Data is extracted directly from your installed game bundle, so it always matches your
actual version. Optionally pairs with a tiny companion mod so the HUD automatically
shows the chain for whatever machine you're looking at in-game.

## Two modes

- **Manual** — pick a product and a rate; HUD shows the full production chain.
- **Linked (via companion mod)** — hover or open any assembler / furnace / foundry /
  chem plant / EM plant / biochamber / cryo plant / mining drill. The HUD switches to
  a "Linked" strip showing that entity, its current recipe, and the chain to feed it,
  scaled to its *actual* throughput (base speed × module/beacon speed × productivity).

## Setup (macOS)

```bash
# 1. External HUD
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
python scripts/build_recipe_db.py    # one-time; re-run after a Factorio update
factorio-hud                         # or: ./scripts/run.sh

# 2. (Optional) Companion mod for Linked mode
./scripts/install_mod.sh             # symlinks mod/ into Factorio's mods dir
# then enable "Factorio HUD Bridge" from the in-game Mods screen
```

`build_recipe_db.py` invokes `/Applications/factorio.app/Contents/MacOS/factorio --dump-data`
in an isolated write dir (so it never fights a running game), then condenses the ~30 MB
dump down to a single lean `data/recipes.json`.

## Repo layout

```
src/factorio_hud/
  app.py            entry point
  bridge.py         watches script-output/factorio-hud/state.json
  db.py             typed recipe/machine/resource DB
  engine.py         production-chain solver (prod + speed overrides)
  launcher.py       open -a Factorio.app
  theme.py          Factorio-colored QSS
  ui.py             frameless always-on-top window
mod/factorio-hud-bridge/
  info.json, control.lua   small broadcast-only mod
scripts/
  build_recipe_db.py       dump Factorio data, condense to recipes.json
  install_mod.sh           symlink mod into Factorio's mods directory
  run.sh                   one-liner: venv + DB + HUD
  smoke_engine.py          sanity-check known ratios
  smoke_ui.py              boot the HUD, snapshot sample states
  smoke_bridge.py          drive the bridge with fixture state.json
```

## Status

- ✅ assembling-machine 1/2/3, stone/steel/electric furnace, foundry, EM plant,
      biochamber, chem plant, oil refinery, cryo plant, centrifuge, recycler, rocket silo.
- ✅ mining drills (burner / electric / big) incl. fluid-consuming resources like uranium.
- ✅ productivity bonus + effective machine speed from the linked entity (modules + beacons
      + research all baked in by the mod).
- ✅ byproduct accounting; probabilistic outputs (uranium processing); circular-recipe
      loop breaking (kovarex, coal-liquefaction).
- ⏳ Beacon placement awareness in manual mode. (Linked mode already picks this up via the
    entity's `speed_bonus`.)
- ⏳ Quality tiers.
- ⏳ "Current research" and "selected area" context modes.
