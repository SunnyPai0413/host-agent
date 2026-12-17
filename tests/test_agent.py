#!/usr/bin/env python3
"""Unit tests for Host Agent access control, dual-stack socket, quiet audit logs, and optional DCG API."""

import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

AGENT_SRC = Path(os.environ.get("HOST_AGENT_SRC", str(Path(__file__).resolve().parents[1] / "agent")))
sys.path.insert(0, str(AGENT_SRC))

from host_agent.app import create_app
from host_agent.config import HostAgentConfig
from host_agent.main import build_uvicorn_config, create_listen_socket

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


if __name__ == "__main__":
    unittest.main()
