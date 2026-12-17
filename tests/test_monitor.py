#!/usr/bin/env python3
"""Unit tests for monitoring aggregation, single-path rollup, memory cap, metric formulas, API, and dashboard CLI."""

import importlib.util
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
AGENT_SRC = Path(os.environ.get("HOST_AGENT_SRC", str(ROOT / "agent")))
DASHBOARD_SRC = Path(os.environ.get("DASHBOARD_SRC", str(ROOT / "dashboard")))
sys.path.insert(0, str(AGENT_SRC))

from host_agent.aggregation import AggregationEngine, CounterTracker
from host_agent.app import create_app
from host_agent.collectors.base import CollectorContext, RateLimitedLogger, TickSnapshot
from host_agent.collectors.roles.compute import query_nix_store_bytes
from host_agent.collectors.roles.gateway import GatewayCollector, parse_prometheus_text, parse_sfp_ddm
from host_agent.collectors.roles.proxy import count_established_tcp_by_local_ports
from host_agent.collectors.roles.storage import parse_smartctl_json
from host_agent.collectors.system import compute_disk_metrics
from host_agent.config import HostAgentConfig
from host_agent.storage import MemoryRingBuffer, SqliteHistoryStore


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


serve_mod = load_module("dashboard_serve", DASHBOARD_SRC / "serve.py")


class MonitorSuiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="test-ha-mon-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "monitor.db"

    def test_weighted_rollup_single_path_and_restart_catchup(self):
        ring = MemoryRingBuffer(max_bytes=512 * 1024)
        store = SqliteHistoryStore(self.db_path, cache_kb=1024)
        self.addCleanup(store.close)
        engine = AggregationEngine(store, ring)
        base_h = 1767225600

        engine.record("disk.dev_await_ms", {"dev": "sda"}, base_h + 10, 2.0, persist_tier="1m", interval_sec=5, weight=100.0)
        engine.record("disk.dev_await_ms", {"dev": "sda"}, base_h + 70, 24.0, persist_tier="1m", interval_sec=5, weight=10.0)
        engine.record("net.public_rx_bps", None, base_h + 10, 1000.0, persist_tier="1m", interval_sec=5, sum_increment=5000.0)
        engine.record("net.public_rx_bps", None, base_h + 70, 2000.0, persist_tier="1m", interval_sec=5, sum_increment=10000.0)
        engine.record("power.cpu_w", None, base_h + 60, 36.0, persist_tier="5m", interval_sec=30)
        engine.record("power.cpu_w", None, base_h + 90, 72.0, persist_tier="5m", interval_sec=30)
        engine.record("disk.ssd_life_remaining_pct", {"dev": "nvme0n1"}, base_h + 120, 95.0, persist_tier="1d", interval_sec=86400)
        engine.record("cpu.core_pct", {"core": "cpu0"}, base_h + 10, 42.0, persist_tier=None, interval_sec=5)
        engine.flush_completed(base_h + 86400, force_all=True)

        conn = sqlite3.connect(str(self.db_path))
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM samples_1m").fetchone()[0], 4)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM samples_5m").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM samples_1d").fetchone()[0], 1)

        engine2 = AggregationEngine(store, ring)
        stats = engine2.run_rollups_and_retention(base_h + 2 * 86400 + 600)
        self.assertGreaterEqual(stats["1m_to_1h"], 2)
        self.assertEqual(stats["5m_to_1h"], 1)
        self.assertGreaterEqual(stats["1h_to_1d"], 3)

        res_1h = store.query_columnar(metrics=["disk.dev_await_ms"], start_ts=base_h, end_ts=base_h + 3600, resolution="1h", aggs=["avg", "max"])
        await_series = next(iter(res_1h["series"].values()))
        self.assertAlmostEqual(await_series["avg"][0], 4.0, places=6)
        self.assertAlmostEqual(await_series["max"][0], 24.0, places=6)

        self.assertEqual(conn.execute("SELECT COUNT(*) FROM samples_1m").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM samples_5m").fetchone()[0], 0)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM samples_1d").fetchone()[0], 4)

    def test_ring_budget_and_formulas(self):
        ring = MemoryRingBuffer(max_bytes=64 * 1024)
        now = int(time.time())
        for i in range(40):
            ring.append("net.iface_rx_bps", {"iface": f"eth{i}"}, now + i, float(i), interval_sec=1.0)
        self.assertLessEqual(ring.stats()["used_bytes"], ring.stats()["max_bytes"])
        self.assertGreater(ring.stats()["evicted_series"], 0)

        prev = {"rd_ios": 100, "rd_sectors": 2000, "rd_ticks": 1000, "wr_ios": 50, "wr_sectors": 1000, "wr_ticks": 500, "ios_pgr": 0, "tot_ticks": 2000, "rq_ticks": 3000, "dc_ios": 0, "dc_ticks": 0, "fl_ios": 0, "fl_ticks": 0}
        curr = {"rd_ios": 160, "rd_sectors": 2200, "rd_ticks": 1300, "wr_ios": 90, "wr_sectors": 1100, "wr_ticks": 700, "ios_pgr": 3, "tot_ticks": 3000, "rq_ticks": 7000, "dc_ios": 0, "dc_ticks": 0, "fl_ios": 0, "fl_ticks": 0}
        m = compute_disk_metrics(prev, curr, 2.0)
        self.assertAlmostEqual(m["await_ms"], 5.0, places=6)
        self.assertAlmostEqual(m["util_pct"], 50.0, places=6)
        self.assertAlmostEqual(m["queue_depth"], 2.0, places=6)

        nix_db = self.root / "nix.sqlite"
        c = sqlite3.connect(str(nix_db))
        c.execute("CREATE TABLE ValidPaths (id INTEGER PRIMARY KEY, path TEXT, narSize INTEGER)")
        c.execute("INSERT INTO ValidPaths VALUES (1, '/nix/store/a', 1000), (2, '/nix/store/b', 2500)")
        c.commit()
        c.close()
        self.assertEqual(query_nix_store_bytes(nix_db), 3500)

        proc = self.root / "proc"
        (proc / "net").mkdir(parents=True)
        (proc / "net/tcp").write_text(
            "  sl local_address rem_address st\n"
            "  0: 0100007F:01BB 0200007F:C001 01\n"
            "  1: 00000000:01BB 00000000:0000 0A\n",
            encoding="utf-8",
        )
        self.assertEqual(count_established_tcp_by_local_ports({443}, proc), 1)
        self.assertEqual(parse_smartctl_json("{}", 2)["state"], "sleeping")
        self.assertEqual(parse_prometheus_text('m{a="1"} 9\n')["m"][0][1], 9.0)
        self.assertEqual(parse_sfp_ddm("Module temperature : 40.0 degrees C\n")["temp_c"], 40.0)

    def test_clean_api_and_dashboard_allowlist(self):
        cfg = HostAgentConfig.from_dict({
            "hostname": "demo-01",
            "port": 8449,
            "tls": {"cert_file": str(self.root / "c.pem"), "key_file": str(self.root / "k.pem")},
            "access_control": {
                "allowed_ips": ["10.0.0.1"],
                "allowed_origins": ["http://127.0.0.1:8765"],
            },
            "dcg": {"enable": False},
            "monitoring": {
                "enable": True,
                "profiles": ["common", "compute"],
                "host_class": "bare-metal",
                "storage_dir": str(self.root / "state"),
                "metrics": {"cpu.total_pct": {"intervalSec": 1, "persistTier": "1m"}},
            },
        })
        app = create_app(cfg, start_monitor_background=False)
        rt = app.state.monitor_runtime
        self.addCleanup(rt.stop)
        now = int(time.time())
        rt.aggregator.record("cpu.total_pct", None, now - 5, 33.5, persist_tier="1m", interval_sec=1)

        client = TestClient(app, client=("10.0.0.1", 50000))
        hdr = {"Origin": "http://127.0.0.1:8765"}
        with self.assertNoLogs("host_agent.audit", level=logging.INFO):
            s = client.get("/api/v1/summary", headers=hdr)
            self.assertEqual(s.status_code, 200)
            self.assertFalse(s.json()["dcg_enabled"])

        m = client.get("/api/v1/metrics?metrics=cpu.total_pct&resolution=raw", headers=hdr)
        self.assertEqual(m.status_code, 200)
        self.assertEqual(m.json()["series"]["cpu.total_pct"]["val"], [33.5])

        # 验证 serve.py 白名单与静态文件存在性
        for p in serve_mod.STATIC_ALLOWED_FILES:
            disk = DASHBOARD_SRC / ("index.html" if p == "/" else p.lstrip("/"))
            self.assertTrue(disk.is_file(), f"missing {disk}")
        self.assertIn("/nodes.json", serve_mod.ALLOWED_PATHS)
        self.assertIn("/dashboard-config.json", serve_mod.ALLOWED_PATHS)
        self.assertNotIn("/serve.py", serve_mod.ALLOWED_PATHS)


if __name__ == "__main__":
    unittest.main()
