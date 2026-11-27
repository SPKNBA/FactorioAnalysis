# Product structure (bill of materials)

The foundation for a future flow engine: a manufacturing-style **product structure**
(multi-level bill of materials) for any item, built from the live game state.

## Why this shape

Manufacturing planning (MRP) has settled on a few structures for parent/child parts:

| Structure | What it is | Used here |
|---|---|---|
| **Single-level BOM** | A parent and its direct children with *quantity per* | Each part's `children` |
| **Multi-level / indented BOM** | The whole tree from the top, indented by level | `indented()` |
| **Gozinto graph (DAG)** | One node per part; a shared sub-assembly has several parents instead of being copied under each | The structure itself |
| **Where-used (implosion)** | Which parents consume a part | `where_used()` |
| **Pegging** | The paths from the top down to a part, i.e. why it's needed | `pegging()` (Python) |
| **Summarized BOM** | Total quantity of every part per 1 unit of the top | `ratios()` / `explode(1)` |
| **Low-level code (LLC)** | The deepest level a part appears at | `llc` on every part |
| **Routing** | How a part is made: operation, work centre, cycle time | `op` on every part |

The calculator the HUD used before this was a plain tree: each shared part (iron
plates go into gears, circuits *and* the inserter itself) was recomputed under
every parent. The DAG keeps one node per part. Explosion then walks the parts in
topological (LLC) order, so each part is processed once with its **complete**
demand from all parents. That's what a flow engine needs: one node per item, with
every consumer and every producer attached to it.

Factorio-specific extensions:

- **Co-products / byproducts** live on the operation (`op.byproducts`, per unit of the part).
- **Mining** is an operation too (resource + drill). Fluid-requiring resources link
  the fluid as a child at `fluid_amount / 10` per cycle (measured in-engine).
- **Research**: with "Use my research" on, only unlocked recipes and buildings are
  used. Anything else becomes a `locked` part, recording the reason and the recipe
  or building that would unlock it.
- **Loops** (kovarex, oil cracking, ...) are detected while building. The edge
  that closes the loop is flagged `cycle = true` and its demand is reported as
  *external* supply instead of recursing forever. Solving loops exactly needs
  simultaneous equations or a linear program, which is the flow engine's job;
  the structure just marks where they are.

## Where it lives

| Piece | Role |
|---|---|
| `mod/factorio-hud-bridge/scripts/bom.lua` | **Runtime engine.** Builds the structure in-game from live prototypes, research and the hovered machine. |
| `/fhud-bom <item> [rate]` | Exports it to `script-output/factorio-hud/bom-<item>.json` |
| `src/factorio_hud/bom.py` | **Reference model** for offline analysis, built on **networkx**. The structure is an `nx.DiGraph`. Processing order, LLCs (topological generations), where-used (predecessors), multi-level implosion and explosion (ancestors and descendants), pegging (all simple paths), loops (simple cycles) and the DAG checks all come from networkx. `flow_graph(rate)` gives the material-flow network (child → parent with rates) for a flow engine |
| `src/factorio_hud/flowgraph.py` | **Node view.** Draws the flow network as a left-to-right pipeline with **Graphviz `dot`** (layered layout, crossing minimisation, spline edges). It writes a self-contained HTML page: `python -m factorio_hud.flowgraph <item> --open` |
| `DESIGN.md` | **Web look.** The design system the node view and live page follow: Linear's dark style from [awesome-design-md](https://github.com/VoltAgent/awesome-design-md) (MIT). Change the page by editing to these tokens |
| `src/factorio_hud/liveview.py` | **Live web view.** A localhost server that watches `live.json` (written by *Send to web* / Ctrl+Shift+W in the HUD) and pushes each new graph to the open page over Server-Sent Events |
| `scripts/check_bom.py` | Recomputes every exported number in Python and compares |
| `scripts/smoke_bom.py` | Game-free tests of the model's edge cases |
| `tests/fhud-test` | In-engine tests: structure invariants, explosion == the HUD's calculator for every product, exports |

The maths stays in Lua because a mod can't read external data at runtime. Its only
inbound channels are UDP (behind `--enable-lua-udp`, applied a tick later through
game state) and RCON (hosted servers). Established in-game planners (Factory Planner,
Helmod, Factory Solver, Pocket Planner) all solve inside Lua; Pocket Planner checks
its Lua solver against SciPy offline, which is the same split used here. A deep
structure (space science) builds and solves in about 0.13 ms.

## Ratios

- `explode(s, 1)`: per 1 unit/s of the top item, the units/s of every part, plus
  machines per part and per building type.
- `perfect_ratio(s)`: the smallest output rate at which **every** step runs a whole
  number of machines. If machines per 1/s for each step is `n_i/d_i` in lowest terms,
  the rate is `lcm(d_i) / gcd(n_i)`. Example at automation-2: 15 circuits/s =
  10 circuit and 15 cable assemblers (the classic 2:3), 48 + 72 stone furnaces.
  Hand-crafting is skipped, and so is mining unless `include_mined` is set.
- `output_from_inputs(s, supplies)`: from a **bill of inputs** to an output. Given
  what you can supply (for example a belt each of iron and copper ore), it returns
  the highest output rate and which input runs out first. Inputs you don't list are
  treated as unlimited and named in `unconstrained`.

## Export format (schema 1)

```jsonc
{
  "schema": 1, "top": "electronic-circuit", "use_research": true,
  "planet": "nauvis",         // whose resources count as mined
  "depth": 3,                 // deepest LLC
  "cycles": 0,                // loop-closing edges found
  "topo": ["electronic-circuit", "iron-plate", ...],   // parents before children
  "parts": [{
    "name": "copper-cable", "type": "item",            // or "fluid"
    "kind": "manufactured",   // manufactured | mined | raw | locked
    "llc": 1,
    "op": {                   // manufactured / mined only
      "recipe": "copper-cable",   // or "resource": "iron-ore" when mined
      "machine": "assembling-machine-2", "speed": 0.75, "productivity": 0,
      "cycle_time": 0.667, "output_per_cycle": 2, "rate_per_machine": 3,
      "byproducts": [{ "name": "...", "per_unit": 0.1 }]
    },
    "lock": { "reason": "recipe|machine|fluid-mining", "recipe": "...", "machine": "..." },
    "note": "raw (default)",  // why a part is raw, or "not on this planet (imported)"
    "children": [{ "child": "copper-plate", "qty_per": 0.5, "cycle": false }]
  }],
  "ratios":    { "demand": 1,  "requirements": {}, "machines": {}, "part_machines": {},
                 "raws": {}, "byproducts": {}, "locked": {}, "external": {}, "inputs": {} },
  "explosion": { "demand": 15, ... },                  // same shape, at the export rate
  "perfect_ratio": { "demand_num": 15, "demand_den": 1, "machines": {}, "machine_of": {} }
}
```

Notes for readers of the file:
- Factorio writes empty arrays as `{}`.
- Numbers are exact doubles.
- `qty_per` already includes productivity.

## Known limits (inputs for the flow engine)

- **One recipe per part.** Alternatives such as advanced oil processing vs. cracking
  aren't optimised; that's what a linear program over the same graph would add.
- **Loops are cut, not solved.** See `external`.
- **Planet resources, not surface conditions.** A part is only *mined* when its
  resource spawns on your current planet (read from the planet's map-gen settings;
  space platforms plan for Nauvis). Otherwise its recipe is used, so sulfuric acid is
  made in a chemical plant on Nauvis and pumped from geysers on Vulcanus. A resource
  from another planet is used only when nothing else makes the part, and it is noted
  as *imported*. Recipe and building surface conditions (e.g. crushers only work in
  space) aren't applied yet.
- **Python needs** `networkx` and `graphviz` (in `pyproject.toml`) plus the Graphviz `dot` binary
  (`brew install graphviz`) for the node view.
- **Normal quality** for machines in the chain. The hovered (root) machine uses its
  real speed.
