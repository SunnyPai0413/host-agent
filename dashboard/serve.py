#!/usr/bin/env python3
"""Generic allowlisted static server CLI for Host Agent Dashboard."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys

STATIC_DIR = Path(__file__).resolve().parent
STATIC_ALLOWED_FILES = frozenset({
    "/",
    "/index.html",
    "/style.css",
    "/app.js",
    "/js/api.js",
    "/js/aggregator.js",
    "/js/charts.js",
    "/js/views/overview.js",
    "/js/views/host-detail.js",
    "/js/views/dcg.js",
})
ALLOWED_PATHS = STATIC_ALLOWED_FILES | frozenset({"/nodes.json", "/dashboard-config.json"})


class DashboardStaticHandler(SimpleHTTPRequestHandler):
    """Serve only allowlisted static assets, an externally provided nodes.json, and runtime UI config."""

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".html": "text/html; charset=utf-8",
    }

    def __init__(self, *args, nodes_file: Path, ui_config_bytes: bytes, **kwargs):
        self._nodes_file = nodes_file
        self._ui_config_bytes = ui_config_bytes
        super().__init__(*args, **kwargs)

    def _serve_bytes(self, payload: bytes, content_type: str, head_only: bool = False) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if not head_only:
            self.wfile.write(payload)

    def _handle_request(self, head_only: bool) -> None:
        path = self.path.split("?", 1)[0]
        if path not in ALLOWED_PATHS:
            self.send_error(404, "Not Found")
            return
        if path == "/dashboard-config.json":
            self._serve_bytes(self._ui_config_bytes, "application/json; charset=utf-8", head_only=head_only)
            return
        if path == "/nodes.json":
            try:
                data = self._nodes_file.read_bytes()
            except OSError:
                self.send_error(404, "nodes.json not found")
                return
            self._serve_bytes(data, "application/json; charset=utf-8", head_only=head_only)
            return
        if path == "/":
            self.path = "/index.html"
        if head_only:
            super().do_HEAD()
        else:
            super().do_GET()

    def do_GET(self):
        self._handle_request(head_only=False)

    def do_HEAD(self):
        self._handle_request(head_only=True)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def build_ui_config(title: str, mutation_header: str) -> bytes:
    return json.dumps(
        {"title": title, "mutationHeader": mutation_header},
        ensure_ascii=False,
    ).encode("utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Decentralized Host Agent Dashboard static server")
    parser.add_argument(
        "--nodes",
        default=os.environ.get("HOST_AGENT_NODES_FILE"),
        help="Path to declarative nodes.json (or set HOST_AGENT_NODES_FILE)",
    )
    parser.add_argument("--bind", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Listen port (default: 8765)")
    parser.add_argument("--title", default="Host Agent Dashboard", help="Dashboard page title")
    parser.add_argument(
        "--mutation-header",
        default="X-Host-Agent-Request",
        help="Custom CSRF protection header for write requests",
    )
    args = parser.parse_args(argv)

    if not args.nodes:
        print("Error: --nodes <path/to/nodes.json> (or HOST_AGENT_NODES_FILE) is required.", file=sys.stderr)
        return 2

    nodes_path = Path(args.nodes).resolve()
    if not nodes_path.is_file():
        print(f"Error: nodes file does not exist: {nodes_path}", file=sys.stderr)
        return 2

    ui_cfg = build_ui_config(args.title, args.mutation_header)
    handler = partial(
        DashboardStaticHandler,
        directory=str(STATIC_DIR),
        nodes_file=nodes_path,
        ui_config_bytes=ui_cfg,
    )
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    print(f"Host Agent Dashboard listening on http://{args.bind}:{args.port}/ (nodes: {nodes_path})")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard server stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
