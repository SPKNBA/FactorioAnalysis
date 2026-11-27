"""Production-chain calculator.

Given a target product + rate, computes:
  * the production tree (what recipe at each node, how many machines, ingredient rates),
  * aggregated raw-material inputs,
  * aggregated byproducts (surpluses).

User overrides supported per invocation:
  * recipe_for[product] -> recipe name (pick an alternate recipe)
  * machine_for[category] -> machine name (pick a machine tier per category)
  * raw_overrides: set of product names to treat as raw (don't recurse)
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable

from .db import DB, Machine, Recipe, Resource, Result


# Things with no recipe AND no mine-able resource: genuinely raw inputs.
DEFAULT_RAW: frozenset[str] = frozenset({
    "water",       # offshore pump, effectively infinite
    "steam",       # comes from boilers/heat exchangers; no recipe
    "wood",        # trees; no production recipe
})


@dataclass
class Node:
    product: str
    rate: float                        # items/sec of `product` requested at this node
    kind: str                          # "craft" | "mine" | "raw"
    recipe: Recipe | None = None
    machine: Machine | None = None
    machines_needed: float = 0.0
    crafts_per_sec_each: float = 0.0
    # For mining:
    drill: Machine | None = None
    drills_needed: float = 0.0
    fluid_input: tuple[str, float] | None = None   # (fluid_name, fluid_rate)
    # Children (ingredients) and byproducts for craft nodes:
    children: list["Node"] = field(default_factory=list)
    byproducts: list[tuple[str, float]] = field(default_factory=list)
    # Loop guard annotation
    note: str = ""


@dataclass
class Solution:
    root: Node
    raw_totals: dict[str, float]         # items/sec of each raw input
    byproduct_totals: dict[str, float]   # items/sec surplus by product
    machine_totals: dict[str, float]     # machine name -> count


class Engine:
    def __init__(self, db: DB):
        self.db = db

    def solve(
        self,
        product: str,
        rate: float,
        *,
        recipe_for: dict[str, str] | None = None,
        machine_for_category: dict[str, str] | None = None,
        machine_for_recipe: dict[str, str] | None = None,
        drill_for_category: dict[str, str] | None = None,
        raw_overrides: Iterable[str] = (),
        productivity_for_recipe: dict[str, float] | None = None,
        machine_speed_for_recipe: dict[str, float] | None = None,
    ) -> Solution:
        recipe_for = recipe_for or {}
        machine_for_category = machine_for_category or {}
        machine_for_recipe = machine_for_recipe or {}
        drill_for_category = drill_for_category or {}
        productivity_for_recipe = productivity_for_recipe or {}
        machine_speed_for_recipe = machine_speed_for_recipe or {}
        raw_set = set(DEFAULT_RAW) | set(raw_overrides)

        raw_totals: dict[str, float] = defaultdict(float)
        byproduct_totals: dict[str, float] = defaultdict(float)
        machine_totals: dict[str, float] = defaultdict(float)

        root = self._build(
            product=product,
            rate=rate,
            path=(),
            recipe_for=recipe_for,
            machine_for_category=machine_for_category,
            machine_for_recipe=machine_for_recipe,
            drill_for_category=drill_for_category,
            productivity_for_recipe=productivity_for_recipe,
            machine_speed_for_recipe=machine_speed_for_recipe,
            raw_set=raw_set,
            raw_totals=raw_totals,
            byproduct_totals=byproduct_totals,
            machine_totals=machine_totals,
        )
        return Solution(
            root=root,
            raw_totals=dict(raw_totals),
            byproduct_totals=dict(byproduct_totals),
            machine_totals=dict(machine_totals),
        )

    def _build(
        self, *, product: str, rate: float, path: tuple[str, ...],
        recipe_for: dict[str, str],
        machine_for_category: dict[str, str],
        machine_for_recipe: dict[str, str],
        drill_for_category: dict[str, str],
        productivity_for_recipe: dict[str, float],
        machine_speed_for_recipe: dict[str, float],
        raw_set: set[str],
        raw_totals: dict[str, float],
        byproduct_totals: dict[str, float],
        machine_totals: dict[str, float],
    ) -> Node:
        if rate <= 0:
            return Node(product=product, rate=0.0, kind="raw", note="zero demand")

        # Explicit raw override
        if product in raw_set:
            raw_totals[product] += rate
            return Node(product=product, rate=rate, kind="raw", note="raw (default)")

        # Pick recipe. Priority:
        #   1. Explicit user override via recipe_for[product] (special value "__mine__"
        #      forces mining if the product has a resource).
        #   2. If product is a mineable resource (iron-ore, coal, stone, …), MINE it —
        #      a user asking for ore generally wants drills, not asteroid crushing.
        #   3. Otherwise, the auto-selected default recipe.
        chosen_recipe_name = recipe_for.get(product)
        resource = self.db.resource_for(product)
        recipe: Recipe | None = None

        if chosen_recipe_name == "__mine__" and resource is not None:
            return self._mine_node(
                product=product, rate=rate, resource=resource,
                drill_for_category=drill_for_category,
                machine_totals=machine_totals,
                raw_totals=raw_totals,
            )

        if chosen_recipe_name and chosen_recipe_name != "__mine__":
            recipe = self.db.recipes.get(chosen_recipe_name)
        elif resource is not None:
            return self._mine_node(
                product=product, rate=rate, resource=resource,
                drill_for_category=drill_for_category,
                machine_totals=machine_totals,
                raw_totals=raw_totals,
            )
        else:
            recipe = self.db.default_recipe_for(product)

        if recipe is None:
            raw_totals[product] += rate
            return Node(product=product, rate=rate, kind="raw", note="no recipe found")

        # Loop guard: if this product already appears in our ancestry chain, stop here.
        if product in path:
            raw_totals[product] += rate
            return Node(
                product=product, rate=rate, kind="raw",
                recipe=recipe, note="loop broken (circular recipe)",
            )

        out = recipe.output_of(product)
        if out is None or out.effective_amount <= 0:
            raw_totals[product] += rate
            return Node(product=product, rate=rate, kind="raw",
                        note=f"recipe {recipe.name} does not produce {product}")

        # Pick machine. Priority:
        #   1. Explicit recipe-level override.
        #   2. Fastest "preferred" machine across all of recipe.categories, where the
        #      preferred machine for a category is user's choice if provided, else the
        #      fastest machine with that category. This lets a user set
        #      "crafting-with-fluid -> AM3" without accidentally overriding a dedicated
        #      specialty machine like Biochamber when the recipe also lists 'organic'.
        machine = None
        if recipe.name in machine_for_recipe:
            machine = self.db.machines.get(machine_for_recipe[recipe.name])
        if machine is None:
            candidates: list[Machine] = []
            for cat in recipe.categories:
                mname = machine_for_category.get(cat)
                if mname and mname in self.db.machines:
                    m = self.db.machines[mname]
                    if cat in m.categories:
                        candidates.append(m)
                        continue
                for cand in self.db.category_to_machines.get(cat, []):
                    if cand in self.db.machines:
                        candidates.append(self.db.machines[cand])
                        break
            if candidates:
                machine = max(candidates, key=lambda m: m.speed)
        if machine is None:
            # No machine available: can't craft; treat as raw.
            raw_totals[product] += rate
            return Node(product=product, rate=rate, kind="raw",
                        note=f"no machine for categories {recipe.categories}")

        # Per-recipe productivity + speed overrides (only applied where set; downstream
        # nodes use the machine's base speed unless they too have overrides).
        prod_bonus = productivity_for_recipe.get(recipe.name, 0.0)
        machine_speed = machine_speed_for_recipe.get(recipe.name, machine.speed)
        if recipe.allow_productivity is False:
            prod_bonus = 0.0

        def _with_prod(r: Result) -> float:
            """Expected output per craft after productivity bonus."""
            base = r.effective_amount
            ignored = r.ignored_by_productivity
            boosted = max(0.0, base - ignored)
            return boosted * (1 + prod_bonus) + ignored

        output_per_craft = _with_prod(out)
        crafts_per_sec = machine_speed / recipe.time        # one machine's throughput
        output_rate_per_machine = output_per_craft * crafts_per_sec
        machines_needed = rate / output_rate_per_machine if output_rate_per_machine > 0 else 0.0

        machine_totals[machine.name] += machines_needed

        node = Node(
            product=product, rate=rate, kind="craft",
            recipe=recipe, machine=machine,
            machines_needed=machines_needed,
            crafts_per_sec_each=crafts_per_sec,
        )

        # Actual crafts/sec needed overall (not per machine).
        crafts_per_sec_total = rate / output_per_craft if output_per_craft > 0 else 0.0

        # Byproducts accounting (also benefit from productivity, minus their ignored slice).
        for bp in recipe.byproducts(product):
            bp_out = _with_prod(bp)
            if bp_out <= 0:
                continue
            bp_rate = bp_out * crafts_per_sec_total
            node.byproducts.append((bp.name, bp_rate))
            byproduct_totals[bp.name] += bp_rate

        # Ingredients are NOT boosted by productivity.
        for ing in recipe.ingredients:
            ing_rate = ing.amount * crafts_per_sec_total
            child = self._build(
                product=ing.name, rate=ing_rate,
                path=path + (product,),
                recipe_for=recipe_for,
                machine_for_category=machine_for_category,
                machine_for_recipe=machine_for_recipe,
                drill_for_category=drill_for_category,
                productivity_for_recipe=productivity_for_recipe,
                machine_speed_for_recipe=machine_speed_for_recipe,
                raw_set=raw_set,
                raw_totals=raw_totals,
                byproduct_totals=byproduct_totals,
                machine_totals=machine_totals,
            )
            node.children.append(child)

        return node

    def _mine_node(
        self, *, product: str, rate: float, resource: Resource,
        drill_for_category: dict[str, str],
        machine_totals: dict[str, float],
        raw_totals: dict[str, float],
    ) -> Node:
        raw_totals[product] += rate

        # Find how many `product` come per mining action.
        amount_per_action = next(
            (r.amount for r in resource.results if r.name == product), 1.0,
        )
        if amount_per_action <= 0:
            amount_per_action = 1.0

        # Drill pick.
        drill_name = drill_for_category.get(resource.category)
        drill = self.db.drills.get(drill_name) if drill_name else None
        if drill is None:
            drill = self.db.default_drill_for(resource)

        drills_needed = 0.0
        fluid_input: tuple[str, float] | None = None
        if drill is not None:
            # items/sec per drill = speed * amount / mining_time
            per_drill = drill.speed * amount_per_action / resource.mining_time
            if per_drill > 0:
                drills_needed = rate / per_drill
            machine_totals[drill.name] += drills_needed

            if resource.required_fluid and resource.fluid_amount > 0:
                # Fluid is consumed per mining action.
                fluid_rate = (resource.fluid_amount / amount_per_action) * rate
                fluid_input = (resource.required_fluid, fluid_rate)

        return Node(
            product=product, rate=rate, kind="mine",
            drill=drill, drills_needed=drills_needed,
            fluid_input=fluid_input,
            note=f"resource {resource.name}",
        )
