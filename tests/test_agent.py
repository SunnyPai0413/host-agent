#!/usr/bin/env python3
"""Unit tests for Host Agent access control, dual-stack socket, quiet audit logs, and optional DCG API."""

import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from unittest import mock
import urllib.request
import unittest

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
AGENT_SRC = Path(os.environ.get("HOST_AGENT_SRC", str(ROOT / "agent")))
DASHBOARD_SRC = Path(os.environ.get("DASHBOARD_SRC", str(ROOT / "dashboard")))
sys.path.insert(0, str(AGENT_SRC))

from host_agent.app import create_app
from host_agent.config import HostAgentConfig
from host_agent.main import build_uvicorn_config, create_listen_socket


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


serve_mod = load_module("dashboard_serve_config_test", DASHBOARD_SRC / "serve.py")

STUB_DCG_SCRIPT = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state = Path(os.environ["DCG_PENDING_EXCEPTIONS_PATH"]).parent
db_file = state / "stub_dcg.json"
if db_file.exists():
    db = json.loads(db_file.read_text())
else:
    db = {"pending": [], "allow_once": []}

args = sys.argv[1:]
if args[:2] == ["allow-once", "list"]:
    print(json.dumps({"pending": {"entries": db["pending"]}, "allow_once": {"entries": db["allow_once"]}}))
elif args[:1] == ["allow-once"] and "--hash" in args:
    h = args[args.index("--hash") + 1]
    match = next(e for e in db["pending"] if e["full_hash"] == h)
    db["pending"] = [e for e in db["pending"] if e["full_hash"] != h]
    db["allow_once"].append({
        "source_full_hash": h,
        "source_short_code": match["short_code"],
        "command": match["command"],
        "scope_kind": "cwd",
        "scope_path": match["cwd"],
        "reason": match["reason"],
        "created_at": match["created_at"],
        "expires_at": match["expires_at"],
        "single_use": True,
    })
    db_file.write_text(json.dumps(db))
    print(json.dumps({"single_use": True, "command": match["command"], "expires_at": match["expires_at"]}))
elif args[:2] == ["allow-once", "revoke"]:
    h = args[2]
    p_before = len(db["pending"])
    a_before = len(db["allow_once"])
    db["pending"] = [e for e in db["pending"] if e["full_hash"] != h]
    db["allow_once"] = [e for e in db["allow_once"] if e["source_full_hash"] != h]
    db_file.write_text(json.dumps(db))
    print(json.dumps({
        "pending": {"removed": p_before - len(db["pending"])},
        "allow_once": {"removed": a_before - len(db["allow_once"])},
    }))
else:
    sys.exit(2)
"""


class HostAgentCoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="test-ha-core-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.allowed_v4 = "10.10.0.5"
        self.allowed_v6 = "fd00::5"
        self.origin = "http://127.0.0.1:8765"

    def make_config(self, *, dcg_enabled: bool = False, dcg_bin: str = "dcg") -> HostAgentConfig:
        return HostAgentConfig.from_dict({
            "hostname": "node-01",
            "port": 8449,
            "tls": {"cert_file": str(self.root / "c.pem"), "key_file": str(self.root / "k.pem")},
            "access_control": {
                "allowed_ips": [self.allowed_v4, self.allowed_v6],
                "allowed_origins": [self.origin],
                "mutation_header": "X-Host-Agent-Request",
            },
            "dcg": {
                "enable": dcg_enabled,
                "bin": dcg_bin,
                "state_dir": str(self.root / "dcg-state"),
                "user": None,
            },
            "monitoring": {"enable": False},
        })

    def test_access_control_and_dualstack_socket(self):
        cfg = self.make_config(dcg_enabled=False)
        app = create_app(cfg, start_monitor_background=False)

        for peer in (self.allowed_v4, self.allowed_v6, f"::ffff:{self.allowed_v4}"):
            client = TestClient(app, client=(peer, 54321))
            r = client.get("/api/v1/health", headers={"Origin": self.origin})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["dcg_enabled"], False)
            self.assertEqual(r.json()["capabilities"], [])

        # 非白名单 IP 即使伪造代理头也拒绝
        evil = TestClient(app, client=("10.10.9.9", 54321))
        r = evil.get("/api/v1/health", headers={"Origin": self.origin, "X-Forwarded-For": self.allowed_v4})
        self.assertEqual(r.status_code, 403)

        # 未启用 DCG 时 /api/v1/dcg/queue 不注册（返回 404）
        client = TestClient(app, client=(self.allowed_v4, 54321))
        self.assertEqual(client.get("/api/v1/dcg/queue", headers={"Origin": self.origin}).status_code, 404)

        # 双栈 socket 与 Uvicorn 配置校验
        uv = build_uvicorn_config(app, cfg)
        self.assertFalse(uv.proxy_headers)
        self.assertFalse(uv.access_log)
        sock = create_listen_socket(0, "::")
        try:
            self.assertEqual(sock.family, socket.AF_INET6)
            self.assertEqual(sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY), 0)
        finally:
            sock.close()

    def test_optional_dcg_lifecycle_with_stub_cli(self):
        stub = self.root / "stub-dcg.py"
        stub.write_text(STUB_DCG_SCRIPT.replace("#!/usr/bin/env python3", f"#!{sys.executable}"), encoding="utf-8")
        stub.chmod(0o755)
        state_dir = self.root / "dcg-state"
        state_dir.mkdir()
        h1 = "a" * 64
        h2 = "b" * 64
        (state_dir / "stub_dcg.json").write_text(json.dumps({
            "pending": [
                {"full_hash": h1, "short_code": "1111", "command": "cmd-one", "cwd": "/tmp", "reason": "test", "created_at": "2026-01-01T00:00:00Z", "expires_at": "2026-01-01T01:00:00Z"},
                {"full_hash": h2, "short_code": "2222", "command": "cmd-two", "cwd": "/tmp", "reason": "test", "created_at": "2026-01-01T00:00:00Z", "expires_at": "2026-01-01T01:00:00Z"},
            ],
            "allow_once": [],
        }), encoding="utf-8")

        app = create_app(self.make_config(dcg_enabled=True, dcg_bin=str(stub)), start_monitor_background=False)
        client = TestClient(app, client=(self.allowed_v4, 54321))
        hdr = {"Origin": self.origin}
        mut_hdr = {"Origin": self.origin, "X-Host-Agent-Request": "1"}

        self.assertIn("dcg", client.get("/api/v1/health", headers=hdr).json()["capabilities"])
        # 缺少自定义头拒绝写操作
        self.assertEqual(client.post(f"/api/v1/dcg/pending/{h1}/approve", headers=hdr).status_code, 403)
        # 合法批准、拒绝与撤销
        self.assertEqual(client.post(f"/api/v1/dcg/pending/{h1}/approve", headers=mut_hdr).status_code, 200)
        self.assertEqual(client.post(f"/api/v1/dcg/pending/{h2}/reject", headers=mut_hdr).status_code, 200)
        self.assertEqual(client.post(f"/api/v1/dcg/active/{h1}/revoke", headers=mut_hdr).status_code, 200)
        q = client.get("/api/v1/dcg/queue", headers=hdr).json()
        self.assertEqual(q["pending"], [])
        self.assertEqual(q["active"], [])


class ConfigTomlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="test-ha-toml-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write_agent_config_toml(self, path: Path, hostname: str = "toml-01") -> Path:
        path.write_text(
            f'''[agent]
hostname = "{hostname}"
port = 9449
bind_address = "127.0.0.1"
runuser_bin = "/usr/bin/runuser"

[agent.tls]
cert_file = "{self.root}/c.pem"
key_file = "{self.root}/k.pem"

[agent.access_control]
allowed_ips = ["10.0.0.1", "fd00::1"]
allowed_origins = ["http://127.0.0.1:8765"]
mutation_header = "X-Test-Header"

[agent.dcg]
enable = true
bin = "/bin/dcg"
user = ""

[agent.monitoring]
enable = true
profiles = ["common", "compute"]
host_class = "workstation"
parent_host = ""
storage_dir = "{self.root}/state"
memory_budget_mb = 2.5
sqlite_cache_kb = 1024
watched_units = ["nginx.service"]

[agent.monitoring.metrics."cpu.total_pct"]
interval_sec = 1
persist_tier = "1m"
''',
            encoding="utf-8",
        )
        return path

    def test_agent_from_file_loads_unified_toml_flat_toml_and_json(self):
        unified = self.write_agent_config_toml(self.root / "config.toml")
        cfg = HostAgentConfig.from_file(unified)
        self.assertEqual(cfg.hostname, "toml-01")
        self.assertEqual(cfg.port, 9449)
        self.assertEqual(cfg.bind_address, "127.0.0.1")
        self.assertEqual(cfg.tls_certfile, f"{self.root}/c.pem")
        self.assertEqual(cfg.tls_keyfile, f"{self.root}/k.pem")
        self.assertEqual(cfg.runuser_bin, "/usr/bin/runuser")
        self.assertEqual(len(cfg.access_control.allowed_ips), 2)
        self.assertEqual(cfg.access_control.allowed_origins, frozenset({"http://127.0.0.1:8765"}))
        self.assertEqual(cfg.access_control.mutation_header, "X-Test-Header")
        self.assertTrue(cfg.dcg.enable)
        self.assertEqual(cfg.dcg.bin, "/bin/dcg")
        self.assertIsNone(cfg.dcg.user)
        self.assertTrue(cfg.monitoring.enable)
        self.assertEqual(cfg.monitoring.profiles, ("common", "compute"))
        self.assertEqual(cfg.monitoring.host_class, "workstation")
        self.assertIsNone(cfg.monitoring.parent_host)
        self.assertEqual(cfg.monitoring.storage_dir, f"{self.root}/state")
        self.assertAlmostEqual(cfg.monitoring.memory_budget_mb, 2.5)
        self.assertEqual(cfg.monitoring.sqlite_cache_kb, 1024)
        self.assertEqual(cfg.monitoring.watched_units, ("nginx.service",))
        self.assertEqual(
            cfg.monitoring.metrics["cpu.total_pct"],
            {"interval_sec": 1.0, "persist_tier": "1m"},
        )

        flat = self.root / "agent.toml"
        flat.write_text(
            f'''hostname = "flat-01"
port = 8550

[tls]
cert_file = "{self.root}/fc.pem"
key_file = "{self.root}/fk.pem"

[access_control]
allowed_ips = ["10.0.0.2"]
allowed_origins = ["http://127.0.0.1:8765"]

[monitoring]
enable = false
''',
            encoding="utf-8",
        )
        flat_cfg = HostAgentConfig.from_file(flat)
        self.assertEqual(flat_cfg.hostname, "flat-01")
        self.assertEqual(flat_cfg.port, 8550)
        self.assertFalse(flat_cfg.monitoring.enable)

        json_path = self.root / "agent.json"
        json_path.write_text(
            json.dumps({
                "hostname": "json-01",
                "port": 8449,
                "tls": {"cert_file": str(self.root / "jc.pem"), "key_file": str(self.root / "jk.pem")},
                "access_control": {
                    "allowed_ips": ["10.0.0.3"],
                    "allowed_origins": ["http://127.0.0.1:8765"],
                },
                "dcg": {"enable": False, "user": None},
                "monitoring": {"enable": False},
            }),
            encoding="utf-8",
        )
        json_cfg = HostAgentConfig.from_file(json_path)
        self.assertEqual(json_cfg.hostname, "json-01")
        self.assertFalse(json_cfg.monitoring.enable)
        self.assertIsNone(json_cfg.dcg.user)

    def test_agent_from_env_falls_back_to_local_config_toml(self):
        project = self.root / "project"
        project.mkdir()
        self.write_agent_config_toml(project / "config.toml", hostname="cwd-01")
        old_cwd = os.getcwd()
        with mock.patch.dict(os.environ):
            os.environ.pop("HOST_AGENT_CONFIG", None)
            os.chdir(project)
            try:
                cfg = HostAgentConfig.from_env()
            finally:
                os.chdir(old_cwd)
        self.assertEqual(cfg.hostname, "cwd-01")

        empty = self.root / "empty"
        empty.mkdir()
        with mock.patch.dict(os.environ):
            os.environ.pop("HOST_AGENT_CONFIG", None)
            os.chdir(empty)
            try:
                with self.assertRaises(RuntimeError):
                    HostAgentConfig.from_env()
            finally:
                os.chdir(old_cwd)

    def write_dashboard_config_toml(self, path: Path, *, hostname: str = "node-01") -> Path:
        path.write_text(
            f'''[agent]
hostname = "unused-by-dashboard"

[dashboard]
bind = "127.0.0.2"
port = 9876
title = "TOML Dashboard"
mutation_header = "X-Toml-Header"

[[dashboard.nodes]]
hostname = "{hostname}"
domain = "one.example"
base_url = "https://10.0.0.1:8449"
dcg_enabled = true
''',
            encoding="utf-8",
        )
        return path

    def test_dashboard_toml_settings_nodes_and_responses(self):
        cfg_path = self.write_dashboard_config_toml(self.root / "config.toml")
        args = serve_mod.build_parser().parse_args(["--config", str(cfg_path)])
        settings = serve_mod.resolve_settings(args, env={})
        self.assertEqual(settings.bind, "127.0.0.2")
        self.assertEqual(settings.port, 9876)
        self.assertEqual(settings.title, "TOML Dashboard")
        self.assertEqual(settings.mutation_header, "X-Toml-Header")
        self.assertIsNone(settings.nodes_file)
        self.assertEqual(settings.config_nodes_file, cfg_path.resolve())

        server = ThreadingHTTPServer(("127.0.0.1", 0), serve_mod.build_handler(settings))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def get_json(path: str):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        status, ui_cfg = get_json("/dashboard-config.json")
        self.assertEqual(status, 200)
        self.assertEqual(
            ui_cfg,
            {"title": "TOML Dashboard", "mutationHeader": "X-Toml-Header"},
        )

        status, nodes_cfg = get_json("/nodes.json")
        self.assertEqual(status, 200)
        self.assertEqual(
            nodes_cfg,
            {
                "nodes": [{
                    "hostname": "node-01",
                    "domain": "one.example",
                    "baseUrl": "https://10.0.0.1:8449",
                    "dcgEnabled": True,
                }]
            },
        )
        self.assertNotIn("base_url", nodes_cfg["nodes"][0])
        self.assertNotIn("dcg_enabled", nodes_cfg["nodes"][0])

        # Inline nodes are re-read from config.toml on every /nodes.json request.
        self.write_dashboard_config_toml(cfg_path, hostname="node-02")
        status, nodes_cfg = get_json("/nodes.json")
        self.assertEqual(status, 200)
        self.assertEqual(nodes_cfg["nodes"][0]["hostname"], "node-02")

    def test_dashboard_cli_env_override_and_nodes_sources(self):
        cfg_path = self.write_dashboard_config_toml(self.root / "config.toml")

        cli_args = serve_mod.build_parser().parse_args([
            "--config", str(cfg_path),
            "--bind", "0.0.0.0",
            "--port", "9001",
            "--title", "CLI Title",
            "--mutation-header", "X-CLI",
        ])
        settings = serve_mod.resolve_settings(
            cli_args,
            env={
                "HOST_AGENT_DASHBOARD_BIND": "127.0.0.3",
                "HOST_AGENT_DASHBOARD_PORT": "9999",
                "HOST_AGENT_DASHBOARD_TITLE": "Env Title",
                "HOST_AGENT_DASHBOARD_MUTATION_HEADER": "X-Env",
            },
        )
        self.assertEqual(settings.bind, "0.0.0.0")
        self.assertEqual(settings.port, 9001)
        self.assertEqual(settings.title, "CLI Title")
        self.assertEqual(settings.mutation_header, "X-CLI")

        env_args = serve_mod.build_parser().parse_args(["--config", str(cfg_path)])
        env_settings = serve_mod.resolve_settings(
            env_args,
            env={
                "HOST_AGENT_DASHBOARD_BIND": "127.0.0.3",
                "HOST_AGENT_DASHBOARD_PORT": "9999",
                "HOST_AGENT_DASHBOARD_TITLE": "Env Title",
                "HOST_AGENT_DASHBOARD_MUTATION_HEADER": "X-Env",
            },
        )
        self.assertEqual(env_settings.bind, "127.0.0.3")
        self.assertEqual(env_settings.port, 9999)
        self.assertEqual(env_settings.title, "Env Title")
        self.assertEqual(env_settings.mutation_header, "X-Env")

        nodes_path = self.root / "nodes.json"
        nodes_path.write_text(
            json.dumps({"nodes": [{"hostname": "file-node", "baseUrl": "https://10.0.0.9:8449"}]}),
            encoding="utf-8",
        )
        nodes_args = serve_mod.build_parser().parse_args([
            "--config", str(cfg_path),
            "--nodes", str(nodes_path),
        ])
        nodes_settings = serve_mod.resolve_settings(nodes_args, env={})
        self.assertEqual(nodes_settings.nodes_file, nodes_path.resolve())
        self.assertIsNone(nodes_settings.config_nodes_file)

        nodes_file_cfg = self.root / "nodes-file.toml"
        nodes_file_cfg.write_text(
            '[dashboard]\nnodes_file = "nodes.json"\n',
            encoding="utf-8",
        )
        rel_settings = serve_mod.resolve_settings(
            serve_mod.build_parser().parse_args(["--config", str(nodes_file_cfg)]),
            env={},
        )
        self.assertEqual(rel_settings.nodes_file, nodes_path.resolve())
        self.assertIsNone(rel_settings.config_nodes_file)

    def test_dashboard_discovers_local_config_toml(self):
        project = self.root / "project"
        project.mkdir()
        cfg_path = self.write_dashboard_config_toml(project / "config.toml")
        old_cwd = os.getcwd()
        os.chdir(project)
        try:
            settings = serve_mod.resolve_settings(
                serve_mod.build_parser().parse_args([]),
                env={},
            )
        finally:
            os.chdir(old_cwd)
        self.assertEqual(settings.config_nodes_file, cfg_path.resolve())
        self.assertEqual(settings.port, 9876)

    def test_dashboard_expands_tilde_config_and_skips_json_agent_env(self):
        self.write_dashboard_config_toml(self.root / "my-dashboard.toml")
        args = serve_mod.build_parser().parse_args(["--config", "~/my-dashboard.toml"])
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            settings = serve_mod.resolve_settings(args, env={})
        self.assertEqual(settings.config_nodes_file, (self.root / "my-dashboard.toml").resolve())
        self.assertEqual(settings.title, "TOML Dashboard")

        project = self.root / "json-agent-env"
        project.mkdir()
        agent_json = project / "host-agent.json"
        agent_json.write_text('{"hostname": "agent-json"}\n', encoding="utf-8")
        nodes_path = project / "nodes.json"
        nodes_path.write_text(
            json.dumps({"nodes": [{"hostname": "file-node", "baseUrl": "https://10.0.0.9:8449"}]}),
            encoding="utf-8",
        )
        args = serve_mod.build_parser().parse_args(["--nodes", str(nodes_path)])
        old_cwd = os.getcwd()
        os.chdir(project)
        try:
            settings = serve_mod.resolve_settings(
                args,
                env={"HOST_AGENT_CONFIG": str(agent_json)},
            )
        finally:
            os.chdir(old_cwd)
        self.assertEqual(settings.nodes_file, nodes_path.resolve())
        self.assertIsNone(settings.config_nodes_file)
        self.assertEqual(settings.title, "Host Agent Dashboard")


if __name__ == "__main__":
    unittest.main()
