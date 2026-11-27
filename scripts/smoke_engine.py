#!/usr/bin/env python3
"""Spot-check the engine against known Factorio ratios."""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from factorio_hud.db import load_db
from factorio_hud.engine import Engine

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "recipes.json"


def print_tree(node, depth=0, db=None):
    pad = "  " * depth
    name = db.display_name(node.product) if db else node.product
    if node.kind == "craft":
        bp = ""
        if node.byproducts:
            bp = "  byproducts: " + ", ".join(f"{p}@{r:.2f}/s" for p, r in node.byproducts)
        print(f"{pad}- {name} @ {node.rate:.3f}/s  <-  "
              f"{node.recipe.name} in {node.machines_needed:.2f}x {node.machine.name}"
              f" ({node.crafts_per_sec_each:.3f} crafts/s each){bp}")
    elif node.kind == "mine":
        fl = ""
        if node.fluid_input:
            fl = f"  +fluid {node.fluid_input[0]}@{node.fluid_input[1]:.2f}/s"
        drillname = node.drill.name if node.drill else "?"
        print(f"{pad}- {name} @ {node.rate:.3f}/s  (mine) {node.drills_needed:.2f}x {drillname}{fl}")
    else:
        print(f"{pad}- {name} @ {node.rate:.3f}/s  (raw){' — ' + node.note if node.note else ''}")
    for c in node.children:
        print_tree(c, depth + 1, db)


def main():
    db = load_db(DB_PATH)
    engine = Engine(db)

    print("=== automation-science-pack @ 1/s ===")
    sol = engine.solve("automation-science-pack", 1.0)
    print_tree(sol.root, db=db)
    print()
    print("raw totals:", {k: round(v, 3) for k, v in sol.raw_totals.items()})
    print("machine totals:", {k: round(v, 3) for k, v in sol.machine_totals.items()})

    print("\n=== logistic-science-pack @ 1/s ===")
    sol = engine.solve("logistic-science-pack", 1.0)
    print_tree(sol.root, db=db)
    print()
    print("raw totals:", {k: round(v, 3) for k, v in sol.raw_totals.items()})
    print("machine totals:", {k: round(v, 3) for k, v in sol.machine_totals.items()})

    print("\n=== rocket-fuel @ 1/s ===")
    sol = engine.solve("rocket-fuel", 1.0)
    print_tree(sol.root, db=db)
    print()
    print("raw totals:", {k: round(v, 3) for k, v in sol.raw_totals.items()})
    print("byproducts:", {k: round(v, 3) for k, v in sol.byproduct_totals.items()})
    print("machine totals:", {k: round(v, 3) for k, v in sol.machine_totals.items()})

    print("\n=== holmium-plate @ 1/s (Fulgora) ===")
    sol = engine.solve("holmium-plate", 1.0)
    print_tree(sol.root, db=db)
    print()
    print("raw totals:", {k: round(v, 3) for k, v in sol.raw_totals.items()})
    print("machine totals:", {k: round(v, 3) for k, v in sol.machine_totals.items()})


if __name__ == "__main__":
    main()
