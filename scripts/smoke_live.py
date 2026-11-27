#!/usr/bin/env python3
"""Game-free checks of the live web view (src/factorio_hud/liveview.py).

Starts the server on a free port against a temp folder, then plays the game's part:
writes live.json and checks the page, the /app fragment and the Server-Sent Events
stream update. Run: python scripts/smoke_live.py
"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from factorio_hud.liveview import serve  # noqa: E402

failures = 0


def check(cond: bool, label: str, detail: object = "") -> None:
    global failures
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else f"  -- {detail}"))
    if not cond:
        failures += 1


def export(top: str, rate: float, source: str = "HUD button") -> dict:
    """A minimal schema-1 export like the mod writes (top <- plate <- ore)."""
    op = lambda m, r: {"recipe": "r", "machine": m, "speed": 1, "productivity": 0, "cycle_time": 1,  # noqa: E731
                       "output_per_cycle": 1, "rate_per_machine": r, "byproducts": {}}
    return {
        "schema": 1, "top": top, "use_research": True, "depth": 2, "cycles": 0,
        "topo": [top, "iron-plate", "iron-ore"],
        "parts": [
            {"name": top, "type": "item", "kind": "manufactured", "llc": 0, "op": op("assembling-machine-2", 1.5),
             "children": [{"child": "iron-plate", "qty_per": 2, "cycle": False}]},
            {"name": "iron-plate", "type": "item", "kind": "manufactured", "llc": 1, "op": op("stone-furnace", 0.3125),
             "children": [{"child": "iron-ore", "qty_per": 1, "cycle": False}]},
            {"name": "iron-ore", "type": "item", "kind": "mined", "llc": 2,
             "op": {**op("electric-mining-drill", 0.5), "recipe": None, "resource": "iron-ore"}, "children": {}},
        ],
        "explosion": {"demand": rate},
        "sent": {"tick": 1, "source": source, "machine": "assembling-machine-2"},
    }


def get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.read().decode("utf-8")


with tempfile.TemporaryDirectory() as tmp:
    d = Path(tmp)
    server, state = serve(d, port=0, open_browser=False)
    base = f"http://127.0.0.1:{server.server_address[1]}"

    page = get(base + "/")
    check("Waiting for the HUD" in page and 'id="live"' in page and "EventSource" in page,
          "before anything is sent: waiting page with the live badge and SSE client")
    check("127.0.0.1" == server.server_address[0], "server only listens on localhost")
    style = json.loads(get(base + "/app"))["style"]
    check(f"const style = '{style}'" in page and "location.reload()" in page,
          "page knows the server's design version and reloads when it changes", style)

    # SSE listener: collect 'update' events in the background
    events: list[str] = []

    def listen():
        s = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10)
        s.sendall(b"GET /events HTTP/1.1\r\nHost: x\r\n\r\n")
        buf = b""
        try:
            while len(events) < 2:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n\n" in buf:
                    block, buf = buf.split(b"\n\n", 1)
                    if b"event: update" in block:
                        events.append(block.decode())
        except OSError:
            pass
        finally:
            s.close()

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    time.sleep(0.3)

    # the game sends red gears
    (d / "live.json").write_text(json.dumps(export("iron-gear-wheel", 1.5)), encoding="utf-8")
    deadline = time.time() + 5
    while not events and time.time() < deadline:
        time.sleep(0.05)
    check(len(events) == 1, "sending from the HUD pushes an SSE 'update' event", events)
    app = json.loads(get(base + "/app"))
    check(app["version"] == 1 and "Iron gear wheel" in app["html"] and app["title"] == "Flow: Iron gear wheel",
          "/app returns the new graph fragment", {k: app[k] for k in ("version", "title")})
    check("sent from assembling machine 2" in app["html"] and "HUD button" in app["label"],
          "the page says what was sent and from where", app["label"])
    check('class="node' in app["html"] and "<svg" in app["html"], "fragment contains the drawn graph")

    # a half-written file is ignored until it is complete
    (d / "live.json").write_text('{"schema": 1, "top": "x", "par', encoding="utf-8")
    time.sleep(1.0)
    check(json.loads(get(base + "/app"))["version"] == 1, "half-written live.json is ignored (no broken page)")

    # second send replaces it
    (d / "live.json").write_text(json.dumps(export("electronic-circuit", 15, "hotkey")), encoding="utf-8")
    deadline = time.time() + 5
    while len(events) < 2 and time.time() < deadline:
        time.sleep(0.05)
    app = json.loads(get(base + "/app"))
    check(len(events) == 2 and app["version"] == 2 and "Electronic circuit" in app["html"] and "hotkey" in app["label"],
          "a second send updates the page again", (len(events), app["version"], app["label"]))
    page = get(base + "/")
    check("Electronic circuit" in page and "Waiting" not in page, "a fresh page load shows the latest graph")
    server.shutdown()

print("ALL LIVE VIEW CHECKS PASSED" if failures == 0 else f"{failures} FAILURES")
sys.exit(1 if failures else 0)
