#!/usr/bin/env python3
"""Game-free checks of the Python product-structure model (src/factorio_hud/bom.py).

Uses small hand-built structures in the exported JSON shape (schema 1) to pin down
the edge cases a flow engine relies on: shared parts (diamonds), low-level codes,
loops, pegging, the indented view, perfect ratios, inputs -> output, validation
and Factorio's JSON quirks. Run: python3 scripts/smoke_bom.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from factorio_hud.bom import ProductStructure, to_fraction  # noqa: E402
from factorio_hud import flowgraph  # noqa: E402

failures = 0


def check(cond: bool, label: str, detail: object = "") -> None:
    global failures
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else f"  -- {detail}"))
    if not cond:
        failures += 1


def op(machine: str, rate_per_machine: float, recipe: str = "r", byproducts=()):
    return {"recipe": recipe, "machine": machine, "speed": 1, "productivity": 0, "cycle_time": 1,
            "output_per_cycle": 1, "rate_per_machine": rate_per_machine,
            "byproducts": [{"name": n, "per_unit": u} for n, u in byproducts] or {}}


def part(name: str, kind: str, llc: int, children=(), **kw):
    d = {"name": name, "type": "item", "kind": kind, "llc": llc,
         "children": [{"child": c, "qty_per": q, "cycle": cyc} for c, q, cyc in children] or {}}
    d.update(kw)
    return d


def structure(top: str, parts: list[dict], topo: list[str], cycles: int = 0) -> ProductStructure:
    return ProductStructure.from_dict({"schema": 1, "top": top, "use_research": False, "depth": 0,
                                       "cycles": cycles, "topo": topo, "parts": parts})


# ── diamond: T -> A (x2), T -> B (x1); A -> D (x3), B -> D (x4); D -> E (x0.5) ──
diamond = structure("T", [
    part("T", "manufactured", 0, [("A", 2, False), ("B", 1, False)], op=op("asm", 1.0, byproducts=[("slag", 0.25)])),
    part("A", "manufactured", 1, [("D", 3, False)], op=op("asm", 2.0)),
    part("B", "manufactured", 1, [("D", 4, False)], op=op("asm", 4.0)),
    part("D", "manufactured", 2, [("E", 0.5, False)], op=op("furnace", 5.0)),
    part("E", "mined", 3, op={**op("drill", 0.5), "recipe": None, "resource": "E"}),
], ["T", "A", "B", "D", "E"])

check(diamond.validate() == [], "diamond structure is valid", diamond.validate())
x = diamond.explode(2)
check(math.isclose(x.requirements["D"], 2 * (2 * 3 + 1 * 4)), "shared part D sums both parents: 2/s x (2x3 + 1x4) = 20", x.requirements)
check(math.isclose(x.requirements["E"], 10) and math.isclose(x.raws["E"], 10), "mined E = 10/s and is a raw input", x.raws)
check(math.isclose(x.machines["asm"], 2 / 1 + 4 / 2 + 2 / 4) and math.isclose(x.machines["drill"], 20),
      "machines aggregate by machine name", x.machines)
check(math.isclose(x.byproducts["slag"], 0.5), "byproduct 0.25 per T -> 0.5/s", x.byproducts)
check({e.parent for e in diamond.where_used("D")} == {"A", "B"}, "where-used(D) = A, B")
check(sorted(diamond.pegging("E")) == [["T", "A", "D", "E"], ["T", "B", "D", "E"]], "pegging(E) finds both paths", diamond.pegging("E"))
rows = diamond.indented()
check([r.name for r in rows] == ["T", "A", "D", "E", "B", "D"], "indented BOM order", [r.name for r in rows])
check(rows[-1].repeat and rows[-1].shared and not rows[2].repeat, "second D is 'see above', first is expanded")
check(math.isclose(rows[3].ext_qty, 2 * 3 * 0.5), "ext_qty multiplies down the path (T->A->D->E = 3)", rows[3])

# ── perfect ratio + inputs -> output ──
ec = structure("ec", [
    part("ec", "manufactured", 0, [("plate", 1, False), ("cable", 3, False)], op=op("am2", 1.5)),
    part("cable", "manufactured", 1, [("copper", 0.5, False)], op=op("am2", 3.0)),
    part("plate", "raw", 1),
    part("copper", "raw", 2),
], ["ec", "plate", "cable", "copper"])
pr = ec.perfect_ratio()
check(pr is not None and pr.demand == 3 and pr.machines == {"ec": 2, "cable": 3}, "perfect ratio: 3/s = 2 circuit : 3 cable", pr)
lim = ec.output_from_inputs({"plate": 15, "copper": 15})
check(math.isclose(lim.rate, 10) and lim.bottleneck == "copper" and lim.unconstrained == [], "15 plate + 15 copper -> 10/s, copper limits", lim)
lim = ec.output_from_inputs({"plate": 4})
check(math.isclose(lim.rate, 4) and lim.unconstrained == ["copper"], "unlisted inputs are reported as unconstrained", lim)
check(ec.output_from_inputs({"nothing": 1}).rate is None, "no matching inputs -> no limit")

# ── loop: T -> X, X -> T (closing edge flagged) ──
loop = structure("T", [
    part("T", "manufactured", 0, [("X", 1, False)], op=op("c", 1.0)),
    part("X", "manufactured", 1, [("T", 0.5, True), ("ore", 2, False)], op=op("c", 1.0)),
    part("ore", "raw", 2),
], ["T", "X", "ore"], cycles=1)
lx = loop.explode(1)
check(loop.validate() == [], "loop structure is valid (closing edge excluded from DAG checks)", loop.validate())
check(math.isclose(lx.external["T"], 0.5) and math.isclose(lx.raws["T"], 0.5), "loop demand becomes external supply", lx.external)
check(loop.where_used("T") == [], "the closing edge is not a where-used parent")
check([r.cycle for r in loop.indented()] == [False, False, True, False], "indented view marks the loop row", loop.indented())

# ── validation catches broken structures ──
bad = structure("T", [
    part("T", "manufactured", 0, [("A", 1, False)], op=op("c", 1.0)),
    part("A", "manufactured", 0, [("Z", -1, False)], op=op("c", 1.0)),
], ["A", "T"])
problems = " | ".join(bad.validate())
check("llc does not increase" in problems and "unknown child" in problems and "topological order" in problems,
      "validate() reports llc, unknown child and topo-order problems", problems)

# ── fractions + JSON quirks ──
check(to_fraction(math.pi, 1000) == (355, 113), "to_fraction(pi) = 355/113")
check(to_fraction(1 / 7) == (1, 7) and to_fraction(0.1) == (1, 10) and to_fraction(3.2) == (16, 5), "to_fraction exact rationals")
check(to_fraction(math.sqrt(2), 10) is None, "irrational with a small denominator bound -> None")
try:
    ProductStructure.from_dict({"schema": 99, "top": "x", "parts": [], "topo": []})
    check(False, "unknown schema rejected")
except ValueError:
    check(True, "unknown schema rejected")
check(diamond.parts["E"].children == [] and diamond.parts["D"].op.byproducts == (),
      "empty Lua arrays exported as {} load as empty lists")

# ── expanded locked parts (shown with what they'll take once researched) ──
xl = structure("T", [
    part("T", "locked", 0, [("A", 2, False)], op=op("asm", 1.0), lock={"reason": "recipe", "recipe": "t"}),
    part("A", "manufactured", 1, [("ore", 1, False)], op=op("furnace", 2.0)),
    part("ore", "raw", 2),
], ["T", "A", "ore"])
xx = xl.explode(1)
check(xl.validate() == [], "a locked part with a routing may have children", xl.validate())
check("T" in xx.locked and "T" not in xx.inputs and math.isclose(xx.inputs["ore"], 2) and math.isclose(xx.machines["asm"], 1),
      "expanded locked part: listed as locked, demand flows to its children, its machines count", (xx.inputs, xx.machines))
dead = structure("T", [part("T", "locked", 0, lock={"reason": "recipe"})], ["T"])
check(dead.explode(1).inputs == {"T": 1}, "a dead-end locked part is still a bill-of-inputs line")

# ── networkx: the structure is a real graph ──
import networkx as nx  # noqa: E402
check(isinstance(diamond.graph, nx.DiGraph) and nx.is_directed_acyclic_graph(diamond.dag), "structure is a networkx DiGraph; BOM view is a DAG")
check(diamond.low_level_codes() == {"T": 0, "A": 1, "B": 1, "D": 2, "E": 3}, "LLC = topological generations (longest path from top)", diamond.low_level_codes())
check(diamond.used_in("E") == {"T", "A", "B", "D"} and diamond.components_of("A") == {"D", "E"}, "multi-level implosion / explosion via ancestors / descendants")
check(loop.loops() == [["T", "X"]] or loop.loops() == [["X", "T"]], "loops() finds the T <-> X cycle (simple_cycles)", loop.loops())
check(not nx.is_directed_acyclic_graph(loop.graph) and nx.is_directed_acyclic_graph(loop.dag), "full graph has the loop; the BOM view drops the closing edge")
fg = diamond.flow_graph(2)
check(fg.has_edge("D", "A") and math.isclose(fg["D"]["A"]["flow"], 12) and math.isclose(fg["D"]["B"]["flow"], 8)
      and math.isclose(fg.nodes["D"]["rate"], 20), "flow graph: D->A 12/s + D->B 8/s = D 20/s", dict(fg["D"]))
check(all(math.isclose(sum(d["flow"] for _, _, d in fg.in_edges(n, data=True)), fg.nodes[n]["rate"] * diamond.parts[n].children[0].qty_per)
          for n in ("A", "B", "D")), "flow conservation: inflow to each step = its rate x qty_per")

# ── node view (Graphviz dot) ──
svg = flowgraph.render_svg(diamond, 2)
check(svg.startswith("<svg") and svg.count('class="node') == 5 and svg.count('class="edge') == 5,
      "Graphviz SVG: 5 nodes, 5 flow arrows for the diamond", (svg.count('class="node'), svg.count('class="edge')))
pos = flowgraph.layout_positions(diamond, 2)
check(pos["E"][0] < pos["D"][0] < pos["A"][0] < pos["T"][0], "dot layout runs left to right: source E ... top T", pos)
check('class="edge loop"' in flowgraph.render_svg(loop, 1), "loop edges are drawn dashed")
page = flowgraph.render_html(ec, 15)
check(page.startswith("<!doctype html>") and "color-scheme: dark" in page and "--primary:#5e6ad2" in page
      and "15.0/s" in page and "<svg" in page and 'class="layer-glow" filter="url(#blur)"' in page
      and page.count('class="glow"') == page.count('<g class="edge'),
      "HTML page is self-contained, uses the DESIGN.md tokens, and every wire has a glow")

print("ALL BOM SMOKE CHECKS PASSED" if failures == 0 else f"{failures} FAILURES")
sys.exit(1 if failures else 0)
