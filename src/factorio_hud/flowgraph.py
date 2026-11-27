"""Node view: draw a product structure as a left-to-right flow (data-pipeline) graph.

Reads a /fhud-bom export (see bom.py) and takes its networkx flow graph
(``ProductStructure.flow_graph``: material flows child -> parent with rates).
Graphviz ``dot`` does the layout — layered (Sugiyama) ranks, crossing minimisation,
spline edge routing — and this module draws the result as a self-contained HTML
page: item cards with the game's own icons, arrows sized by flow rate with
animated flow, rate pills, hover highlighting, pan/zoom, and a side panel with the
bill of inputs, machines, byproducts and the perfect ratio.

    python -m factorio_hud.flowgraph electronic-circuit [--rate 15] [--out graph.html] [--open]

Needs the Graphviz ``dot`` binary (``brew install graphviz``). Icons are read from
the game install (``FACTORIO_DATA``, default the macOS app bundle); without it the
cards fall back to monograms.
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import math
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Iterable

import graphviz

from .bom import EXPORT_DIR, ProductStructure, _as_dict

FACTORIO_DATA = Path(os.environ.get("FACTORIO_DATA", "/Applications/factorio.app/Contents/data"))
ICON_PACKS = ("base", "space-age", "quality", "elevated-rails", "core")

CARD_W, CARD_H = 256, 66          # px; Graphviz works in points (1/72 in)
KIND_CLASS = {"manufactured": "made", "mined": "mined", "raw": "raw", "locked": "locked"}


def pretty(name: str) -> str:
    if name == "character":          # the "machine" for steps you craft by hand
        return "Hand-crafting"
    return name.replace("-", " ").capitalize()


def fmt_rate(r: float) -> str:
    if r >= 100:
        return f"{r:.0f}/s"
    if r >= 10:
        return f"{r:.1f}/s"
    return f"{r:.3g}/s"


def fmt_count(n: float) -> str:
    return f"{n:.0f}" if n >= 100 else f"{n:.1f}" if n >= 10 else f"{n:.2f}"


# ───── icons from the game install ─────

@lru_cache(maxsize=1)
def _icon_index() -> dict[str, Path]:
    index: dict[str, Path] = {}
    for pack in ICON_PACKS:
        root = FACTORIO_DATA / pack / "graphics" / "icons"
        if root.is_dir():
            for f in sorted(root.rglob("*.png")):
                index.setdefault(f.stem, f)
    return index


@lru_cache(maxsize=None)
def icon_data_uri(name: str) -> str | None:
    f = _icon_index().get(name)
    if f is None:
        return None
    return "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode("ascii")


def _icon_id(name: str) -> str:
    return "i-" + re.sub(r"[^a-z0-9-]", "-", name.lower())


def icon_defs(names: Iterable[str]) -> str:
    """One <symbol> per icon (the 64px mip; files hold 64+32+16+8 side by side)."""
    out = []
    for n in sorted(set(names)):
        uri = icon_data_uri(n)
        if uri:
            out.append(f'<symbol id="{_icon_id(n)}" viewBox="0 0 64 64"><image href="{uri}" width="120" height="64"/></symbol>')
    return "".join(out)


def icon_svg(name: str, x: float, y: float, size: float, used: set[str] | None = None) -> str:
    """Reference to the icon's symbol (see icon_defs), or a monogram if the game isn't installed."""
    uri = icon_data_uri(name)
    if uri is None:
        initials = "".join(w[0] for w in name.split("-")[:2]).upper()
        return (f'<g class="mono"><rect x="{x:.1f}" y="{y:.1f}" width="{size}" height="{size}" rx="{size / 4:.1f}"/>'
                f'<text x="{x + size / 2:.1f}" y="{y + size / 2 + 4:.1f}" text-anchor="middle">{html.escape(initials)}</text></g>')
    if used is not None:
        used.add(name)
    return f'<use href="#{_icon_id(name)}" x="{x:.1f}" y="{y:.1f}" width="{size}" height="{size}"/>'


def icon_img(name: str, size: int = 20, used: set[str] | None = None) -> str:
    """Inline icon for the page: reuses the graph's <symbol>, so each image is embedded once."""
    if icon_data_uri(name) is None:
        return f'<span class="ico mono" style="width:{size}px;height:{size}px"></span>'
    if used is not None:
        used.add(name)
    return f'<svg class="ico" width="{size}" height="{size}" aria-hidden="true"><use href="#{_icon_id(name)}"/></svg>'



# ───── layout (Graphviz) ─────

def build_dot(ps: ProductStructure, rate: float) -> graphviz.Digraph:
    """Layout-only graph: fixed-size boxes for the cards, rate labels for spacing."""
    fg = ps.flow_graph(rate)
    dot = graphviz.Digraph(
        "flow",
        graph_attr={"rankdir": "LR", "nodesep": "0.45", "ranksep": "0.85", "splines": "spline", "pad": "0.4"},
        node_attr={"shape": "box", "fixedsize": "true", "label": "",
                   "width": f"{CARD_W / 72:.3f}", "height": f"{CARD_H / 72:.3f}"},
        edge_attr={"fontsize": "11", "fontname": "Helvetica"},
    )
    sources = [n for n in fg.nodes if not any(not d["cycle"] for _, _, d in fg.in_edges(n, data=True))]
    with dot.subgraph(name="sources") as s:
        s.attr(rank="min")
        for n in sources:
            s.node(n)
    if ps.top not in sources:
        with dot.subgraph(name="output") as s:
            s.attr(rank="max")
            s.node(ps.top)
    for n in fg.nodes:
        dot.node(n)
    for child, parent, d in fg.edges(data=True):
        dot.edge(child, parent, label=fmt_rate(d["flow"]), **({"constraint": "false"} if d["cycle"] else {}))
    return dot


def _layout(ps: ProductStructure, rate: float) -> tuple[dict, list, float, float]:
    """Run dot; return node centres, edge geometry and the canvas size (y down)."""
    data = json.loads(build_dot(ps, rate).pipe(format="json").decode("utf-8"))
    x0, y0, x1, y1 = (float(v) for v in data["bb"].split(","))
    width, height = x1 - x0, y1 - y0

    def pt(s: str) -> tuple[float, float]:
        a, b = s.split(",")[-2:]
        return float(a) - x0, height - (float(b) - y0)

    by_id = {o["_gvid"]: o for o in data.get("objects", []) if "pos" in o}
    nodes = {o["name"]: pt(o["pos"]) for o in by_id.values()}
    edges = []
    for e in data.get("edges", []):
        toks = e["pos"].split()
        end = None
        pts = []
        for t in toks:
            if t.startswith("e,"):
                end = pt(t[2:])
            elif t.startswith("s,"):
                continue
            else:
                pts.append(pt(t))
        edges.append({"tail": by_id[e["tail"]]["name"], "head": by_id[e["head"]]["name"],
                      "pts": pts, "end": end, "lp": pt(e["lp"]) if "lp" in e else None})
    return nodes, edges, width, height


def layout_positions(ps: ProductStructure, rate: float = 1.0) -> dict[str, tuple[float, float]]:
    """Node centres from Graphviz (px, y down). Handy for tests and future in-game drawing."""
    return _layout(ps, rate)[0]


# ───── drawing ─────

def render_svg(ps: ProductStructure, rate: float, extra_icons: Iterable[str] = ()) -> str:
    fg = ps.flow_graph(rate)
    nodes, edges, width, height = _layout(ps, rate)
    flows = [d["flow"] for _, _, d in fg.edges(data=True)]
    max_flow = max(flows, default=1.0) or 1.0
    external = ps.explode(rate).external
    used: set[str] = set(extra_icons)

    out = [f'<svg id="graph" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" '
           f'data-w="{width:.0f}" data-h="{height:.0f}" role="img" '
           f'aria-label="Flow graph for {html.escape(pretty(ps.top))}">',
           '<defs>' + "".join(
               f'<marker id="arrow-{k}" class="arrow {k}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="13" '
               f'markerHeight="13" markerUnits="userSpaceOnUse" orient="auto"><path d="M0,1 L9,5 L0,9 z"/></marker>'
               for k in ("made", "mined", "raw", "locked", "loop")) +
           '<filter id="glow" x="-20%" y="-30%" width="140%" height="160%"><feGaussianBlur stdDeviation="6"/></filter>'
           '</defs>', '<g class="layer-edges">']

    for e in edges:
        d = fg[e["tail"]][e["head"]]
        w = 2 + 10 * math.sqrt(d["flow"] / max_flow)
        p = e["pts"]
        path = f"M{p[0][0]:.1f},{p[0][1]:.1f} " + " ".join(
            f"C{p[i][0]:.1f},{p[i][1]:.1f} {p[i + 1][0]:.1f},{p[i + 1][1]:.1f} {p[i + 2][0]:.1f},{p[i + 2][1]:.1f}"
            for i in range(1, len(p) - 2, 3))
        if e["end"]:
            path += f" L{e['end'][0]:.1f},{e['end'][1]:.1f}"
        src_kind = KIND_CLASS.get(ps.parts[e["tail"]].kind, "raw")
        cls = "edge loop" if d["cycle"] else f"edge from-{src_kind}"
        marker = "loop" if d["cycle"] else src_kind
        tip = f"{pretty(e['tail'])} → {pretty(e['head'])}: {fmt_rate(d['flow'])}" + (" (loop)" if d["cycle"] else "")
        out.append(f'<g class="{cls}" data-from="{html.escape(e["tail"])}" data-to="{html.escape(e["head"])}">'
                   f'<title>{html.escape(tip)}</title>'
                   f'<path class="wire" d="{path}" stroke-width="{w:.1f}" marker-end="url(#arrow-{marker})"/>'
                   f'<path class="pulse" d="{path}" stroke-width="{max(1.5, w / 3):.1f}"/>')
        if e["lp"]:
            label = fmt_rate(d["flow"])
            lw = 10 + 6.4 * len(label)
            lx, ly = e["lp"]
            out.append(f'<g class="pill"><rect x="{lx - lw / 2:.1f}" y="{ly - 10:.1f}" width="{lw:.1f}" height="20" rx="10"/>'
                       f'<text x="{lx:.1f}" y="{ly + 4:.1f}" text-anchor="middle">{label}</text></g>')
        out.append("</g>")
    out.append("</g><g class=\"layer-nodes\">")

    for name, (cx, cy) in nodes.items():
        p = ps.parts[name]
        nd = fg.nodes[name]
        kind = KIND_CLASS.get(p.kind, "raw")
        x, y = cx - CARD_W / 2, cy - CARD_H / 2
        top = name == ps.top
        sub_icon, sub = "", ""
        if p.op is not None and nd.get("machines") is not None:
            sub_icon = icon_svg(p.op.machine, x + 62, y + 45, 14, used)
            sub = f"{fmt_count(nd['machines'])} × {pretty(p.op.machine)}"
        elif p.kind == "locked":
            sub = "needs research"
        elif p.kind == "raw":
            sub = "outside supply" if name in external else "raw input"
        inputs = ", ".join(f"{pretty(c)} {fmt_rate(fg[c][name]['flow'])}" for c in fg.predecessors(name))
        users = ", ".join(pretty(u) for u in fg.successors(name))
        info = {"name": pretty(name), "kind": p.kind, "rate": fmt_rate(nd["rate"]), "level": p.llc,
                "how": (f"{p.op.recipe or p.op.resource} in {pretty(p.op.machine)}" if p.op else ""),
                "per": (f"{p.op.rate_per_machine:.3g}/s per machine" if p.op else ""),
                "machines": sub, "inputs": inputs, "users": users,
                "byproducts": ", ".join(f"{pretty(b)} {fmt_rate(nd['rate'] * per)}" for b, per in p.op.byproducts) if p.op else ""}
        out.append(
            f'<g class="node {kind}{" top" if top else ""}" data-id="{html.escape(name)}" '
            f"data-info='{html.escape(json.dumps(info), quote=True)}'>"
            + (f'<rect class="halo" x="{x - 4:.1f}" y="{y - 4:.1f}" width="{CARD_W + 8}" height="{CARD_H + 8}" rx="14" filter="url(#glow)"/>' if top else "")
            + f'<rect class="card" x="{x:.1f}" y="{y:.1f}" width="{CARD_W}" height="{CARD_H}" rx="12"/>'
            f'<rect class="stripe" x="{x:.1f}" y="{y + 10:.1f}" width="4" height="{CARD_H - 20}" rx="2"/>'
            f'<rect class="tile" x="{x + 12:.1f}" y="{y + 11:.1f}" width="44" height="44" rx="9"/>'
            + icon_svg(name, x + 16, y + 15, 36, used)
            + f'<text class="name" x="{x + 64:.1f}" y="{y + 24:.1f}">{html.escape(pretty(name)[:24])}</text>'
            f'<text class="rate" x="{x + 64:.1f}" y="{y + 41:.1f}">{fmt_rate(nd["rate"])}</text>'
            + sub_icon
            + (f'<text class="sub" x="{x + (80 if sub_icon else 64):.1f}" y="{y + 56:.1f}">{html.escape(sub[:30])}</text>' if sub else "")
            + "</g>")
    out.append(f"</g><defs>{icon_defs(used)}</defs></svg>")
    return "\n".join(out)


# ───── page ─────

PAGE_HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{
  --bg:#f4f3f0; --panel:#ffffff; --card:#ffffff; --tile:#f0eee9; --border:#dedbd4; --fg:#1f1e1c; --muted:#76736c;
  --accent:#d9822b; --made:#3f6fd8; --mined:#2f9e5a; --raw:#8d8a83; --locked:#d9822b; --loop:#d64545;
  --grid:#e4e1da; --shadow:0 1px 2px rgba(0,0,0,.06), 0 6px 18px rgba(0,0,0,.06);
}}
@media (prefers-color-scheme: dark) {{ :root {{
  --bg:#121317; --panel:#1a1c21; --card:#1f2228; --tile:#2a2d35; --border:#30343d; --fg:#ecebe6; --muted:#9a9aa3;
  --accent:#f5a524; --made:#6e9cff; --mined:#4cc38a; --raw:#8f9098; --locked:#f0883e; --loop:#ff6b6b;
  --grid:#1d2026; --shadow:0 1px 2px rgba(0,0,0,.4), 0 10px 30px rgba(0,0,0,.35);
}} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:14px/1.45 ui-sans-serif, -apple-system, system-ui, "Segoe UI", sans-serif; }}
header {{ display:flex; flex-wrap:wrap; align-items:center; gap:16px 28px; padding:20px 24px 14px; }}
.title {{ display:flex; align-items:center; gap:14px; }}
.title .ico {{ border-radius:12px; background:var(--tile); padding:6px; width:56px; height:56px; }}
h1 {{ margin:0; font-size:22px; letter-spacing:-.01em; }}
.subtitle {{ color:var(--muted); font-size:13px; }}
.stats {{ display:flex; flex-wrap:wrap; gap:10px; margin-left:auto; }}
.stat {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:8px 14px; min-width:96px; box-shadow:var(--shadow); }}
.stat b {{ display:block; font-size:18px; font-variant-numeric:tabular-nums; }}
.stat span {{ color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.06em; }}
main {{ display:grid; grid-template-columns:minmax(0,1fr) 300px; gap:16px; padding:0 24px 24px; }}
@media (max-width: 900px) {{ main {{ grid-template-columns:1fr; padding:0 16px 16px; }} header {{ padding:16px; }} }}
.canvas {{ position:relative; height:calc(100vh - 140px); min-height:420px; border:1px solid var(--border); border-radius:16px;
  background:var(--panel) radial-gradient(var(--grid) 1.2px, transparent 1.2px) 0 0/22px 22px; overflow:hidden; box-shadow:var(--shadow); }}
#graph {{ width:100%; height:100%; cursor:grab; user-select:none; }}
#graph.dragging {{ cursor:grabbing; }}
.controls {{ position:absolute; right:12px; top:12px; display:flex; gap:6px; }}
.controls button {{ font:inherit; font-size:13px; min-width:34px; height:32px; padding:0 10px; border-radius:9px; border:1px solid var(--border);
  background:var(--card); color:var(--fg); cursor:pointer; box-shadow:var(--shadow); }}
.controls button:hover {{ border-color:var(--accent); }}
.controls button[aria-pressed="true"] {{ background:var(--accent); color:#1b1408; border-color:var(--accent); }}
.legend {{ position:absolute; left:12px; bottom:12px; display:flex; flex-wrap:wrap; gap:6px 14px; background:color-mix(in srgb, var(--card) 88%, transparent);
  border:1px solid var(--border); border-radius:10px; padding:6px 12px; font-size:12px; color:var(--muted); backdrop-filter:blur(6px); }}
.legend i {{ display:inline-block; width:10px; height:10px; border-radius:3px; margin-right:6px; vertical-align:-1px; }}
aside {{ display:flex; flex-direction:column; gap:14px; }}
.box {{ background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:14px 16px; box-shadow:var(--shadow); }}
.box h2 {{ margin:0 0 10px; font-size:12px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted); }}
.row {{ display:grid; grid-template-columns:22px 1fr auto; gap:8px; align-items:center; padding:4px 0; }}
.row .v {{ font-variant-numeric:tabular-nums; font-weight:600; }}
.bar {{ grid-column:2 / 4; height:4px; border-radius:2px; background:var(--tile); overflow:hidden; margin-top:-2px; }}
.bar i {{ display:block; height:100%; background:var(--mined); border-radius:2px; }}
.ico {{ display:inline-block; flex:none; }}
.ico.mono {{ background:var(--tile); border-radius:5px; }}
.ratio {{ font-size:13px; color:var(--muted); }} .ratio b {{ color:var(--fg); }}
/* graph */
svg text {{ font-family:ui-sans-serif, -apple-system, system-ui, "Segoe UI", sans-serif; }}
.card {{ fill:var(--card); stroke:var(--border); stroke-width:1.2; }}
.tile {{ fill:var(--tile); }}
.node .name {{ font-size:13.5px; font-weight:650; fill:var(--fg); }}
.node .rate {{ font-size:13px; font-weight:600; fill:var(--accent); font-variant-numeric:tabular-nums; }}
.node .sub {{ font-size:11px; fill:var(--muted); }}
.node.made .stripe {{ fill:var(--made); }} .node.mined .stripe {{ fill:var(--mined); }}
.node.raw .stripe {{ fill:var(--raw); }} .node.locked .stripe {{ fill:var(--locked); }}
.node.locked .card {{ stroke:var(--locked); stroke-dasharray:6 4; }}
.node.top .card {{ stroke:var(--accent); stroke-width:2; }}
.node .halo {{ fill:var(--accent); opacity:.28; }}
.mono rect {{ fill:var(--tile); }} .mono text {{ font-size:12px; font-weight:700; fill:var(--muted); }}
.wire {{ fill:none; stroke-linecap:round; opacity:.55; }}
.edge.from-made .wire {{ stroke:var(--made); }} .edge.from-mined .wire {{ stroke:var(--mined); }}
.edge.from-raw .wire, .edge.from-locked .wire {{ stroke:var(--raw); }}
.edge.loop .wire {{ stroke:var(--loop); stroke-dasharray:8 6; opacity:.8; }}
.arrow.made path {{ fill:var(--made); }} .arrow.mined path {{ fill:var(--mined); }}
.arrow.raw path, .arrow.locked path {{ fill:var(--raw); }} .arrow.loop path {{ fill:var(--loop); }}
.pulse {{ fill:none; stroke:#fff; stroke-linecap:round; stroke-dasharray:1 16; opacity:0; }}
.animate .edge:not(.loop) .pulse {{ opacity:.55; animation:flow 1.1s linear infinite; }}
@keyframes flow {{ to {{ stroke-dashoffset:-17; }} }}
@media (prefers-reduced-motion: reduce) {{ .animate .edge .pulse {{ animation:none; opacity:0; }} }}
.pill rect {{ fill:var(--panel); stroke:var(--border); }} .pill text {{ font-size:11px; font-weight:600; fill:var(--muted); font-variant-numeric:tabular-nums; }}
.node, .edge {{ transition:opacity .15s; }}
.focus .node, .focus .edge {{ opacity:.18; }}
.focus .node.on, .focus .edge.on {{ opacity:1; }}
.focus .edge.on .wire {{ opacity:.9; }}
#tip {{ position:fixed; pointer-events:none; max-width:300px; background:var(--panel); border:1px solid var(--border); border-radius:12px;
  padding:10px 12px; box-shadow:var(--shadow); font-size:12.5px; opacity:0; transition:opacity .1s; z-index:9; }}
#tip.show {{ opacity:1; }} #tip h3 {{ margin:0 0 4px; font-size:14px; }} #tip .k {{ color:var(--muted); }}
#tip div {{ margin-top:3px; }}
</style>{extra_head}</head><body>
"""

# The app fragment: everything that changes when a new structure arrives (see liveview.py).
APP = """<header>
  <div class="title">{top_icon}<div><h1>{heading}</h1><div class="subtitle">{subtitle}</div></div></div>
  <div class="stats">{stats}</div>
</header>
<main>
  <section class="canvas" id="canvas">
    {svg}
    <div class="controls">
      <button id="anim" aria-pressed="true" title="Animate the flow">Flow</button>
      <button id="zin" title="Zoom in">+</button><button id="zout" title="Zoom out">−</button>
      <button id="fit" title="Fit to view">Fit</button>
    </div>
    <div class="legend">
      <span><i style="background:var(--made)"></i>made</span><span><i style="background:var(--mined)"></i>mined</span>
      <span><i style="background:var(--raw)"></i>raw / outside</span><span><i style="background:var(--locked)"></i>needs research</span>
      <span><i style="background:var(--loop)"></i>loop</span><span>arrow width = flow rate</span>
    </div>
  </section>
  <aside>{side}</aside>
</main>
"""

# Re-runnable: liveview swaps #app and calls fhudInit() again.
INIT_JS = """window.fhudInit = () => {{
  const svg = document.getElementById('graph'), canvas = document.getElementById('canvas'), tip = document.getElementById('tip');
  const W = +svg.dataset.w, H = +svg.dataset.h;
  let vb = {{x: 0, y: 0, w: W, h: H}};
  const apply = () => svg.setAttribute('viewBox', `${{vb.x}} ${{vb.y}} ${{vb.w}} ${{vb.h}}`);
  const fit = () => {{ const pad = 24, r = canvas.clientWidth / canvas.clientHeight;
    let w = W + pad * 2, h = H + pad * 2; if (w / h < r) w = h * r; else h = w / r;
    vb = {{x: (W - w) / 2, y: (H - h) / 2, w, h}}; apply(); }};
  const zoom = (f, cx, cy) => {{ const r = svg.getBoundingClientRect();
    const px = vb.x + (cx - r.left) / r.width * vb.w, py = vb.y + (cy - r.top) / r.height * vb.h;
    vb.w *= f; vb.h *= f; vb.x = px - (cx - r.left) / r.width * vb.w; vb.y = py - (cy - r.top) / r.height * vb.h; apply(); }};
  svg.addEventListener('wheel', e => {{ e.preventDefault(); zoom(e.deltaY > 0 ? 1.12 : 1 / 1.12, e.clientX, e.clientY); }}, {{passive: false}});
  let drag = null;
  svg.addEventListener('pointerdown', e => {{ drag = {{x: e.clientX, y: e.clientY, vx: vb.x, vy: vb.y}}; svg.classList.add('dragging'); svg.setPointerCapture(e.pointerId); }});
  svg.addEventListener('pointermove', e => {{ if (!drag) return; const r = svg.getBoundingClientRect();
    vb.x = drag.vx - (e.clientX - drag.x) / r.width * vb.w; vb.y = drag.vy - (e.clientY - drag.y) / r.height * vb.h; apply(); }});
  const end = () => {{ drag = null; svg.classList.remove('dragging'); }};
  svg.addEventListener('pointerup', end); svg.addEventListener('pointercancel', end);
  const mid = () => {{ const r = svg.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }};
  document.getElementById('zin').onclick = () => zoom(1 / 1.25, ...mid());
  document.getElementById('zout').onclick = () => zoom(1.25, ...mid());
  document.getElementById('fit').onclick = fit;
  const anim = document.getElementById('anim');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const setAnim = on => {{ svg.classList.toggle('animate', on); anim.setAttribute('aria-pressed', on); }};
  setAnim(!reduce); anim.onclick = () => setAnim(anim.getAttribute('aria-pressed') !== 'true');
  // hover: highlight a part with everything flowing into and out of it
  const edges = [...svg.querySelectorAll('.edge')];
  const esc = s => s.replace(/[&<>]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;'}})[c]);
  svg.querySelectorAll('.node').forEach(n => {{
    const id = n.dataset.id, info = JSON.parse(n.dataset.info);
    n.addEventListener('pointerenter', () => {{
      svg.classList.add('focus'); n.classList.add('on');
      edges.forEach(e => {{ if (e.dataset.from === id || e.dataset.to === id) {{ e.classList.add('on');
        svg.querySelector(`.node[data-id="${{CSS.escape(e.dataset.from === id ? e.dataset.to : e.dataset.from)}}"]`)?.classList.add('on'); }} }});
      const line = (k, v) => v ? `<div><span class="k">${{k}}</span> ${{esc(String(v))}}</div>` : '';
      tip.innerHTML = `<h3>${{esc(info.name)}}</h3>` + line('Rate', info.rate) + line('Kind', `${{info.kind}} · level ${{info.level}}`)
        + line('Made by', info.how) + line('Machines', info.machines) + line('', info.per)
        + line('Inputs', info.inputs) + line('Feeds', info.users) + line('Byproducts', info.byproducts);
      tip.classList.add('show');
    }});
    n.addEventListener('pointermove', e => {{ tip.style.left = Math.min(e.clientX + 16, innerWidth - 320) + 'px'; tip.style.top = (e.clientY + 16) + 'px'; }});
    n.addEventListener('pointerleave', () => {{ svg.classList.remove('focus'); svg.querySelectorAll('.on').forEach(x => x.classList.remove('on')); tip.classList.remove('show'); }});
  }});
  window.__fhudFit = fit; fit();
}};
if (!window.__fhudResize) {{ window.__fhudResize = true; addEventListener('resize', () => window.__fhudFit && window.__fhudFit()); }}
window.fhudInit();

"""

PAGE = PAGE_HEAD + """<div id="app">{app}</div>
<div id="tip"></div>
{extra_body}<script>
""" + INIT_JS + """</script>
{extra_script}</body></html>
"""



def _side_panel(ps: ProductStructure, rate: float, used: set[str]) -> str:
    x = ps.explode(rate)

    def ico(n: str, size: int = 20) -> str:      # records which icons the panel uses
        return icon_img(n, size, used)

    parts = []
    inputs = sorted(x.inputs.items(), key=lambda kv: -kv[1])
    if inputs:
        top = inputs[0][1] or 1
        rows = "".join(f'<div class="row">{ico(n)}<span>{html.escape(pretty(n))}</span><span class="v">{fmt_rate(q)}</span>'
                       f'<div class="bar"><i style="width:{100 * q / top:.0f}%"></i></div></div>' for n, q in inputs)
        parts.append(f'<div class="box"><h2>Bill of inputs</h2>{rows}</div>')
    machines = sorted(x.machines.items(), key=lambda kv: -kv[1])
    if machines:
        rows = "".join(f'<div class="row">{ico(m)}<span>{html.escape(pretty(m))}</span><span class="v">{fmt_count(c)}</span></div>'
                       for m, c in machines)
        parts.append(f'<div class="box"><h2>Machines</h2>{rows}</div>')
    if x.byproducts:
        rows = "".join(f'<div class="row">{ico(n)}<span>{html.escape(pretty(n))}</span><span class="v">{fmt_rate(q)}</span></div>'
                       for n, q in sorted(x.byproducts.items(), key=lambda kv: -kv[1]))
        parts.append(f'<div class="box"><h2>Byproducts</h2>{rows}</div>')
    if x.locked:
        rows = "".join(f'<div class="row">{ico(n)}<span>{html.escape(pretty(n))}</span><span class="v">{fmt_rate(info["rate"])}</span></div>'
                       for n, info in x.locked.items())
        parts.append(f'<div class="box"><h2>Needs research</h2>{rows}</div>')
    pr = ps.perfect_ratio()
    if pr and sum(pr.machines.values()) <= 300:
        steps = " · ".join(f"<b>{pr.machines[n]}</b> {html.escape(pretty(pr.machine_of[n]))} ({html.escape(pretty(n))})"
                           for n in ps.order if n in pr.machines)
        parts.append(f'<div class="box"><h2>Perfect ratio</h2><div class="ratio"><b>{fmt_rate(pr.demand)}</b> runs every step '
                     f'on whole machines: {steps}</div></div>')
    loops = ps.loops()
    if loops:
        rows = "".join(f'<div class="ratio">{" → ".join(html.escape(pretty(n)) for n in [*c, c[0]])}</div>' for c in loops)
        parts.append(f'<div class="box"><h2>Loops</h2>{rows}<div class="ratio" style="margin-top:6px">Loop demand is shown as outside supply.</div></div>')
    return "\n".join(parts)


def render_app(ps: ProductStructure, rate: float) -> tuple[str, str]:
    """(title, app fragment) for the structure at `rate`."""
    x = ps.explode(rate)
    stats = [(fmt_rate(rate), "output"), (str(len(ps.parts)), "parts"), (str(ps.depth + 1), "levels"),
             (fmt_count(sum(c for m, c in x.machines.items() if m != "character")), "machines"),
             (str(len(x.inputs)), "inputs")]
    stats_html = "".join(f'<div class="stat"><b>{v}</b><span>{k}</span></div>' for v, k in stats)
    sent = _as_dict(ps.meta.get("sent"))
    via = f" · sent from {html.escape(str(sent['machine']).replace('-', ' '))}" if sent.get("machine") else ""
    subtitle = (f"{'Using your research' if ps.use_research else 'Ignoring research'} · "
                f"{len(ps.loops())} loop(s){via} · layout by Graphviz, structure by networkx")
    used: set[str] = set()
    side = _side_panel(ps, rate, used)
    top_icon = icon_img(ps.top, 44, used)
    app = APP.format(top_icon=top_icon, heading=html.escape(pretty(ps.top)), subtitle=subtitle,
                     stats=stats_html, svg=render_svg(ps, rate, used), side=side)
    return f"Flow: {pretty(ps.top)}", app


def render_html(ps: ProductStructure, rate: float, *, extra_head: str = "", extra_body: str = "",
                extra_script: str = "") -> str:
    title, app = render_app(ps, rate)
    return PAGE.format(title=html.escape(title), app=app, extra_head=extra_head,
                       extra_body=extra_body, extra_script=extra_script)


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Draw a /fhud-bom export as a flow graph (HTML)")
    ap.add_argument("bom", help="item name (looks in script-output/factorio-hud) or path to a bom-*.json")
    ap.add_argument("--rate", type=float, default=None, help="output rate (default: the export's rate)")
    ap.add_argument("--out", help="output HTML path (default: flow-<item>.html next to the export)")
    ap.add_argument("--open", action="store_true", help="open the page in the default browser (macOS)")
    args = ap.parse_args(list(argv) if argv is not None else None)

    ps = ProductStructure.load(args.bom)
    rate = args.rate if args.rate is not None else float(_as_dict(ps.meta.get("explosion")).get("demand", 1.0))
    src = Path(args.bom)
    out = Path(args.out) if args.out else (src.parent if src.suffix == ".json" else EXPORT_DIR) / f"flow-{ps.top}.html"
    out.write_text(render_html(ps, rate), encoding="utf-8")
    print(out)
    if args.open:
        subprocess.run(["open", str(out)], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
