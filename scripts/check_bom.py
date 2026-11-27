#!/usr/bin/env python3
"""Cross-check BOM exports from the in-game mod against the Python model.

For every export it checks the structural invariants, then recomputes each number
the Lua side wrote (explosion at the export rate, ratios per 1/s, perfect ratio,
and the sample inputs->output result when present) with src/factorio_hud/bom.py
and compares. scripts/test_mod.sh runs it on the test mod's exports; it also
works on your own /fhud-bom exports:

    python3 scripts/check_bom.py                 # ~/Library/.../script-output/factorio-hud
    python3 scripts/check_bom.py DIR_OR_FILE ...
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from factorio_hud.bom import EXPORT_DIR, Explosion, ProductStructure, _as_dict, _as_list  # noqa: E402

# Factorio writes doubles exactly, so only summation order can differ (~1e-16).
REL_TOL = 1e-12


def close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=REL_TOL, abs_tol=1e-15)


def cmp_map(label: str, ours: dict, theirs, problems: list[str]) -> None:
    theirs = _as_dict(theirs)
    for k in sorted(set(ours) | set(theirs)):
        a, b = ours.get(k, 0.0), theirs.get(k, 0.0)
        if not close(a, b):
            problems.append(f"{label}[{k}]: python {a!r} != lua {b!r}")


def check_explosion(tag: str, x: Explosion, lua: dict, problems: list[str]) -> None:
    for field in ("requirements", "machines", "part_machines", "raws", "byproducts", "external", "inputs"):
        cmp_map(f"{tag}.{field}", getattr(x, field), lua.get(field), problems)
    lua_locked = _as_dict(lua.get("locked"))
    if set(x.locked) != set(lua_locked):
        problems.append(f"{tag}.locked: python {sorted(x.locked)} != lua {sorted(lua_locked)}")
    for name in set(x.locked) & set(lua_locked):
        a, b = x.locked[name], lua_locked[name]
        if not close(a["rate"], b["rate"]) or a.get("reason") != b.get("reason"):
            problems.append(f"{tag}.locked[{name}]: python {a} != lua {b}")


def check_file(path: Path) -> list[str]:
    problems: list[str] = []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    ps = ProductStructure.from_dict(data)
    problems += [f"structure: {p}" for p in ps.validate()]

    if "ratios" in data:
        check_explosion("ratios", ps.ratios(), data["ratios"], problems)
    if "explosion" in data:
        check_explosion("explosion", ps.explode(data["explosion"]["demand"]), data["explosion"], problems)

    ours, lua = ps.perfect_ratio(), data.get("perfect_ratio")
    if (ours is None) != (lua is None):
        problems.append(f"perfect_ratio: python {ours} != lua {lua}")
    elif ours is not None:
        if (ours.demand_num, ours.demand_den) != (int(lua["demand_num"]), int(lua["demand_den"])):
            problems.append(f"perfect_ratio demand: python {ours.demand_num}/{ours.demand_den} "
                            f"!= lua {lua['demand_num']}/{lua['demand_den']}")
        lua_m = {k: int(v) for k, v in _as_dict(lua.get("machines")).items()}
        if ours.machines != lua_m:
            problems.append(f"perfect_ratio machines: python {ours.machines} != lua {lua_m}")

    sample = data.get("sample_inputs")
    if sample:
        lim = ps.output_from_inputs(_as_dict(sample["supplies"]))
        res = sample["result"]
        if lim.rate is None or not close(lim.rate, res.get("rate", float("nan"))) or lim.bottleneck != res.get("bottleneck"):
            problems.append(f"output_from_inputs: python {lim.rate}/{lim.bottleneck} != lua {res.get('rate')}/{res.get('bottleneck')}")
        cmp_map("output_from_inputs.per_input", lim.per_input, res.get("per_input"), problems)
        if lim.unconstrained != sorted(_as_list(res.get("unconstrained"))):
            problems.append(f"output_from_inputs.unconstrained: python {lim.unconstrained} != lua {res.get('unconstrained')}")
    return problems


def main(argv: list[str]) -> int:
    targets = [Path(a) for a in argv] or [EXPORT_DIR]
    files: list[Path] = []
    for t in targets:
        files += sorted(t.glob("*.json")) if t.is_dir() else [t]
    if not files:
        print("check_bom: no BOM exports found in " + ", ".join(map(str, targets)))
        return 1
    failed = 0
    for f in files:
        try:
            problems = check_file(f)
        except Exception as e:  # malformed export, schema change, ...
            problems = [f"{type(e).__name__}: {e}"]
        if problems:
            failed += 1
            print(f"FAIL bom-check {f.name}")
            for p in problems[:10]:
                print(f"     {p}")
        else:
            print(f"PASS bom-check {f.name}")
    print(f"bom-check: {len(files) - failed}/{len(files)} exports match the Python model")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
