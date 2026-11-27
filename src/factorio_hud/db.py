"""Loads data/recipes.json into typed objects."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Iterable


@dataclass(frozen=True)
class Ingredient:
    name: str
    type: str
    amount: float


@dataclass(frozen=True)
class Result:
    name: str
    type: str
    amount: float
    effective_amount: float
    probability: float
    ignored_by_productivity: float
    temperature: float | None


@dataclass(frozen=True)
class Recipe:
    name: str
    time: float
    categories: tuple[str, ...]
    ingredients: tuple[Ingredient, ...]
    results: tuple[Result, ...]
    main_product: str | None
    allow_productivity: bool
    surface_conditions: tuple
    enabled_by_default: bool

    def output_of(self, product: str) -> Result | None:
        for r in self.results:
            if r.name == product:
                return r
        return None

    def byproducts(self, main: str) -> Iterable[Result]:
        return (r for r in self.results if r.name != main)


@dataclass(frozen=True)
class Machine:
    name: str
    kind: str
    speed: float
    categories: tuple[str, ...]
    module_slots: int
    energy_usage: str

    @property
    def is_drill(self) -> bool:
        return self.kind == "drill"


@dataclass(frozen=True)
class Resource:
    name: str
    mining_time: float
    results: tuple[Result, ...]
    category: str
    required_fluid: str | None
    fluid_amount: float


@dataclass(frozen=True)
class Item:
    name: str
    display: str
    subgroup: str
    stack_size: int


@dataclass(frozen=True)
class Fluid:
    name: str
    display: str
    default_temperature: float | None
    max_temperature: float | None


@dataclass
class DB:
    recipes: dict[str, Recipe]
    machines: dict[str, Machine]
    drills: dict[str, Machine]
    items: dict[str, Item]
    fluids: dict[str, Fluid]
    resources: dict[str, Resource]
    product_to_recipes: dict[str, list[str]]
    category_to_machines: dict[str, list[str]]
    category_to_drills: dict[str, list[str]]
    recipe_categories: list[str]

    def display_name(self, name: str) -> str:
        if name in self.items:
            return self.items[name].display
        if name in self.fluids:
            return self.fluids[name].display
        return name.replace("-", " ").title()

    def resource_for(self, product: str) -> Resource | None:
        for r in self.resources.values():
            if any(res.name == product for res in r.results):
                return r
        return None

    DEFAULT_RECIPE_OVERRIDES: ClassVar[dict[str, str]] = {
        "heavy-oil": "advanced-oil-processing",
        "light-oil": "advanced-oil-processing",
        "petroleum-gas": "basic-oil-processing",
        "solid-fuel": "solid-fuel-from-light-oil",
        "uranium-238": "uranium-processing",
        "uranium-235": "uranium-processing",
    }

    def default_recipe_for(self, product: str) -> Recipe | None:
        override = self.DEFAULT_RECIPE_OVERRIDES.get(product)
        if override and override in self.recipes:
            return self.recipes[override]
        for n in self.product_to_recipes.get(product) or []:
            if n in self.recipes:
                return self.recipes[n]
        return None

    def default_machine_for(self, recipe: Recipe) -> Machine | None:
        # Fastest machine whose category intersects the recipe's categories.
        best: Machine | None = None
        for cat in recipe.categories:
            for mname in self.category_to_machines.get(cat, []):
                m = self.machines.get(mname)
                if not m:
                    continue
                if best is None or m.speed > best.speed:
                    best = m
        return best

    def default_drill_for(self, resource: Resource) -> Machine | None:
        best: Machine | None = None
        for mname in self.category_to_drills.get(resource.category, []):
            m = self.drills.get(mname)
            if not m:
                continue
            if best is None or m.speed > best.speed:
                best = m
        return best


def _recipe_from_dict(d: dict) -> Recipe:
    return Recipe(
        name=d["name"],
        time=d["time"],
        categories=tuple(d["categories"]),
        ingredients=tuple(Ingredient(**i) for i in d["ingredients"]),
        results=tuple(Result(**r) for r in d["results"]),
        main_product=d.get("main_product"),
        allow_productivity=d["allow_productivity"],
        surface_conditions=tuple(),
        enabled_by_default=d["enabled_by_default"],
    )


def _machine_from_dict(d: dict) -> Machine:
    return Machine(
        name=d["name"],
        kind=d["kind"],
        speed=d["speed"],
        categories=tuple(d["categories"]),
        module_slots=d.get("module_slots", 0),
        energy_usage=d.get("energy_usage", ""),
    )


def _resource_from_dict(d: dict) -> Resource:
    return Resource(
        name=d["name"],
        mining_time=d["mining_time"],
        results=tuple(
            Result(
                name=r["name"], type=r["type"], amount=r["amount"],
                effective_amount=r["amount"], probability=1.0,
                ignored_by_productivity=0.0, temperature=None,
            ) for r in d["results"]
        ),
        category=d["category"],
        required_fluid=d.get("required_fluid"),
        fluid_amount=d.get("fluid_amount", 0.0),
    )


def load_db(path: Path | str) -> DB:
    raw = json.loads(Path(path).read_text())
    return DB(
        recipes={k: _recipe_from_dict(v) for k, v in raw["recipes"].items()},
        machines={k: _machine_from_dict(v) for k, v in raw["machines"].items()},
        drills={k: _machine_from_dict(v) for k, v in raw["drills"].items()},
        items={k: Item(**v) for k, v in raw["items"].items()},
        fluids={k: Fluid(**v) for k, v in raw["fluids"].items()},
        resources={k: _resource_from_dict(v) for k, v in raw["resources"].items()},
        product_to_recipes=raw["product_to_recipes"],
        category_to_machines=raw["category_to_machines"],
        category_to_drills=raw["category_to_drills"],
        recipe_categories=raw["recipe_categories"],
    )
