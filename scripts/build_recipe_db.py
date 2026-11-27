#!/usr/bin/env python3
"""
Dumps Factorio data via the game's --dump-data mode, then condenses it into a lean
JSON file at data/recipes.json containing just what the HUD calculator needs:
recipes, items, fluids, resources, crafting machines, drills, and a
product -> recipes index.

Runs the dump in an isolated write directory so it won't fight a running game.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FACTORIO_APP = Path("/Applications/factorio.app")
FACTORIO_BIN = FACTORIO_APP / "Contents" / "MacOS" / "factorio"

# Vanilla + Space Age bundled mods.
MOD_LIST = {
    "mods": [
        {"name": "base", "enabled": True},
        {"name": "quality", "enabled": True},
        {"name": "elevated-rails", "enabled": True},
        {"name": "space-age", "enabled": True},
    ]
}

# Entity types we care about for the calculator. Recycler is a 'furnace' prototype.
MACHINE_TYPES = ("assembling-machine", "furnace", "rocket-silo")
DRILL_TYPE = "mining-drill"

SKIP_RECIPE_CATEGORIES = {"parameters", "hand-crafting"}


def run_dump(tmp: Path) -> Path:
    write_dir = tmp / "write"
    mods_dir = write_dir / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    (mods_dir / "mod-list.json").write_text(json.dumps(MOD_LIST, indent=2))

    cfg = tmp / "config.ini"
    cfg.write_text(
        "[path]\n"
        "read-data=__PATH__system-read-data__\n"
        f"write-data={write_dir}\n"
        "[general]\nlocale=en\n"
    )

    print(f"[dump] invoking {FACTORIO_BIN} --dump-data (isolated write dir: {write_dir})")
    proc = subprocess.run(
        [
            str(FACTORIO_BIN),
            "-c", str(cfg),
            "--mod-directory", str(mods_dir),
            "--dump-data",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"factorio --dump-data failed with code {proc.returncode}")

    dump = write_dir / "script-output" / "data-raw-dump.json"
    if not dump.exists():
        raise SystemExit("dump-data succeeded but data-raw-dump.json is missing")
    return dump


def prettify(name: str) -> str:
    return " ".join(w.capitalize() for w in name.replace("_", "-").split("-"))


def normalize_amount(entry: dict) -> float:
    """Compute expected per-craft amount from a result entry, handling probability."""
    base = float(entry.get("amount", 0))
    if "amount_min" in entry and "amount_max" in entry:
        base = (float(entry["amount_min"]) + float(entry["amount_max"])) / 2.0
    prob = float(entry.get("probability", 1.0))
    base *= prob
    if "shared_probability" in entry:
        sp = entry["shared_probability"]
        try:
            width = float(sp["max"]) - float(sp["min"])
        except (KeyError, TypeError):
            width = 1.0
        base *= max(0.0, width)
    return base


def clean_recipe(recipe: dict) -> dict | None:
    if recipe.get("hidden") or recipe.get("parameter"):
        return None
    name = recipe["name"]
    categories = recipe.get("categories") or ["crafting"]
    if set(categories) <= SKIP_RECIPE_CATEGORIES:
        return None

    ingredients_raw = recipe.get("ingredients") or []
    results_raw = recipe.get("results") or []
    if isinstance(ingredients_raw, dict) and not ingredients_raw:
        ingredients_raw = []
    if isinstance(results_raw, dict) and not results_raw:
        results_raw = []
    if not ingredients_raw and not results_raw:
        return None

    ingredients = []
    for ing in ingredients_raw:
        ingredients.append({
            "name": ing["name"],
            "type": ing.get("type", "item"),
            "amount": float(ing.get("amount", 0)),
        })

    results = []
    for r in results_raw:
        results.append({
            "name": r["name"],
            "type": r.get("type", "item"),
            "amount": float(r.get("amount", 0)),
            "effective_amount": normalize_amount(r),
            "probability": float(r.get("probability", 1.0)),
            "ignored_by_productivity": float(r.get("ignored_by_productivity", 0)),
            "temperature": r.get("temperature"),
        })

    # Choose main product: explicit > first with max effective amount > first result.
    main = recipe.get("main_product")
    if not main and results:
        main = max(results, key=lambda r: r["effective_amount"])["name"]

    return {
        "name": name,
        "time": float(recipe.get("energy_required", 0.5)),
        "categories": list(categories),
        "ingredients": ingredients,
        "results": results,
        "main_product": main,
        "allow_productivity": bool(recipe.get("allow_productivity", False)),
        "surface_conditions": recipe.get("surface_conditions") or [],
        "enabled_by_default": bool(recipe.get("enabled", True)),
    }


def clean_machine(obj: dict, is_drill: bool = False) -> dict:
    if is_drill:
        return {
            "name": obj["name"],
            "kind": "drill",
            "speed": float(obj.get("mining_speed", 1.0)),
            "categories": list(obj.get("resource_categories", [])),
            "module_slots": int(obj.get("module_slots") or 0),
            "energy_usage": obj.get("energy_usage") or obj.get("burner", {}).get(
                "fuel_inventory_size", ""
            ),
        }
    return {
        "name": obj["name"],
        "kind": obj["type"],
        "speed": float(obj.get("crafting_speed", 1.0)),
        "categories": list(obj.get("crafting_categories", [])),
        "module_slots": int(obj.get("module_slots") or 0),
        "energy_usage": obj.get("energy_usage", ""),
        "ingredient_count": obj.get("ingredient_count") or 255,
    }


def clean_resource(obj: dict) -> dict:
    minable = obj.get("minable") or {}
    results = minable.get("results")
    if not results and "result" in minable:
        results = [{"type": "item", "name": minable["result"], "amount": minable.get("count", 1)}]
    results = results or []
    return {
        "name": obj["name"],
        "mining_time": float(minable.get("mining_time", 1.0)),
        "results": [
            {"name": r["name"], "type": r.get("type", "item"),
             "amount": float(r.get("amount", r.get("count", 1)))}
            for r in results
        ],
        "category": obj.get("category") or "basic-solid",
        "required_fluid": minable.get("required_fluid"),
        "fluid_amount": float(minable.get("fluid_amount", 0)),
    }


def clean_item(obj: dict) -> dict:
    return {
        "name": obj["name"],
        "display": prettify(obj["name"]),
        "subgroup": obj.get("subgroup", ""),
        "stack_size": obj.get("stack_size", 1),
    }


def clean_fluid(obj: dict) -> dict:
    return {
        "name": obj["name"],
        "display": prettify(obj["name"]),
        "default_temperature": obj.get("default_temperature"),
        "max_temperature": obj.get("max_temperature"),
    }


def build(dump_path: Path, out_path: Path) -> None:
    print(f"[build] loading {dump_path} ({dump_path.stat().st_size / 1e6:.1f} MB)")
    data = json.loads(dump_path.read_text())

    recipes = {}
    for name, obj in data.get("recipe", {}).items():
        cleaned = clean_recipe(obj)
        if cleaned:
            recipes[name] = cleaned

    machines = {}
    for mtype in MACHINE_TYPES:
        for name, obj in data.get(mtype, {}).items():
            machines[name] = clean_machine(obj)

    drills = {
        name: clean_machine(obj, is_drill=True)
        for name, obj in data.get(DRILL_TYPE, {}).items()
    }

    items = {
        name: clean_item(obj)
        for name, obj in data.get("item", {}).items()
        if not obj.get("hidden")
    }
    # Items can live in many prototype types (tool, ammo, module, capsule, armor, …).
    for type_key, container in data.items():
        if type_key == "item":
            continue
        if not isinstance(container, dict):
            continue
        for name, obj in container.items():
            if not isinstance(obj, dict):
                continue
            if obj.get("type") in ("item", "tool", "ammo", "module", "capsule", "armor",
                                   "gun", "repair-tool", "spidertron-remote", "rail-planner",
                                   "selection-tool", "blueprint", "blueprint-book",
                                   "deconstruction-item", "upgrade-item", "copy-paste-tool",
                                   "space-platform-starter-pack"):
                if obj.get("hidden"):
                    continue
                if name not in items:
                    items[name] = clean_item(obj)

    fluids = {
        name: clean_fluid(obj)
        for name, obj in data.get("fluid", {}).items()
        if not obj.get("hidden")
    }

    resources = {name: clean_resource(obj) for name, obj in data.get("resource", {}).items()}

    # Index: product-name -> list of recipe names that produce it.
    product_to_recipes: dict[str, list[str]] = {}
    for rname, r in recipes.items():
        for res in r["results"]:
            if res["effective_amount"] > 0:
                product_to_recipes.setdefault(res["name"], []).append(rname)

    def _sort_key(prod: str, rname: str) -> tuple:
        r = recipes[rname]
        cats = set(r["categories"])
        is_barrel = (rname.startswith("empty-") or rname.startswith("fill-")) and rname.endswith("-barrel")
        is_recycling = "recycling" in cats
        is_self_loop = any(ing["name"] == prod for ing in r["ingredients"])
        name_matches = (rname == prod)
        main_matches = (r.get("main_product") == prod)
        return (
            0 if name_matches else 1,          # exact name match wins
            0 if not is_barrel else 1,          # barrels last
            0 if not is_recycling else 1,       # recycling last
            0 if not is_self_loop else 1,       # non-self-loop first
            0 if main_matches else 1,           # main_product match preferred
            len(r["ingredients"]),              # fewer ingredients first
            len(rname),
            rname,
        )

    for prod, rs in product_to_recipes.items():
        rs.sort(key=lambda n, p=prod: _sort_key(p, n))

    # Also index: category -> list of machines that craft it.
    category_to_machines: dict[str, list[str]] = {}
    for mname, m in machines.items():
        for c in m["categories"]:
            category_to_machines.setdefault(c, []).append(mname)
    for c, ms in category_to_machines.items():
        ms.sort(key=lambda n: -machines[n]["speed"])

    # Index: resource-category -> list of drills.
    category_to_drills: dict[str, list[str]] = {}
    for dname, d in drills.items():
        for c in d["categories"]:
            category_to_drills.setdefault(c, []).append(dname)
    for c, ds in category_to_drills.items():
        ds.sort(key=lambda n: -drills[n]["speed"])

    out = {
        "version": data.get("map-gen-presets", {}).get("default", {}).get("factorio-version", "unknown"),
        "recipes": recipes,
        "machines": machines,
        "drills": drills,
        "items": items,
        "fluids": fluids,
        "resources": resources,
        "recipe_categories": sorted(data.get("recipe-category", {}).keys()),
        "resource_categories": sorted(data.get("resource-category", {}).keys()),
        "product_to_recipes": product_to_recipes,
        "category_to_machines": category_to_machines,
        "category_to_drills": category_to_drills,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False))
    pretty_path = out_path.with_suffix(".pretty.json")
    pretty_path.write_text(json.dumps(out, indent=2, ensure_ascii=False))

    print(f"[build] wrote {out_path} ({out_path.stat().st_size / 1024:.0f} KB)")
    print(f"[build]   {len(recipes)} recipes, {len(items)} items, "
          f"{len(fluids)} fluids, {len(resources)} resources, "
          f"{len(machines)} machines, {len(drills)} drills")


def main() -> int:
    if not FACTORIO_BIN.exists():
        sys.stderr.write(f"Factorio binary not found at {FACTORIO_BIN}\n")
        return 1

    with tempfile.TemporaryDirectory(prefix="factorio-dump-") as td:
        dump = run_dump(Path(td))
        build(dump, REPO_ROOT / "data" / "recipes.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
