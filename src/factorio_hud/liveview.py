"""Live web view: the flow graph that updates whenever you send an item from the HUD.

    python -m factorio_hud.liveview            # http://127.0.0.1:8765, opens your browser
    python -m factorio_hud.liveview --port 9000 --dir /path/to/script-output/factorio-hud --no-open

In game, press **Send to web** in the panel's title bar (sends what the panel shows) or
Ctrl+Shift+W over a machine (sends that machine). The mod writes
``script-output/factorio-hud/live.json``; this server watches it, re-renders the
graph (factorio_hud.flowgraph) and pushes it to every open page over Server-Sent
Events, so the page swaps in the new graph without reloading.

The game can only write files (mods have no network access without launch flags),
so the file is the channel. Standard library only; binds to localhost.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bom import EXPORT_DIR, ProductStructure, _as_dict
from .flowgraph import PAGE, render_app

# Changes whenever the page's CSS/JS changes, so an open page knows to reload instead of
# dropping a new graph into an old stylesheet.
STYLE = hashlib.sha1(PAGE.encode("utf-8")).hexdigest()[:12]

LIVE_FILE = "live.json"
POLL_SECONDS = 0.4

WAITING = """<header><div class="title"><div><h1>Waiting for the HUD…</h1>
<div class="subtitle">Watching {path}</div></div></div></header>
<main><section class="box" style="grid-column:1/-1">
<h2>Send something from the game</h2>
<p>Open the Factorio HUD panel and press <b>Send to web</b> in its title bar to send what the panel shows,
or hover a machine and press <b>Ctrl+Shift+W</b>. This page updates on its own.</p>
<p class="subtitle">You can also type <code>/fhud-bom electronic-circuit 15</code>; that writes a file but doesn't update this page.</p>
</section></main>"""

LIVE_HEAD = """<style>
#live { position:fixed; right:16px; bottom:14px; z-index:8; display:flex; align-items:center; gap:8px; font-size:12px;
  background:var(--panel); border:1px solid var(--border); border-radius:999px; padding:6px 12px; box-shadow:var(--shadow); color:var(--muted); }
#live i { width:8px; height:8px; border-radius:50%; background:var(--raw); }
#live.on i { background:var(--mined); box-shadow:0 0 0 0 var(--mined); animation:ping 1.6s ease-out infinite; }
#live.flash { border-color:var(--accent); }
@keyframes ping { 0% { box-shadow:0 0 0 0 color-mix(in srgb, var(--mined) 60%, transparent); } 100% { box-shadow:0 0 0 8px transparent; } }
@media (prefers-reduced-motion: reduce) { #live.on i { animation:none; } }
</style>"""

LIVE_BODY = '<div id="live" aria-live="polite"><i></i><span>connecting…</span></div>\n'

LIVE_SCRIPT = """<script>
(() => {
  const badge = document.getElementById('live'), text = badge.querySelector('span');
  let version = %VERSION%;
  const style = '%STYLE%';
  const stamp = () => new Date().toLocaleTimeString();
  const pull = async () => {
    const r = await fetch('/app', {cache: 'no-store'}); const d = await r.json();
    if (d.style !== style) { location.reload(); return; }   // server has a newer page design
    if (d.version === version) return;
    version = d.version;
    document.getElementById('app').innerHTML = d.html; document.title = d.title;
    window.fhudInit && window.fhudInit();
    text.textContent = 'Live · updated ' + stamp() + (d.label ? ' · ' + d.label : '');
    badge.classList.add('flash'); setTimeout(() => badge.classList.remove('flash'), 900);
  };
  const connect = () => {
    const es = new EventSource('/events');
    es.onopen = () => { badge.classList.add('on'); text.textContent = 'Live · waiting for the HUD'; pull(); };
    es.addEventListener('update', pull);
    es.onerror = () => { badge.classList.remove('on'); text.textContent = 'Reconnecting…'; };
  };
  connect();
})();
</script>"""


class LiveState:
    """Watches live.json and keeps the latest rendered app fragment."""

    def __init__(self, directory: Path):
        self.path = directory / LIVE_FILE
        self.version = 0
        self.title = "Factorio HUD · live"
        self.label = ""
        self.app = WAITING.format(path=html.escape(str(self.path)))
        self.error = ""
        self._mtime: float | None = None
        self._cond = threading.Condition()

    def poll(self) -> bool:
        """Re-render if the file changed. Returns True when a new version is ready."""
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return False
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._mtime:
            return False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            ps = ProductStructure.from_dict(data)
        except (json.JSONDecodeError, ValueError, KeyError, OSError):
            return False                     # half-written; try again next poll
        self._mtime = stamp
        rate = float(_as_dict(data.get("explosion")).get("demand", 1.0))
        title, app = render_app(ps, rate)
        sent = _as_dict(data.get("sent"))
        with self._cond:
            self.version += 1
            self.title, self.app = title, app
            self.label = f"{ps.top.replace('-', ' ')} @ {rate:g}/s" + (f" via {sent.get('source')}" if sent.get("source") else "")
            self._cond.notify_all()
        return True

    def wait(self, after: int, timeout: float) -> int:
        with self._cond:
            self._cond.wait_for(lambda: self.version != after, timeout=timeout)
            return self.version

    def page(self) -> str:
        return PAGE.format(title=html.escape(self.title), app=self.app, extra_head=LIVE_HEAD,
                           extra_body=LIVE_BODY, extra_script=LIVE_SCRIPT.replace("%VERSION%", str(self.version)).replace("%STYLE%", STYLE))


def make_handler(state: LiveState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):     # keep the terminal quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if self.path in ("/", "/index.html"):
                self._send(200, state.page().encode("utf-8"), "text/html; charset=utf-8")
            elif self.path == "/app":
                body = json.dumps({"version": state.version, "style": STYLE, "title": state.title,
                                   "label": state.label, "html": state.app})
                self._send(200, body.encode("utf-8"), "application/json")
            elif self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                seen = state.version
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        v = state.wait(seen, timeout=15)
                        if v != seen:
                            seen = v
                            self.wfile.write(f"event: update\ndata: {v}\n\n".encode())
                        else:
                            self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                self._send(404, b"not found", "text/plain")

    return Handler


def serve(directory: Path, port: int = 8765, open_browser: bool = True) -> tuple[ThreadingHTTPServer, LiveState]:
    """Start the watcher + server in background threads; returns them (port 0 = any free port)."""
    state = LiveState(directory)
    state.poll()

    def watch():
        while True:
            state.poll()
            time.sleep(POLL_SECONDS)

    threading.Thread(target=watch, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{server.server_address[1]}/")
    return server, state


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Live flow-graph page that follows what you send from the HUD")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dir", type=Path, default=EXPORT_DIR, help="script-output/factorio-hud folder to watch")
    ap.add_argument("--no-open", action="store_true", help="don't open a browser")
    args = ap.parse_args(argv)
    server, state = serve(args.dir, args.port, not args.no_open)
    print(f"Factorio HUD live view on http://127.0.0.1:{server.server_address[1]}/  (watching {state.path})")
    print("In game: Send to web in the HUD title bar, or Ctrl+Shift+W over a machine. Ctrl+C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
