# Factorio HUD (factorio-hud-bridge)

In-game production-chain panel for Factorio 2.1 / Space Age.

Click the circuit button in the top-left mod button bar to open the panel. Hover
(or open) any crafter or mining drill and the panel shows what it takes to keep
**that machine** running at its real speed:

- **Machines needed**: every building in the chain. The grey `→ N` column is the
  whole number of buildings to place. "Hand-craft (you)" appears before you've
  unlocked a building that can make a step, and shows how much of your own
  crafting time it takes.
- **Raw inputs**: ores, crude oil, water and so on, per second.
- **Byproducts**: extra outputs (for example heavy/light oil from advanced oil processing).
- **Needs research**: inputs your force can't make yet, with the technology that
  unlocks them, how many prerequisites are still missing, and progress if it's
  being researched. Click the technology to open it in the tech tree.

The magnifier button in the panel's title bar cycles the size **Normal → Large →
Compact**, changing the width, the results area and the text size. Each size has a
standard height that only grows (then scrolls) when the chain needs more room. Your
choice is remembered. The ⋮ button is reserved for future options.

The **Totals | Structure** switch picks the view. **Totals** sums the chain as above.
**Structure** shows the multi-level bill of materials: every part indented under
the parent that consumes it, with the quantity per parent (×), the rate at the
current target and the machines that part needs. Click **-** / **+** to collapse or
expand a branch. A part used by several parents is shown in full once, then
marked *see above*. For example, red science is copper plate (← copper ore) plus
gear (← iron plate ← iron ore).

When nothing is hovered, pick any item and a target rate in the **Make … at …** strip,
or choose a belt speed from the **Belt speed…** dropdown: a full belt (yellow 15/s,
red 30/s, blue 45/s, turbo 60/s) or one lane (half that). With "Use my research" on,
only belts you've unlocked are listed.

## Use my research (on by default)

With the checkbox on, the chain only uses what your force has actually unlocked:

- recipes your force has enabled (for example basic oil processing until advanced
  oil processing is researched)
- the fastest building you can build: one whose item has an unlocked recipe, or
  one you've already placed somewhere
- research productivity bonuses (recipe productivity techs, mining productivity)
  and mining with fluid (uranium needs it)

Turn it off for the theoretical best: every recipe, the fastest building in the
game, and no research bonuses.

The hovered machine itself always uses its real numbers: its actual recipe, speed
(modules, beacons, quality), module/beacon/base productivity plus the recipe's
research productivity, capped at the recipe's maximum. For drills it also uses
mining productivity and, for pumpjacks, the well's yield.

## Your planet

Something only counts as **mined** if its resource spawns on the planet you're
standing on. On Nauvis, sulfuric acid is made in a chemical plant; on Vulcanus it's
pumped from geysers. If a part's resource is on another planet and nothing else
makes it (tungsten ore on Nauvis), it's shown as mined and noted as imported.
On a space platform the chain is planned for Nauvis.

## Live web view

Run this once, from the repo:

```
.venv/bin/python -m factorio_hud.liveview
```

It opens `http://127.0.0.1:8765` and waits. In game, press **Send to web** (the
export icon in the panel's title bar) to send what the panel shows, or hover a
machine and press **Ctrl+Shift+W** (rebindable under Controls) to send that machine
with its real recipe, speed and productivity. The page swaps in the new flow graph
straight away, with no reload. The mod writes `script-output/factorio-hud/live.json`
and the server watches it, because a mod can only write files.

## Bill of materials export

```
/fhud-bom electronic-circuit 15
```

Builds the item's product structure (multi-level bill of materials: one node per
part, parent→child quantities, low-level codes, where-used, loops flagged) using
your research setting. It writes it, with the requirements at the given rate, the
ratios per 1/s and the perfect whole-machine ratio, to
`script-output/factorio-hud/bom-<item>.json`. Read it with
`python -m factorio_hud.bom electronic-circuit --inputs iron-ore=15,copper-ore=15`
(run from the repo with `PYTHONPATH=src`). For a drawn node view (a left-to-right pipeline graph:
sources on the left, arrows sized by flow rate, loops dashed; laid out by Graphviz), run
`python -m factorio_hud.flowgraph electronic-circuit --open`. See [docs/product-structure.md](../../docs/product-structure.md).

## Install

```bash
./scripts/install_mod.sh
```

This symlinks `mod/factorio-hud-bridge` into `~/Library/Application Support/factorio/mods`,
so edits take effect the next time a save is loaded.

## Tests

```bash
./scripts/test_mod.sh
```

Runs the game headless (`--benchmark`) with Space Age and a test mod
(`tests/fhud-test`). The test mod builds machines on a fresh map and checks the
solver, the research snapshot and the live-entity readings against numbers
measured in the engine. It also checks the bill of materials: its invariants, and
that its explosion equals the solver for every product. After the game run, the
runner tests the Python BOM model without the game (`scripts/smoke_bom.py`) and
recomputes every BOM export in Python (`scripts/check_bom.py`). It uses its own
config and data folder (`.test-run/`), so it doesn't touch your saves and can run
while the game is open.

## External HUD

The mod still writes the hovered machine to `script-output/factorio-hud/state.json`
for the external Python HUD. Set `BROADCAST_ENABLED = false` in `control.lua` to
turn that off.
