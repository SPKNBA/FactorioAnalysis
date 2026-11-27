"""Product structure: a multi-level bill of materials (BOM) — Python side.

The in-game mod builds the structure (scripts/bom.lua; it has the live research,
prototypes and the machine you're hovering) and exports it with

    /fhud-bom <item-or-fluid> [rate per second]

to ``script-output/factorio-hud/bom-<item>.json`` (schema 1). This module loads
that export and implements the same operations, plus offline-only analysis, as
the foundation for a future flow engine:

    ps = ProductStructure.load("electronic-circuit")   # name or path
    ps.explode(15)                     # requirements for 15/s of the top item
    ps.ratios()                        # the same per 1/s
    ps.where_used("iron-plate")        # single-level implosion (parents)
    ps.pegging("iron-ore")             # every path from the top down to a part
    ps.indented()                      # indented BOM rows
    ps.perfect_ratio()                 # smallest all-whole-machines build
    ps.output_from_inputs({"iron-ore": 15, "copper-ore": 15})
    ps.validate()                      # structural invariants
    ps.graph / ps.dag                  # networkx DiGraph (all edges) / loop-free view
    ps.flow_graph(15)                  # material flow child -> parent with rates (flow-engine input)
    ps.loops()                         # every recipe loop (networkx.simple_cycles)

Graph algorithms come from networkx: processing order (topological sort), low-level
codes (topological generations == longest path from the top), where-used
(predecessors), pegging (all simple paths), loops (simple cycles) and the DAG checks.

Model (standard MRP terms):
    part       one item master entry per item/fluid, however many parents use it;
               kind = "manufactured" | "mined" | "raw" | "locked"
    BomLine    parent -> child with qty_per = child units consumed per 1 unit of
               parent (productivity already applied); cycle=True marks the edge
               that closes a recipe loop — its demand is external supply
    Operation  the routing: recipe or resource, machine (work center), speed,
               productivity, cycle time, output per cycle, rate per machine,
               byproducts (co-products per unit of the part)
    llc        low-level code (deepest level a part appears at); exploding in
               topological order means each part is processed once with its
               complete gross requirement

The Lua module is the runtime engine; this one is the reference: scripts/check_bom.py
recomputes every exported number here and compares (the same split Pocket Planner
uses — its Lua solver is checked against SciPy). Keep the two in step.

Run ``python -m factorio_hud.bom <item-or-path> [--rate N] [--inputs a=15,b=30]``
for a text report.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Iterable

import networkx as nx

SCHEMA = 1
EXPORT_DIR = Path.home() / "Library" / "Application Support" / "factorio" / "script-output" / "factorio-hud"


def _as_list(x: Any) -> list:
    """Factorio's table_to_json writes empty arrays as ``{}``."""
    if not x:
        return []
    if isinstance(x, dict):
        return list(x.values())
    return list(x)


def _as_dict(x: Any) -> dict:
    if not x:
        return {}
    if isinstance(x, list):          # an empty Lua table could also come out as []
        return {}
    return dict(x)


# ───── model ─────

@dataclass(frozen=True)
class BomLine:
    parent: str
    child: str
    qty_per: float            # child units per 1 unit of parent
    cycle: bool = False       # loop-closing edge: demand becomes external supply


@dataclass(frozen=True)
class Operation:
    machine: str
    speed: float
    productivity: float
    cycle_time: float
    output_per_cycle: float
    rate_per_machine: float                    # units/s one machine produces
    recipe: str | None = None                  # manufactured parts
    resource: str | None = None                # mined parts
    byproducts: tuple[tuple[str, float], ...] = ()   # (name, units per unit of part)


@dataclass
class Part:
    name: str
    type: str                  # "item" | "fluid"
    kind: str                  # "manufactured" | "mined" | "raw" | "locked"
    llc: int
    op: Operation | None = None
    lock: dict | None = None   # {reason, recipe?, machine?} for locked parts
    note: str | None = None
    children: list[BomLine] = field(default_factory=list)
    parents: list[BomLine] = field(default_factory=list)   # non-cycle edges only


@dataclass
class Explosion:
    demand: float
    requirements: dict[str, float]        # gross units/s of every part
    machines: dict[str, float]            # by machine name ("character" = hand-crafting)
    part_machines: dict[str, float]       # by producing part
    raws: dict[str, float]
    byproducts: dict[str, float]
    locked: dict[str, dict]               # name -> {rate, reason, recipe?, machine?}
    external: dict[str, float]            # demand on loop-closing edges
    inputs: dict[str, float]              # bill of inputs: raws + locked


@dataclass(frozen=True)
class IndentedRow:
    depth: int
    name: str
    kind: str
    qty_per: float             # per 1 unit of the parent row
    ext_qty: float             # per 1 unit of the top item along this path
    shared: bool               # part has more than one parent
    repeat: bool = False       # already expanded above; children omitted
    cycle: bool = False


@dataclass(frozen=True)
class PerfectRatio:
    demand_num: int
    demand_den: int
    machines: dict[str, int]          # producing part -> whole machines
    machine_of: dict[str, str]        # producing part -> machine name

    @property
    def demand(self) -> float:
        return self.demand_num / self.demand_den


@dataclass(frozen=True)
class OutputLimit:
    rate: float | None                 # None: no listed input constrains the output
    bottleneck: str | None
    per_input: dict[str, float]        # max output each listed input allows
    unconstrained: list[str]           # inputs not in the supplies (assumed unlimited)


# ───── fractions (mirrors to_fraction in scripts/bom.lua exactly) ─────

def to_fraction(x: float, max_den: int = 1000) -> tuple[int, int] | None:
    """Best rational n/d of x >= 0 with d <= max_den from continued-fraction convergents."""
    h_prev, h, k_prev, k = 0, 1, 1, 0
    v = x
    for _ in range(64):
        a = math.floor(v)
        h_next, k_next = a * h + h_prev, a * k + k_prev
        if k_next > max_den:
            break
        h_prev, h, k_prev, k = h, h_next, k, k_next
        frac = v - a
        if abs(x - h / k) <= 1e-9 * max(1.0, x) or frac < 1e-12:
            break
        v = 1 / frac
    if k == 0 or abs(x - h / k) > 1e-6 * max(1.0, x):
        return None
    return int(h), int(k)


# ───── the structure ─────

class ProductStructure:
    def __init__(self, top: str, parts: dict[str, Part], topo: list[str], *,
                 use_research: bool = False, cycles: int = 0, meta: dict | None = None):
        self.top = top
        self.parts = parts
        self.topo = topo
        self.use_research = use_research
        self.cycles = cycles
        self.meta = meta or {}
        self.depth = max((p.llc for p in parts.values()), default=0)

        # parent -> child (structure direction). Duplicate lines for the same child
        # (rare) are merged by summing qty_per, which explodes identically.
        g = nx.DiGraph(top=top)
        for p in parts.values():
            g.add_node(p.name, kind=p.kind, llc=p.llc, type=p.type)
        for p in parts.values():
            for e in p.children:
                if g.has_edge(p.name, e.child):
                    g[p.name][e.child]["qty_per"] += e.qty_per
                else:
                    g.add_edge(p.name, e.child, qty_per=e.qty_per, cycle=e.cycle)
        self.graph: nx.DiGraph = g
        # Loop-free view: the BOM proper (a DAG rooted at the top item).
        self.dag: nx.DiGraph = nx.subgraph_view(g, filter_edge=lambda u, v: not g[u][v]["cycle"])
        try:
            self.order: list[str] = list(nx.lexicographical_topological_sort(self.dag))
        except nx.NetworkXUnfeasible:      # not a DAG; validate() reports it
            self.order = list(topo)

    # ── loading ──

    @classmethod
    def from_dict(cls, d: dict) -> "ProductStructure":
        if d.get("schema") != SCHEMA:
            raise ValueError(f"unsupported BOM schema {d.get('schema')!r} (expected {SCHEMA})")
        parts: dict[str, Part] = {}
        for pd in _as_list(d.get("parts")):
            op = None
            od = pd.get("op")
            if od:
                op = Operation(
                    machine=od["machine"], speed=od["speed"], productivity=od["productivity"],
                    cycle_time=od["cycle_time"], output_per_cycle=od["output_per_cycle"],
                    rate_per_machine=od["rate_per_machine"],
                    recipe=od.get("recipe"), resource=od.get("resource"),
                    byproducts=tuple((b["name"], b["per_unit"]) for b in _as_list(od.get("byproducts"))),
                )
            part = Part(name=pd["name"], type=pd["type"], kind=pd["kind"], llc=pd["llc"],
                        op=op, lock=pd.get("lock"), note=pd.get("note"))
            part.children = [BomLine(pd["name"], c["child"], c["qty_per"], bool(c.get("cycle")))
                             for c in _as_list(pd.get("children"))]
            parts[part.name] = part
        for p in parts.values():
            for e in p.children:
                if not e.cycle and e.child in parts:
                    parts[e.child].parents.append(e)
        meta = {k: v for k, v in d.items()
                if k not in ("schema", "top", "use_research", "depth", "cycles", "topo", "parts")}
        return cls(d["top"], parts, list(_as_list(d.get("topo"))),
                   use_research=bool(d.get("use_research")), cycles=int(d.get("cycles", 0)), meta=meta)

    @classmethod
    def load(cls, path_or_name: str | Path) -> "ProductStructure":
        """Load an export by path, or by item name from the default script-output folder."""
        p = Path(path_or_name)
        if not p.exists() and not p.suffix:
            p = EXPORT_DIR / f"bom-{path_or_name}.json"
        with open(p, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    # ── requirements ──

    def explode(self, demand: float) -> Explosion:
        req: dict[str, float] = {self.top: demand}
        external: dict[str, float] = {}
        for name in self.order:
            q = req.get(name, 0.0)
            for child, attrs in self.graph[name].items():
                add = q * attrs["qty_per"]
                if attrs["cycle"]:
                    external[child] = external.get(child, 0.0) + add
                else:
                    req[child] = req.get(child, 0.0) + add

        machines: dict[str, float] = {}
        part_machines: dict[str, float] = {}
        raws: dict[str, float] = {}
        byproducts: dict[str, float] = {}
        locked: dict[str, dict] = {}
        for name, q in req.items():
            p = self.parts[name]
            if p.kind in ("manufactured", "mined"):
                op = p.op
                assert op is not None
                if op.rate_per_machine > 0:
                    m = q / op.rate_per_machine
                    machines[op.machine] = machines.get(op.machine, 0.0) + m
                    part_machines[name] = m
                if p.kind == "mined":
                    raws[name] = raws.get(name, 0.0) + q
                for bp, per_unit in op.byproducts:
                    byproducts[bp] = byproducts.get(bp, 0.0) + q * per_unit
            elif p.kind == "locked":
                locked[name] = {"rate": q, **(p.lock or {})}
                op = p.op           # expanded locked part: what it will take once researched
                if op is not None and op.rate_per_machine > 0:
                    m = q / op.rate_per_machine
                    machines[op.machine] = machines.get(op.machine, 0.0) + m
                    part_machines[name] = m
                    for bp, per_unit in op.byproducts:
                        byproducts[bp] = byproducts.get(bp, 0.0) + q * per_unit
                    if op.resource:
                        raws[name] = raws.get(name, 0.0) + q
            else:
                raws[name] = raws.get(name, 0.0) + q
        for name, q in external.items():
            raws[name] = raws.get(name, 0.0) + q

        inputs = dict(raws)
        for name, info in locked.items():
            p = self.parts[name]
            if not p.children and p.op is None:      # dead end: has to come from outside
                inputs[name] = inputs.get(name, 0.0) + info["rate"]
        return Explosion(demand, req, machines, part_machines, raws, byproducts, locked, external, inputs)

    def ratios(self) -> Explosion:
        """Requirements per 1 unit/s of the top item."""
        return self.explode(1.0)

    # ── navigation ──

    def where_used(self, name: str) -> list[BomLine]:
        """Single-level implosion: the parents that consume `name` (loop edges excluded)."""
        if name not in self.dag:
            return []
        return [BomLine(parent, name, self.graph[parent][name]["qty_per"])
                for parent in self.dag.predecessors(name)]

    def used_in(self, name: str) -> set[str]:
        """Multi-level implosion: every part that `name` ends up in (networkx ancestors)."""
        return nx.ancestors(self.dag, name) if name in self.dag else set()

    def components_of(self, name: str) -> set[str]:
        """Every part below `name` in the structure (networkx descendants)."""
        return nx.descendants(self.dag, name) if name in self.dag else set()

    def pegging(self, name: str, limit: int = 100) -> list[list[str]]:
        """Paths from the top down to `name`: why this part is needed (all simple paths)."""
        if name not in self.dag:
            return []
        if name == self.top:
            return [[self.top]]
        return [list(p) for p in islice(nx.all_simple_paths(self.dag, self.top, name), limit)]

    def low_level_codes(self) -> dict[str, int]:
        """LLC from the graph: topological generation == longest path from the top."""
        return {n: i for i, gen in enumerate(nx.topological_generations(self.dag)) for n in gen}

    def loops(self) -> list[list[str]]:
        """Every recipe loop in the full structure (networkx simple_cycles)."""
        return [list(c) for c in nx.simple_cycles(self.graph)]

    def flow_graph(self, rate: float) -> nx.DiGraph:
        """Material flow at `rate`: edges child -> parent with the flow in units/s.

        Nodes carry rate, kind, machine and machines (count). Loop edges keep
        cycle=True. This is the network a flow engine optimises over.
        """
        x = self.explode(rate)
        f = nx.DiGraph(top=self.top, rate=rate)
        for name, p in self.parts.items():
            f.add_node(name, kind=p.kind, rate=x.requirements.get(name, 0.0),
                       machine=p.op.machine if p.op else None,
                       machines=x.part_machines.get(name), llc=p.llc)
        for parent, child, attrs in self.graph.edges(data=True):
            flow = x.requirements.get(parent, 0.0) * attrs["qty_per"]
            f.add_edge(child, parent, flow=flow, qty_per=attrs["qty_per"], cycle=attrs["cycle"])
        return f

    def indented(self, max_rows: int = 500) -> list[IndentedRow]:
        rows: list[IndentedRow] = []
        expanded: set[str] = set()

        def walk(name: str, depth: int, qty_per: float, ext: float, cycle: bool) -> None:
            if len(rows) >= max_rows:
                return
            p = self.parts[name]
            repeat = (not cycle) and name in expanded and bool(p.children)
            rows.append(IndentedRow(depth, name, p.kind, qty_per, ext, len(p.parents) > 1, repeat, cycle))
            if cycle or name in expanded:
                return
            expanded.add(name)
            for e in p.children:
                walk(e.child, depth + 1, e.qty_per, ext * e.qty_per, e.cycle)

        walk(self.top, 0, 1.0, 1.0, False)
        return rows

    # ── ratios ──

    def perfect_ratio(self, max_den: int = 1000, include_mined: bool = False) -> PerfectRatio | None:
        """Smallest output rate where every production step runs whole machines.

        With machines-per-1/s m_i = n_i/d_i (lowest terms) the rate is lcm(d_i)/gcd(n_i).
        Hand-crafting is skipped; mining steps only with include_mined.
        """
        x = self.explode(1.0)
        steps: list[tuple[str, str, int, int]] = []
        lcm_d, gcd_n = 1, 0
        for name in self.order:
            p = self.parts[name]
            m = x.part_machines.get(name)
            if m is None or m <= 1e-12 or p.op is None or p.op.machine == "character":
                continue
            if not (p.kind == "manufactured" or (include_mined and p.kind == "mined")):
                continue
            frac = to_fraction(m, max_den)
            if frac is None or frac[0] == 0:
                return None
            n, d = frac
            steps.append((name, p.op.machine, n, d))
            lcm_d = math.lcm(lcm_d, d)
            gcd_n = math.gcd(gcd_n, n)
            if lcm_d > 1e9:
                return None
        if not steps or gcd_n == 0:
            return None
        return PerfectRatio(
            demand_num=lcm_d, demand_den=gcd_n,
            machines={name: (lcm_d // d) * (n // gcd_n) for name, _, n, d in steps},
            machine_of={name: machine for name, machine, _, _ in steps},
        )

    def output_from_inputs(self, supplies: dict[str, float]) -> OutputLimit:
        """Highest top-item rate the supplies support, and the input that runs out first."""
        rate: float | None = None
        bottleneck: str | None = None
        per_input: dict[str, float] = {}
        unconstrained: list[str] = []
        for name, u in self.ratios().inputs.items():
            if u <= 0:
                continue
            if name in supplies:
                r = supplies[name] / u
                per_input[name] = r
                if rate is None or r < rate or (r == rate and bottleneck is not None and name < bottleneck):
                    rate, bottleneck = r, name
            else:
                unconstrained.append(name)
        return OutputLimit(rate, bottleneck, per_input, sorted(unconstrained))

    # ── checks ──

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.top not in self.parts:
            return [f"top part {self.top!r} missing"]
        if self.parts[self.top].llc != 0:
            problems.append("top part llc != 0")
        if sorted(self.topo) != sorted(self.parts):
            problems.append("topological order does not list every part exactly once")
        # Graph-theory checks (networkx): the BOM proper must be a DAG rooted at the top,
        # every part reachable from it, and the exported LLCs must equal the generations.
        if not nx.is_directed_acyclic_graph(self.dag):
            problems.append("non-loop edges contain a cycle (the BOM is not a DAG)")
        else:
            unreachable = set(self.parts) - nx.descendants(self.dag, self.top) - {self.top}
            if unreachable:
                problems.append(f"parts not reachable from the top: {sorted(unreachable)}")
            if self.dag.in_degree(self.top) != 0:
                problems.append("the top part has a parent")
            llc = self.low_level_codes()
            for n, p in self.parts.items():
                if n in llc and llc[n] != p.llc:
                    problems.append(f"{n}: exported llc {p.llc} != longest path from top {llc[n]}")
        pos = {n: i for i, n in enumerate(self.topo)}
        for p in self.parts.values():
            if p.kind in ("manufactured", "mined") and p.op is None:
                problems.append(f"{p.name}: {p.kind} part without an operation")
            if p.kind == "locked" and not p.lock:
                problems.append(f"{p.name}: locked part without lock info")
            if p.children and (p.kind == "raw" or (p.kind == "locked" and p.op is None)):
                problems.append(f"{p.name}: {p.kind} part has children but no operation")
            for e in p.children:
                if e.child not in self.parts:
                    problems.append(f"{p.name} -> {e.child}: unknown child")
                    continue
                if not (e.qty_per > 0 and math.isfinite(e.qty_per)):
                    problems.append(f"{p.name} -> {e.child}: bad qty_per {e.qty_per}")
                if not e.cycle:
                    if self.parts[e.child].llc <= p.llc:
                        problems.append(f"{p.name} -> {e.child}: llc does not increase")
                    if pos.get(e.child, -1) <= pos.get(p.name, -1):
                        problems.append(f"{p.name} -> {e.child}: child before parent in topological order")
        return problems

    # ── reporting ──

    def report(self, rate: float = 1.0, supplies: dict[str, float] | None = None) -> str:
        x = self.explode(rate)
        out = [f"{self.top} @ {rate:g}/s   ({len(self.parts)} parts, {self.depth + 1} levels, "
               f"{self.cycles} loop(s), {'your research' if self.use_research else 'ignoring research'})",
               "", "Indented BOM (qty per parent | per 1 top | at this rate):"]
        for r in self.indented():
            flag = " (loop)" if r.cycle else " (see above)" if r.repeat else ""
            kind = "" if r.kind == "manufactured" else f" [{r.kind}]"
            out.append(f"  {'  ' * r.depth}{r.name}{kind}  x{r.qty_per:.4g} | {r.ext_qty:.4g} | "
                       f"{r.ext_qty * rate:.4g}/s{flag}")
        out += ["", "Machines:"]
        out += [f"  {m}: {c:.2f}" for m, c in sorted(x.machines.items(), key=lambda kv: -kv[1])]
        out += ["", "Bill of inputs:"]
        out += [f"  {n}: {q:.4g}/s" for n, q in sorted(x.inputs.items(), key=lambda kv: -kv[1])]
        if x.byproducts:
            out += ["", "Byproducts:"] + [f"  {n}: {q:.4g}/s" for n, q in sorted(x.byproducts.items())]
        pr = self.perfect_ratio()
        out.append("")
        if pr:
            steps = ", ".join(f"{pr.machines[n]} {pr.machine_of[n]} ({n})" for n in self.topo if n in pr.machines)
            out.append(f"Perfect ratio: {pr.demand:g}/s -> {steps}")
        else:
            out.append("Perfect ratio: none with small whole numbers")
        if supplies:
            lim = self.output_from_inputs(supplies)
            if lim.rate is None:
                out.append("Output from inputs: none of the listed inputs is used")
            else:
                out.append(f"Output from inputs: {lim.rate:.4g}/s, limited by {lim.bottleneck}"
                           + (f" (assumed unlimited: {', '.join(lim.unconstrained)})" if lim.unconstrained else ""))
        return "\n".join(out)


def _parse_supplies(s: str | None) -> dict[str, float]:
    supplies: dict[str, float] = {}
    for chunk in (s or "").split(","):
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            supplies[k.strip()] = float(v)
    return supplies


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Report on a BOM exported with /fhud-bom")
    ap.add_argument("bom", help="item name (looks in script-output/factorio-hud) or path to a bom-*.json")
    ap.add_argument("--rate", type=float, default=None, help="output rate (default: the export's rate)")
    ap.add_argument("--inputs", help="supplies for the inputs->output check, e.g. iron-ore=15,copper-ore=15")
    args = ap.parse_args(list(argv) if argv is not None else None)
    ps = ProductStructure.load(args.bom)
    problems = ps.validate()
    rate = args.rate if args.rate is not None else float(_as_dict(ps.meta.get("explosion")).get("demand", 1.0))
    print(ps.report(rate, _parse_supplies(args.inputs)))
    if problems:
        print("\nSTRUCTURE PROBLEMS:\n  " + "\n  ".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
