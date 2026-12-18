#!/usr/bin/env python3
"""Generic allowlisted static server CLI for Host Agent Dashboard."""

import argparse
from dataclasses import dataclass
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tomllib
from typing import Any, Dict, Optional

STATIC_DIR = Path(__file__).resolve().parent
STATIC_ALLOWED_FILES = frozenset({
    "/",
    "/index.html",
    "/css/tokens.css",
    "/css/base.css",
    "/css/components.css",
    "/css/views.css",
    "/js/app.js",
    "/js/core/api.js",
    "/js/core/adapt.js",
    "/js/core/aggregate.js",
    "/js/core/dom.js",
    "/js/core/format.js",
    "/js/core/gaps.js",
    "/js/core/history.js",
    "/js/core/observations.js",
    "/js/core/router.js",
    "/js/core/status.js",
    "/js/core/store.js",
    "/js/core/visibility.js",
    "/js/ui/charts.js",
    "/js/ui/components.js",
    "/js/ui/icons.js",
    "/js/views/overview.js",
    "/js/views/hosts.js",
    "/js/views/notifications.js",
    "/js/views/dcg.js",
    "/js/views/host-collection.js",
    "/js/views/host/index.js",
    "/js/views/host/overview.js",
    "/js/views/host/compute.js",
    "/js/views/host/storage.js",
    "/js/views/host/network.js",
    "/js/views/host/services.js",
    "/js/views/host/roles.js",
    "/js/views/host/smart-dialog.js",
})
ALLOWED_PATHS = STATIC_ALLOWED_FILES | frozenset({"/nodes.json", "/dashboard-config.json"})

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_TITLE = "Host Agent Dashboard"
DEFAULT_MUTATION_HEADER = "X-Host-Agent-Request"


class ConfigError(ValueError):
    """Invalid or missing Dashboard configuration."""


def normalize_node(node: Dict[str, Any]) -> Dict[str, Any]:
    """Map TOML-friendly snake_case node fields to the frontend's camelCase names."""
    normalized = dict(node)
    if "base_url" in normalized:
        normalized.setdefault("baseUrl", normalized.pop("base_url"))
    if "dcg_enabled" in normalized:
        normalized.setdefault("dcgEnabled", normalized.pop("dcg_enabled"))
    return normalized


def _load_toml_config(path: Path) -> Dict[str, Any]:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"failed to load config {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config must be a TOML table: {path}")
    return raw


class DashboardStaticHandler(SimpleHTTPRequestHandler):
    """Serve only allowlisted static assets, nodes.json, and runtime UI config."""

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".html": "text/html; charset=utf-8",
    }

    def __init__(
        self,
        *args,
        nodes_file: Optional[Path],
        config_nodes_file: Optional[Path],
        ui_config_bytes: bytes,
        **kwargs,
    ):
        self._nodes_file = nodes_file
        self._config_nodes_file = config_nodes_file
        self._ui_config_bytes = ui_config_bytes
        super().__init__(*args, **kwargs)

    def _serve_bytes(self, payload: bytes, content_type: str, head_only: bool = False) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if not head_only:
            self.wfile.write(payload)

    def _load_nodes_payload(self) -> bytes:
        if self._nodes_file is not None:
            return self._nodes_file.read_bytes()
        if self._config_nodes_file is not None:
            raw = tomllib.loads(self._config_nodes_file.read_text(encoding="utf-8"))
            dashboard = raw.get("dashboard")
            dashboard = dashboard if isinstance(dashboard, dict) else {}
            nodes = dashboard.get("nodes")
            if nodes is None:
                nodes = raw.get("nodes")
            if not isinstance(nodes, list):
                nodes = []
            normalized = [normalize_node(node) for node in nodes if isinstance(node, dict)]
            return json.dumps({"nodes": normalized}, ensure_ascii=False).encode("utf-8")
        raise OSError("nodes source is not configured")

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
                data = self._load_nodes_payload()
            except OSError:
                self.send_error(404, "nodes.json not found")
                return
            except Exception as exc:
                self.send_error(500, f"Failed to load nodes.json: {exc}")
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


@dataclass(frozen=True)
class DashboardSettings:
    bind: str
    port: int
    title: str
    mutation_header: str
    nodes_file: Optional[Path]
    config_nodes_file: Optional[Path]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Decentralized Host Agent Dashboard static server")
    parser.add_argument(
        "--config",
        default=None,
        help=(
            "Path to config.toml (default: HOST_AGENT_DASHBOARD_CONFIG, "
            "HOST_AGENT_CONFIG, then ./config.toml)"
        ),
    )
    parser.add_argument(
        "--nodes",
        default=None,
        help="Path to declarative nodes.json (or set HOST_AGENT_NODES_FILE)",
    )
    parser.add_argument("--bind", default=None, help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Listen port (default: 8765)")
    parser.add_argument("--title", default=None, help="Dashboard page title")
    parser.add_argument(
        "--mutation-header",
        default=None,
        help="Custom CSRF protection header for write requests",
    )
    return parser


def _resolve_config_path(cli_value: Optional[str], env) -> Optional[Path]:
    explicit = False
    if cli_value:
        config_path = Path(cli_value).expanduser()
        explicit = True
    else:
        config_path = None
        for env_name in ("HOST_AGENT_DASHBOARD_CONFIG", "HOST_AGENT_CONFIG"):
            value = env.get(env_name)
            if not value:
                continue
            candidate = Path(value).expanduser()
            # HOST_AGENT_CONFIG is shared with the agent and may point to a
            # JSON file; only a TOML config is a valid Dashboard fallback.
            if env_name == "HOST_AGENT_CONFIG" and candidate.suffix.lower() != ".toml":
                continue
            config_path = candidate
            explicit = True
            break
        if config_path is None:
            candidate = Path("config.toml")
            if candidate.is_file():
                config_path = candidate

    if config_path is None:
        return None
    if not config_path.is_file():
        if explicit:
            raise ConfigError(f"config file does not exist: {config_path}")
        return None
    return config_path.resolve()


def resolve_settings(args: argparse.Namespace, env=None) -> DashboardSettings:
    """Resolve settings with CLI > environment > config.toml > defaults precedence."""
    env = os.environ if env is None else env
    config_path = _resolve_config_path(getattr(args, "config", None), env)
    raw = _load_toml_config(config_path) if config_path is not None else {}
    dashboard = raw.get("dashboard")
    dashboard = dashboard if isinstance(dashboard, dict) else {}

    def choose(cli_value, env_name: str, cfg_key: str, default):
        if cli_value is not None:
            return cli_value
        env_value = env.get(env_name)
        if env_value is not None and env_value != "":
            return env_value
        cfg_value = dashboard.get(cfg_key)
        if cfg_value is not None:
            return cfg_value
        return default

    bind = str(choose(getattr(args, "bind", None), "HOST_AGENT_DASHBOARD_BIND", "bind", DEFAULT_BIND))
    port_raw = choose(getattr(args, "port", None), "HOST_AGENT_DASHBOARD_PORT", "port", DEFAULT_PORT)
    try:
        port = int(port_raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"invalid dashboard port: {port_raw!r}") from exc
    if port < 0 or port > 65535:
        raise ConfigError(f"dashboard port out of range: {port}")
    title = str(choose(getattr(args, "title", None), "HOST_AGENT_DASHBOARD_TITLE", "title", DEFAULT_TITLE))
    mutation_header = str(
        choose(
            getattr(args, "mutation_header", None),
            "HOST_AGENT_DASHBOARD_MUTATION_HEADER",
            "mutation_header",
            DEFAULT_MUTATION_HEADER,
        )
    )

    nodes_file: Optional[Path]
    config_nodes_file: Optional[Path] = None
    cli_nodes = getattr(args, "nodes", None)
    env_nodes = env.get("HOST_AGENT_NODES_FILE")
    cfg_nodes_file = dashboard.get("nodes_file")
    if cli_nodes:
        nodes_file = Path(cli_nodes).expanduser().resolve()
    elif env_nodes:
        nodes_file = Path(env_nodes).expanduser().resolve()
    elif isinstance(cfg_nodes_file, str) and cfg_nodes_file.strip():
        candidate = Path(cfg_nodes_file).expanduser()
        if not candidate.is_absolute():
            if config_path is None:
                raise ConfigError(f"[dashboard].nodes_file requires a config file: {cfg_nodes_file}")
            candidate = config_path.parent / candidate
        nodes_file = candidate.resolve()
    else:
        nodes_file = None
        nodes = dashboard.get("nodes")
        if nodes is None:
            nodes = raw.get("nodes")
        if isinstance(nodes, list):
            if config_path is None:
                raise ConfigError("inline nodes require a config file")
            config_nodes_file = config_path
        else:
            raise ConfigError(
                "--nodes <path/to/nodes.json> (or HOST_AGENT_NODES_FILE) is required, "
                "or configure [dashboard].nodes_file / [[dashboard.nodes]] in config.toml"
            )

    if nodes_file is not None and not nodes_file.is_file():
        raise ConfigError(f"nodes file does not exist: {nodes_file}")

    return DashboardSettings(
        bind=bind,
        port=port,
        title=title,
        mutation_header=mutation_header,
        nodes_file=nodes_file,
        config_nodes_file=config_nodes_file,
    )


def build_handler(settings: DashboardSettings):
    ui_cfg = build_ui_config(settings.title, settings.mutation_header)
    return partial(
        DashboardStaticHandler,
        directory=str(STATIC_DIR),
        nodes_file=settings.nodes_file,
        config_nodes_file=settings.config_nodes_file,
        ui_config_bytes=ui_cfg,
    )


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = resolve_settings(args)
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    handler = build_handler(settings)
    server = ThreadingHTTPServer((settings.bind, settings.port), handler)
    nodes_desc = (
        str(settings.nodes_file)
        if settings.nodes_file is not None
        else f"inline config {settings.config_nodes_file}"
    )
    print(f"Host Agent Dashboard listening on http://{settings.bind}:{settings.port}/ (nodes: {nodes_desc})")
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
