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

CARD_W, CARD_H = 340, 104         # px; Graphviz works in points (1/72 in)
KIND_CLASS = {"manufactured": "made", "mined": "mined", "raw": "raw", "locked": "locked"}
# Same colours as the CSS tokens, written onto the SVG too, so the graph never falls back to black
# (e.g. a live page still holding an older stylesheet).
KIND_HEX = {"made": "#8b7cf6", "mined": "#2dd4bf", "raw": "#8a8f98", "locked": "#f2994a", "loop": "#eb5757", "top": "#a5b4fc"}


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
        graph_attr={"rankdir": "LR", "nodesep": "1.1", "ranksep": "1.9", "splines": "spline", "pad": "0.4"},
        node_attr={"shape": "box", "fixedsize": "true", "label": "",
                   "width": f"{CARD_W / 72:.3f}", "height": f"{CARD_H / 72:.3f}"},
        edge_attr={"arrowhead": "none"},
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
        dot.edge(child, parent, **({"constraint": "false"} if d["cycle"] else {}))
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

KIND_LABEL = {"made": "made", "mined": "mined", "raw": "raw input", "locked": "needs research", "top": "output"}


def _trim(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _ports(names: list[str], centre: float) -> dict[str, float]:
    """Spread several wires along one side of a card, in the order of the cards they come from."""
    gap = min(16.0, CARD_H * 0.6 / max(1, len(names)))
    return {n: centre + (i - (len(names) - 1) / 2) * gap for i, n in enumerate(names)}


def _bezier_mid(p0, p1, p2, p3) -> tuple[float, float]:
    return ((p0[0] + 3 * p1[0] + 3 * p2[0] + p3[0]) / 8, (p0[1] + 3 * p1[1] + 3 * p2[1] + p3[1]) / 8)


def render_svg(ps: ProductStructure, rate: float, extra_icons: Iterable[str] = ()) -> str:
    """The node space. Graphviz places the cards; the wires are drawn here as smooth S-curves
    (horizontal tangents at both ends), coloured from the source part's kind to the target's,
    over a blurred glow layer, with animated dots for the flow."""
    fg = ps.flow_graph(rate)
    nodes, gv_edges, width, height = _layout(ps, rate)
    routes = {(e["tail"], e["head"]): e["pts"] for e in gv_edges}
    flows = [d["flow"] for _, _, d in fg.edges(data=True)]
    max_flow = max(flows, default=1.0) or 1.0
    external = ps.explode(rate).external
    used: set[str] = set(extra_icons)
    half_w, half_h = CARD_W / 2, CARD_H / 2

    def kind_of(n: str) -> str:
        return "top" if n == ps.top else KIND_CLASS.get(ps.parts[n].kind, "raw")

    def forward(t: str, h: str, d: dict) -> bool:
        return not d["cycle"] and nodes[h][0] - nodes[t][0] > CARD_W * 0.6

    # ports: forward wires leave the right side and enter the left side, ordered top to bottom
    outs: dict[str, list[str]] = {}
    ins: dict[str, list[str]] = {}
    for t, h, d in fg.edges(data=True):
        if forward(t, h, d):
            outs.setdefault(t, []).append(h)
            ins.setdefault(h, []).append(t)
    out_y = {t: _ports(sorted(hs, key=lambda h: nodes[h][1]), nodes[t][1]) for t, hs in outs.items()}
    in_y = {h: _ports(sorted(ts, key=lambda t: nodes[t][1]), nodes[h][1]) for h, ts in ins.items()}

    grads, glows, wires, pills, sockets = [], [], [], [], []
    bottom = height
    for i, (t, h, d) in enumerate(fg.edges(data=True)):
        (tx, ty), (hx, hy) = nodes[t], nodes[h]
        if forward(t, h, d):
            p0, p3 = (tx + half_w, out_y[t][h]), (hx - half_w, in_y[h][t])
            pts = list(routes.get((t, h), []))
            if len(pts) >= 7 and (len(pts) - 1) % 3 == 0:
                # long wire: follow Graphviz's route around the cards in between,
                # but start and end on our ports with flat (horizontal) tangents
                pts[0], pts[-1] = p0, p3
                pts[1] = (p0[0] + max(40.0, (pts[3][0] - p0[0]) * 0.55), p0[1])
                pts[-2] = (p3[0] - max(40.0, (p3[0] - pts[-4][0]) * 0.55), p3[1])
            else:
                dx = max(60.0, (p3[0] - p0[0]) * 0.5)
                pts = [p0, (p0[0] + dx, p0[1]), (p3[0] - dx, p3[1]), p3]
        elif t == h:                                   # self-loop under the card
            p0, p3 = (tx - 50, ty + half_h), (tx + 50, ty + half_h)
            pts = [p0, (tx - 90, ty + half_h + 90), (tx + 90, ty + half_h + 90), p3]
        else:                                          # loop / backward: swing under both cards
            drop = 70 + 0.18 * abs(hx - tx)
            p0, p3 = (tx, ty + half_h), (hx, hy + half_h)
            pts = [p0, (tx, ty + half_h + drop), (hx, hy + half_h + drop), p3]
        bottom = max(bottom, *(q[1] + 10 for q in pts))
        path = f"M{pts[0][0]:.1f},{pts[0][1]:.1f} " + " ".join(
            f"C{pts[k][0]:.1f},{pts[k][1]:.1f} {pts[k + 1][0]:.1f},{pts[k + 1][1]:.1f} {pts[k + 2][0]:.1f},{pts[k + 2][1]:.1f}"
            for k in range(1, len(pts) - 2, 3))
        a, b = ("loop", "loop") if d["cycle"] else (kind_of(t), kind_of(h))
        grads.append(f'<linearGradient id="w{i}" gradientUnits="userSpaceOnUse" x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" '
                     f'x2="{p3[0]:.1f}" y2="{p3[1]:.1f}"><stop offset="0" class="sc-{a}" stop-color="{KIND_HEX[a]}"/><stop offset="1" class="sc-{b}" stop-color="{KIND_HEX[b]}"/></linearGradient>')
        w = 2.5 + 6.5 * math.sqrt(d["flow"] / max_flow)
        ends = f'data-from="{html.escape(t)}" data-to="{html.escape(h)}"'
        glows.append(f'<path class="glow" {ends} d="{path}" fill="none" stroke-linecap="round" opacity=".45" stroke="url(#w{i})" stroke-width="{w * 2.6:.1f}"/>')
        tip = f"{pretty(t)} → {pretty(h)}: {fmt_rate(d['flow'])}" + (" (loop)" if d["cycle"] else "")
        cls = "edge loop" if d["cycle"] else f"edge from-{KIND_CLASS.get(ps.parts[t].kind, 'raw')}"
        # dot spacing scales with the wire so thick flows read as fuller belts
        gap = 10 + w * 1.4
        wires.append(f'<g class="{cls}" {ends} style="--gap:{gap:.1f}px"><title>{html.escape(tip)}</title>'
                     f'<path class="wire" d="{path}" fill="none" stroke-linecap="round" stroke="url(#w{i})" stroke-width="{w:.1f}"/>'
                     f'<path class="pulse" d="{path}" fill="none" stroke="#fff" stroke-linecap="round" opacity="0" stroke-width="{max(1.6, w * 0.38):.1f}" '
                     f'stroke-dasharray="0 {gap:.1f}"/></g>')
        sockets.append(f'<circle class="socket sc-{b}" {ends} fill="{KIND_HEX[b]}" cx="{p3[0]:.1f}" cy="{p3[1]:.1f}" r="{w / 2 + 1.5:.1f}"/>')
        segs = (len(pts) - 1) // 3
        if segs % 2 == 0:                      # even: the joint in the middle
            mx, my = pts[3 * segs // 2]
        else:
            k = 3 * (segs // 2)
            mx, my = _bezier_mid(*pts[k:k + 4])
        label = fmt_rate(d["flow"])
        lw = 20 + 8.2 * len(label)
        pills.append(f'<g class="pill" {ends}><rect x="{mx - lw / 2:.1f}" y="{my - 13:.1f}" width="{lw:.1f}" height="26" rx="13"/>'
                     f'<text x="{mx:.1f}" y="{my + 4.5:.1f}" text-anchor="middle">{label}</text></g>')
    height = max(height, bottom + 20)

    cards, shadows = [], []
    for name, (cx, cy) in nodes.items():
        p = ps.parts[name]
        nd = fg.nodes[name]
        kind = KIND_CLASS.get(p.kind, "raw")
        x, y = cx - half_w, cy - half_h
        top = name == ps.top
        how = ""
        if p.op is not None and nd.get("machines") is not None:
            how = f"{fmt_count(nd['machines'])} × {pretty(p.op.machine)}"
        elif p.kind == "locked":
            how = "needs research"
        elif p.kind == "raw":
            how = "outside supply" if name in external else "raw input"
        inputs = ", ".join(f"{pretty(c)} {fmt_rate(fg[c][name]['flow'])}" for c in fg.predecessors(name))
        users = ", ".join(pretty(u) for u in fg.successors(name))
        info = {"name": pretty(name), "kind": p.kind, "rate": fmt_rate(nd["rate"]), "level": p.llc,
                "how": (f"{p.op.recipe or p.op.resource} in {pretty(p.op.machine)}" if p.op else ""),
                "per": (f"{p.op.rate_per_machine:.3g}/s per machine" if p.op else ""),
                "machines": how, "inputs": inputs, "users": users,
                "byproducts": ", ".join(f"{pretty(b)} {fmt_rate(nd['rate'] * per)}" for b, per in p.op.byproducts) if p.op else ""}
        eyebrow = ("output" if top else KIND_LABEL[kind]).upper() + f" · L{p.llc}"
        shadows.append(f'<rect x="{x + 4:.1f}" y="{y + 10:.1f}" width="{CARD_W - 8}" height="{CARD_H}" rx="18"/>')
        tx = x + 94
        cards.append(
            f'<g class="node {kind}{" top" if top else ""}" data-id="{html.escape(name)}" '
            f"data-info='{html.escape(json.dumps(info), quote=True)}'><g class=\"lift\">"
            f'<rect class="card" x="{x:.1f}" y="{y:.1f}" width="{CARD_W}" height="{CARD_H}" rx="18"/>'
            f'<rect class="tint" x="{x:.1f}" y="{y:.1f}" width="{CARD_W}" height="{CARD_H}" rx="18" fill="url(#tint-{"top" if top else kind})"/>'
            f'<rect class="tile" x="{x + 18:.1f}" y="{y + 22:.1f}" width="60" height="60" rx="13"/>'
            + icon_svg(name, x + 24, y + 28, 48, used)
            + f'<circle class="dot" cx="{tx + 3:.1f}" cy="{y + 27:.1f}" r="3.2"/>'
            f'<text class="eyebrow" x="{tx + 12:.1f}" y="{y + 31:.1f}">{html.escape(eyebrow)}</text>'
            f'<text class="name{" long" if len(pretty(name)) > 17 else ""}" x="{tx:.1f}" y="{y + 60:.1f}">{html.escape(_trim(pretty(name), 24))}</text>'
            f'<text class="meta" x="{tx:.1f}" y="{y + 84:.1f}"><tspan class="rate">{fmt_rate(nd["rate"])}</tspan>'
            + (f'<tspan class="how" dx="8">{html.escape(_trim(how, 21))}</tspan>' if how else "")
            + "</text></g></g>")

    out = [f'<svg id="graph" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" '
           f'data-w="{width:.0f}" data-h="{height:.0f}" role="img" '
           f'aria-label="Flow graph for {html.escape(pretty(ps.top))}">',
           "<defs>" + "".join(grads)
           + "".join(f'<linearGradient id="tint-{k}" x1="0" y1="0" x2="1" y2="1">'
                     f'<stop offset="0" class="sc-{k}" stop-color="{KIND_HEX[k]}" stop-opacity=".22"/><stop offset=".55" class="sc-{k}" stop-color="{KIND_HEX[k]}" stop-opacity="0"/></linearGradient>'
                     for k in ("made", "mined", "raw", "locked", "top"))
           + f'<filter id="blur" filterUnits="userSpaceOnUse" x="-100" y="-100" width="{width + 200:.0f}" height="{height + 200:.0f}">'
             '<feGaussianBlur stdDeviation="7"/></filter>'
           + f'<filter id="soft" filterUnits="userSpaceOnUse" x="-100" y="-100" width="{width + 200:.0f}" height="{height + 200:.0f}">'
             '<feGaussianBlur stdDeviation="12"/></filter>'
           + "</defs>",
           '<g class="layer-shadows" filter="url(#soft)">' + "".join(shadows) + "</g>",
           '<g class="layer-glow" filter="url(#blur)">' + "".join(glows) + "</g>",
           '<g class="layer-edges">' + "".join(wires) + "".join(sockets) + "</g>",
           '<g class="layer-nodes">' + "".join(cards) + "</g>",
           '<g class="layer-pills">' + "".join(pills) + "</g>",
           f"<defs>{icon_defs(used)}</defs></svg>"]
    return "\n".join(out)


# ───── page ─────

PAGE_HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
/* Design tokens follow DESIGN.md (Linear, via awesome-design-md) plus its "Node space" section:
   near-black canvas, surface ladder, hairlines; the graph is the one place that glows. */
:root {{
  color-scheme: dark;
  --canvas:#08080b; --s1:#0f1013; --s2:#15161b; --s3:#1a1b21; --s4:#202128;
  --hairline:#23252a; --hairline-strong:#34343a; --hairline-3:#3e3e44;
  --ink:#f7f8f8; --ink-muted:#d0d6e0; --ink-subtle:#8a8f98; --ink-3:#62666d;
  --primary:#5e6ad2; --primary-hover:#828fff; --primary-focus:#5e69d1;
  /* kinds of part: the flow runs teal (mined) → violet (made) → lavender (output) */
  --made:#8b7cf6; --mined:#2dd4bf; --raw:#8a8f98; --locked:#f2994a; --loop:#eb5757; --top:#a5b4fc;
  /* names used by liveview.py */
  --bg:var(--canvas); --panel:var(--s1); --card:var(--s2); --tile:var(--s4); --border:var(--hairline);
  --fg:var(--ink); --muted:var(--ink-subtle); --accent:var(--primary); --shadow:none;
  --font:"Inter", "SF Pro Display", -apple-system, system-ui, "Segoe UI", Roboto, sans-serif;
  --mono:"JetBrains Mono", "SF Mono", ui-monospace, Menlo, monospace;
}}
/* everything is sized in rem, and rem follows the window: 14px on a laptop, ~19px at 2560 wide, 22px max */
html {{ font-size:clamp(14px, 0.42vw + 8px, 22px); height:100%; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; min-height:100%; height:100vh; display:flex; flex-direction:column; overflow:hidden;
  background:var(--canvas); color:var(--ink); font:400 1rem/1.5 var(--font); -webkit-font-smoothing:antialiased; }}
#app {{ flex:1; min-height:0; display:flex; flex-direction:column; }}
:focus-visible {{ outline:2px solid color-mix(in srgb, var(--primary-focus) 50%, transparent); outline-offset:2px; }}
header {{ flex:none; display:flex; flex-wrap:wrap; align-items:center; gap:1rem 2rem; padding:1.25rem 1.5rem 1rem; }}
.title {{ display:flex; align-items:center; gap:1rem; }}
.title .ico {{ border-radius:.9rem; background:var(--s2); border:1px solid var(--hairline); padding:.4rem; width:3.6rem; height:3.6rem; }}
h1 {{ margin:0; font-size:2rem; font-weight:600; line-height:1.15; letter-spacing:-0.04em; }}
.subtitle {{ color:var(--ink-subtle); font-size:.93rem; margin-top:.15rem; }}
.stats {{ display:flex; flex-wrap:wrap; gap:.5rem; margin-left:auto; }}
.stat {{ background:var(--s1); border:1px solid var(--hairline); border-radius:.85rem; padding:.6rem 1.1rem; min-width:7rem;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.04); }}
.stat b {{ display:block; font-size:1.45rem; font-weight:600; letter-spacing:-0.02em; font-variant-numeric:tabular-nums; }}
.stat span {{ color:var(--ink-subtle); font-size:.8rem; font-weight:500; letter-spacing:.08em; text-transform:uppercase; }}
/* the window is the page: panels left, the node space takes all the rest */
main {{ flex:1; min-height:0; display:grid; grid-template-columns:clamp(18rem, 19vw, 26rem) minmax(0,1fr); grid-template-areas:"side graph";
  gap:1rem; padding:0 1.5rem 1.5rem; }}
aside {{ grid-area:side; display:flex; flex-direction:column; gap:.85rem; min-width:0; min-height:0; overflow:auto; scrollbar-width:thin; }}
.canvas {{ grid-area:graph; position:relative; min-height:0; border:1px solid var(--hairline); border-radius:1.25rem; overflow:hidden;
  background:
    radial-gradient(ellipse 60% 50% at 85% 15%, color-mix(in srgb, var(--made) 9%, transparent), transparent 70%),
    radial-gradient(ellipse 50% 50% at 10% 90%, color-mix(in srgb, var(--mined) 6%, transparent), transparent 70%),
    linear-gradient(rgba(255,255,255,.028) 1px, transparent 1px) 0 0/48px 48px,
    linear-gradient(90deg, rgba(255,255,255,.028) 1px, transparent 1px) 0 0/48px 48px,
    var(--s1);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.05); }}
@media (max-width: 1024px) {{
  body {{ height:auto; overflow:auto; }}
  main {{ grid-template-columns:1fr; grid-template-areas:"graph" "side"; padding:0 1rem 1rem; }}
  .canvas {{ height:70vh; }} aside {{ overflow:visible; }} header {{ padding:1rem; }} .stats {{ margin-left:0; }} }}
#graph {{ width:100%; height:100%; cursor:grab; user-select:none; display:block; }}
#graph.dragging {{ cursor:grabbing; }}
.controls {{ position:absolute; right:.85rem; top:.85rem; display:flex; gap:.25rem; padding:.25rem; background:color-mix(in srgb, var(--s3) 85%, transparent);
  border:1px solid var(--hairline); border-radius:.85rem; backdrop-filter:blur(8px); }}
.controls button {{ font:500 1rem/1.2 var(--font); min-width:2.6rem; height:2.3rem; padding:0 .85rem; border-radius:.6rem; border:1px solid transparent;
  background:transparent; color:var(--ink-muted); cursor:pointer; transition:background .12s, color .12s; }}
.controls button:hover {{ background:var(--s4); color:var(--ink); border-color:var(--hairline-strong); }}
.controls button[aria-pressed="true"] {{ background:var(--primary); color:#fff; }}
.controls button[aria-pressed="true"]:hover {{ background:var(--primary-hover); border-color:transparent; }}
.legend {{ position:absolute; left:.85rem; bottom:.85rem; display:flex; flex-wrap:wrap; gap:.3rem 1rem; background:color-mix(in srgb, var(--s3) 85%, transparent);
  border:1px solid var(--hairline); border-radius:9999px; padding:.4rem 1rem; font-size:.85rem; color:var(--ink-subtle); backdrop-filter:blur(8px); }}
.legend i {{ display:inline-block; width:.55rem; height:.55rem; border-radius:50%; margin-right:.4rem; box-shadow:0 0 8px currentColor; }}
.box {{ background:var(--s1); border:1px solid var(--hairline); border-radius:.9rem; padding:1.1rem; box-shadow:inset 0 1px 0 rgba(255,255,255,.04); }}
.box h2 {{ margin:0 0 .7rem; font-size:.8rem; font-weight:600; letter-spacing:.1em; text-transform:uppercase; color:var(--ink-subtle); }}
.box p {{ color:var(--ink-muted); margin:0 0 .6rem; }}
.box code {{ font:.93rem var(--mono); background:var(--s3); border:1px solid var(--hairline); border-radius:.4rem; padding:.05rem .4rem; }}
.row {{ display:grid; grid-template-columns:1.6rem 1fr auto; gap:.6rem; align-items:center; padding:.4rem 0; border-bottom:1px solid var(--hairline); }}
.row:last-child {{ border-bottom:0; }}
.row .ico {{ width:1.5rem; height:1.5rem; }}
.row span:nth-child(2) {{ color:var(--ink-muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
.row .v {{ font:500 .93rem var(--mono); color:var(--ink); }}
.bar {{ grid-column:2 / 4; height:3px; border-radius:2px; background:var(--s4); overflow:hidden; margin:-.15rem 0 .15rem; }}
.bar i {{ display:block; height:100%; background:linear-gradient(90deg, var(--mined), var(--made)); border-radius:2px; }}
.ico {{ display:inline-block; flex:none; }}
.ico.mono {{ background:var(--s4); border-radius:.4rem; }}
.ratio {{ font-size:.93rem; color:var(--ink-subtle); }} .ratio b {{ color:var(--ink); font-weight:600; }}
/* ── node space ── */
svg text {{ font-family:var(--font); }}
.sc-made {{ stop-color:var(--made); }} .sc-mined {{ stop-color:var(--mined); }} .sc-raw {{ stop-color:var(--raw); }}
.sc-locked {{ stop-color:var(--locked); }} .sc-loop {{ stop-color:var(--loop); }} .sc-top {{ stop-color:var(--top); }}
circle.sc-made {{ fill:var(--made); }} circle.sc-mined {{ fill:var(--mined); }} circle.sc-raw {{ fill:var(--raw); }}
circle.sc-locked {{ fill:var(--locked); }} circle.sc-loop {{ fill:var(--loop); }} circle.sc-top {{ fill:var(--top); }}
.layer-shadows rect {{ fill:#000; opacity:.55; }}
.card {{ fill:var(--s2); stroke:rgba(255,255,255,.07); stroke-width:1.2; }}
.tint {{ pointer-events:none; }}
.tile {{ fill:rgba(255,255,255,.04); stroke:rgba(255,255,255,.08); }}
.node .eyebrow {{ font-size:12.5px; font-weight:600; letter-spacing:.14em; fill:var(--ink-subtle); }}
.node .name {{ font-size:22px; font-weight:600; letter-spacing:-.02em; fill:var(--ink); }}
.node .name.long {{ font-size:18px; }}
.node .meta {{ font-size:15px; fill:var(--ink-subtle); }}
.node .rate {{ font-family:var(--mono); font-weight:600; fill:var(--ink-muted); }}
.node.made .dot {{ fill:var(--made); }} .node.mined .dot {{ fill:var(--mined); }} .node.raw .dot {{ fill:var(--raw); }}
.node.locked .dot {{ fill:var(--locked); }} .node.top .dot {{ fill:var(--top); }}
.node.made .tile {{ stroke:color-mix(in srgb, var(--made) 30%, transparent); }}
.node.mined .tile {{ stroke:color-mix(in srgb, var(--mined) 30%, transparent); }}
.node.locked .card {{ stroke:color-mix(in srgb, var(--locked) 45%, transparent); stroke-dasharray:6 5; }}
.node.top .card {{ stroke:color-mix(in srgb, var(--top) 55%, transparent); stroke-width:1.5; }}
.node.top .rate {{ fill:var(--top); }}
.node .lift {{ transition:transform .25s cubic-bezier(.2,.8,.2,1); transform-box:fill-box; }}
.node:hover .lift {{ transform:translateY(-3px); }}
.node:hover .card, .node.on .card {{ stroke:rgba(255,255,255,.22); }}
.node.top:hover .card {{ stroke:var(--top); }}
.mono rect {{ fill:var(--s4); }} .mono text {{ font-size:14px; font-weight:600; fill:var(--ink-subtle); }}
/* wires: gradient core + blurred glow underneath + light dots travelling along */
.wire {{ fill:none; stroke-linecap:round; opacity:.9; }}
.edge.loop .wire {{ stroke-dasharray:10 8; }}
.glow {{ fill:none; stroke-linecap:round; opacity:.45; transition:opacity .3s; }}
.layer-glow {{ transition:opacity .3s; }}
.canvas:hover .glow {{ opacity:.75; }}
.socket {{ opacity:.95; }}
.pulse {{ fill:none; stroke:#fff; stroke-linecap:round; opacity:0; }}
.animate .edge:not(.loop) .pulse {{ opacity:.75; animation:flow 1.4s linear infinite; }}
.animate .edge.on .pulse {{ animation-duration:.7s; opacity:1; }}
@keyframes flow {{ from {{ stroke-dashoffset:var(--gap); }} to {{ stroke-dashoffset:0; }} }}
.animate .glow {{ animation:breathe 3.2s ease-in-out infinite; }}
@keyframes breathe {{ 50% {{ stroke-opacity:.6; }} }}
@media (prefers-reduced-motion: reduce) {{ .animate .edge .pulse, .animate .glow {{ animation:none; }} .node .lift {{ transition:none; }} }}
.pill rect {{ fill:rgba(10,10,14,.88); stroke:rgba(255,255,255,.1); }}
.pill text {{ font:600 13.5px var(--mono); letter-spacing:.04em; fill:var(--ink-muted); }}
.node, .edge, .pill, .socket {{ transition:opacity .2s; }}
.focus .node, .focus .edge, .focus .pill, .focus .socket {{ opacity:.12; }}
.focus .glow {{ opacity:.04; }}
.focus .node.on, .focus .edge.on, .focus .pill.on, .focus .socket.on {{ opacity:1; }}
.focus .glow.on {{ opacity:1; }}
#tip {{ position:fixed; pointer-events:none; max-width:24rem; background:color-mix(in srgb, var(--s3) 94%, transparent); border:1px solid var(--hairline-strong);
  border-radius:.9rem; padding:.85rem 1rem; font-size:.9rem; color:var(--ink-muted); opacity:0; transition:opacity .12s; z-index:9;
  backdrop-filter:blur(10px); box-shadow:0 12px 40px rgba(0,0,0,.5), inset 0 1px 0 rgba(255,255,255,.05); }}
#tip.show {{ opacity:1; }} #tip h3 {{ margin:0 0 .4rem; font-size:1.05rem; font-weight:600; letter-spacing:-0.01em; color:var(--ink); }}
#tip .k {{ color:var(--ink-3); display:inline-block; min-width:5.5rem; }}
#tip div {{ margin-top:.2rem; }}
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
  const fit = () => {{ const pad = 56, r = canvas.clientWidth / canvas.clientHeight;
    let w = Math.max(W + pad * 2, canvas.clientWidth / 1.6), h = Math.max(H + pad * 2, canvas.clientHeight / 1.6);
    if (w / h < r) w = h * r; else h = w / r;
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
  const edges = [...svg.querySelectorAll('.edge, .glow, .socket, .pill')];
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
    planet = ps.meta.get("planet")
    on = f"On {html.escape(str(planet).capitalize())} · " if planet else ""
    subtitle = (f"{on}{'Using your research' if ps.use_research else 'Ignoring research'} · "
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
