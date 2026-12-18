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
from host_agent.collectors.roles.storage import parse_smartctl_json, parse_mdstat, parse_zpool_status_vdevs
from host_agent.collectors.smart import parse_smartctl_json as parse_smartctl_full
from host_agent.collectors.gpu import GpuCollector
from host_agent.collectors.network_info import (
    parse_ip_addr_json,
    parse_ip_route_json,
    parse_ip_rule_json,
    parse_tailscale_status,
    parse_wg_dump,
)
from host_agent.collectors.services import (
    ServiceStatusCollector,
    collect_deployment_state,
    collect_listening_sockets,
)
from host_agent.collectors.disk_identity import is_virtual_disk, is_virtual_disk_identity
from host_agent.collectors.roles.proxy import parse_mihomo_proxies
from host_agent.collectors.roles.compute import parse_virsh_dominfo
from host_agent.collectors.inventory import read_os_release
from host_agent.collectors.disk_identity import DiskTempHistoryFilter
from host_agent.collectors.system import compute_disk_metrics, read_cpu_temperatures
from host_agent.config import HostAgentConfig
from host_agent.storage import MemoryRingBuffer, SqliteHistoryStore
from types import SimpleNamespace
from unittest import mock


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


serve_mod = load_module("dashboard_serve", DASHBOARD_SRC / "serve.py")


def _write_tx(state_dir: Path, sha: str, doc, *, mtime: float = 1000.0, blocked: bool = False) -> Path:
    tx = state_dir / "transactions" / sha
    tx.mkdir(parents=True, exist_ok=True)
    if blocked:
        (tx / "blocked").write_text(sha + "\n", encoding="utf-8")
    if doc is not None:
        res = tx / "result.json"
        res.write_text(json.dumps(doc), encoding="utf-8")
        os.utime(res, (mtime, mtime))
    return tx


def _write_repo(
    repo: Path,
    *,
    branch: str = "main",
    head_sha=None,
    fetch_sha=None,
    success_sha=None,
    packed: bool = False,
    detached: bool = False,
) -> None:
    git = repo / ".git"
    (git / "refs/heads").mkdir(parents=True, exist_ok=True)
    if head_sha:
        if packed:
            with (git / "packed-refs").open("a", encoding="utf-8") as fh:
                fh.write(f"{head_sha} refs/heads/{branch}\n")
        else:
            (git / "refs/heads" / branch).write_text(head_sha + "\n", encoding="utf-8")
    if detached and head_sha:
        (git / "HEAD").write_text(head_sha + "\n", encoding="utf-8")
    else:
        (git / "HEAD").write_text(f"ref: refs/heads/{branch}\n", encoding="utf-8")
    if fetch_sha:
        (git / "FETCH_HEAD").write_text(
            f"{fetch_sha}\t\tbranch '{branch}' of github.com:example/infra\n",
            encoding="utf-8",
        )
    if success_sha:
        ref_dir = git / "refs/nixos-deploy"
        ref_dir.mkdir(parents=True, exist_ok=True)
        (ref_dir / "last-successful").write_text(success_sha + "\n", encoding="utf-8")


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
        self.assertEqual(parse_smartctl_json("{}", 2)["state"], "error")
        self.assertEqual(parse_prometheus_text('m{a="1"} 9\n')["m"][0][1], 9.0)
        self.assertEqual(parse_sfp_ddm("Module temperature : 40.0 degrees C\n")["temp_c"], 40.0)

    def test_disk_split_await_and_stable_label_aggregation(self):
        prev = {"rd_ios": 100, "rd_sectors": 2000, "rd_ticks": 1000, "wr_ios": 50, "wr_sectors": 1000, "wr_ticks": 500, "ios_pgr": 0, "tot_ticks": 2000, "rq_ticks": 3000, "dc_ios": 0, "dc_ticks": 0, "fl_ios": 0, "fl_ticks": 0}
        curr = {"rd_ios": 160, "rd_sectors": 2200, "rd_ticks": 1300, "wr_ios": 90, "wr_sectors": 1100, "wr_ticks": 700, "ios_pgr": 3, "tot_ticks": 3000, "rq_ticks": 7000, "dc_ios": 0, "dc_ticks": 0, "fl_ios": 0, "fl_ticks": 0}
        m = compute_disk_metrics(prev, curr, 2.0)
        self.assertAlmostEqual(m["read_await_ms"], 5.0, places=6)
        self.assertAlmostEqual(m["write_await_ms"], 5.0, places=6)
        self.assertAlmostEqual(m["await_ms"], 5.0, places=6)

        store = SqliteHistoryStore(self.db_path, cache_kb=1024)
        self.addCleanup(store.close)
        engine = AggregationEngine(store, MemoryRingBuffer(max_bytes=512 * 1024))
        base = 1767225600
        labels = {"disk": "wwn:5000c500aabbccdd"}
        engine.record("disk.dev_read_await_ms", labels, base + 10, 2.0, persist_tier="1m", interval_sec=5, weight=80.0)
        engine.record("disk.dev_read_await_ms", labels, base + 70, 12.0, persist_tier="1m", interval_sec=5, weight=20.0)
        engine.record("disk.dev_write_await_ms", labels, base + 10, 4.0, persist_tier="1m", interval_sec=5, weight=10.0)
        engine.record("disk.dev_write_await_ms", labels, base + 70, 9.0, persist_tier="1m", interval_sec=5, weight=30.0)
        engine.flush_completed(base + 3600, force_all=True)
        AggregationEngine(store, MemoryRingBuffer(max_bytes=512 * 1024)).run_rollups_and_retention(base + 7200)
        res = store.query_columnar(metrics=["disk.dev_read_await_ms"], start_ts=base, end_ts=base + 3600, resolution="1h", aggs=["avg", "max"])
        series = next(iter(res["series"].values()))
        self.assertAlmostEqual(series["avg"][0], 4.0, places=6)
        res_w = store.query_columnar(metrics=["disk.dev_write_await_ms"], start_ts=base, end_ts=base + 3600, resolution="1h", aggs=["avg", "max"])
        series_w = next(iter(res_w["series"].values()))
        self.assertAlmostEqual(series_w["avg"][0], 7.75, places=6)

    def test_smart_parser_hdd_sata_nvme_and_states(self):
        hdd_data = {
            "model_name": "ST4000VN008",
            "serial_number": "ZDH123",
            "rotation_rate": 7200,
            "smart_status": {"passed": True},
            "temperature": {"current": 35},
            "power_on_time": {"hours": 1234},
            "power_cycle_count": 12,
            "ata_smart_attributes": {"table": [
                {"id": 1, "name": "Raw_Read_Error_Rate", "value": 100, "worst": 100, "thresh": 44, "raw": {"value": 0, "string": "0"}},
                {"id": 5, "name": "Reallocated_Sector_Ct", "value": 100, "worst": 100, "thresh": 10, "raw": {"value": 0, "string": "0"}},
                {"id": 9, "name": "Power_On_Hours", "value": 95, "worst": 95, "thresh": 0, "raw": {"value": 1234, "string": "1234"}},
                {"id": 12, "name": "Power_Cycle_Count", "value": 99, "worst": 99, "thresh": 20, "raw": {"value": 12, "string": "12"}},
                {"id": 22, "name": "Helium_Level", "value": 100, "worst": 100, "thresh": 25, "raw": {"value": 100, "string": "100"}},
                {"id": 187, "name": "Reported_Uncorrect", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
                {"id": 188, "name": "Command_Timeout", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
                {"id": 193, "name": "Load_Cycle_Count", "value": 99, "worst": 99, "thresh": 0, "raw": {"value": 5, "string": "5"}},
                {"id": 194, "name": "Temperature_Celsius", "value": 65, "worst": 50, "thresh": 0, "raw": {"value": 35, "string": "35 (Min/Max 20/50)"}},
                {"id": 196, "name": "Reallocated_Event_Count", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
                {"id": 197, "name": "Current_Pending_Sector", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 2, "string": "2"}},
                {"id": 198, "name": "Offline_Uncorrectable", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 1, "string": "1"}},
                {"id": 199, "name": "UDMA_CRC_Error_Count", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
            ]},
            "ata_smart_error_log": {"summary": {"revision": 5, "count": 2}},
            "ata_smart_error_log_extended": {
                "revision": 5,
                "count": 2,
                "table": [
                    {"error_number": 1, "lifetime_hours": 100, "status": {"string": "UNC"}, "message": "error one"},
                    {"error_number": 2, "lifetime_hours": 200, "status": {"string": "UNC"}, "message": "error two"},
                ],
            },
        }
        hdd = parse_smartctl_full(json.dumps(hdd_data), 0)
        self.assertEqual(hdd["state"], "active")
        self.assertEqual(hdd["type"], "hdd")
        self.assertTrue(hdd["passed"])
        self.assertEqual(hdd["max_temp_c"], 50.0)
        self.assertEqual(hdd["power_cycle_count"], 12)
        self.assertEqual(hdd["rotation_rate"], 7200)
        self.assertEqual(hdd["hdd"]["05"], 0.0)
        self.assertEqual(hdd["hdd"]["197"], 2.0)
        self.assertEqual(hdd["hdd"]["198"], 1.0)
        self.assertEqual(hdd["hdd"]["rpm"], 7200)
        self.assertIn("194", hdd["ata_attributes"])
        self.assertTrue(hdd["error_log"]["supported"])
        self.assertEqual(hdd["error_log"]["count"], 2)
        self.assertEqual(len(hdd["error_log"]["entries"]), 2)
        self.assertEqual(hdd["error_log"]["entries"][0]["message"], "error one")
        self.assertEqual(hdd["error_log"]["entries"][0]["status"], "UNC")

        samsung_data = {
            "model_name": "Samsung SSD 860 EVO 500GB",
            "smart_status": {"passed": True},
            "temperature": {"current": 35},
            "ata_smart_attributes": {"table": [
                {"id": 177, "name": "Wear_Leveling_Count", "value": 98, "worst": 98, "thresh": 0, "raw": {"value": 2, "string": "2"}},
                {"id": 180, "name": "Unused_Rsvd_Blk_Cnt_Tot", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 100, "string": "100"}},
                {"id": 241, "name": "Total_LBAs_Written", "value": 99, "worst": 99, "thresh": 0, "raw": {"value": 1000, "string": "1000"}},
                {"id": 187, "name": "Reported_Uncorrect", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
                {"id": 199, "name": "UDMA_CRC_Error_Count", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 1, "string": "1"}},
                {"id": 174, "name": "Unexpected_Power_Loss", "value": 99, "worst": 99, "thresh": 0, "raw": {"value": 2, "string": "2"}},
            ]},
        }
        sata = parse_smartctl_full(json.dumps(samsung_data), 0)
        self.assertEqual(sata["type"], "sata_ssd")
        self.assertEqual(sata["sata"]["vendor_profile"], "samsung_750_840_850_860_870")
        self.assertTrue(sata["sata"]["vendor_supported"])
        self.assertEqual(sata["ssd_life_remaining_pct"], 98.0)
        self.assertEqual(sata["total_written_bytes"], 1000 * 512.0)
        self.assertEqual(sata["sata"]["available_spare"], 100.0)
        self.assertEqual(sata["sata"]["pe_cycles"], 2.0)
        self.assertEqual(sata["sata"]["crc_errors"], 1.0)
        self.assertEqual(sata["sata"]["unsafe_shutdowns"], 2.0)

        unknown_data = json.loads(json.dumps(samsung_data))
        unknown_data["model_name"] = "Generic Unbranded SSD"
        unknown = parse_smartctl_full(json.dumps(unknown_data), 0)
        self.assertFalse(unknown["sata"]["vendor_supported"])
        self.assertIsNone(unknown["ssd_life_remaining_pct"])
        self.assertIsNone(unknown["total_written_bytes"])

        unknown_series_data = json.loads(json.dumps(samsung_data))
        unknown_series_data["model_name"] = "Samsung SSD 470 Series 256GB"
        unknown_series = parse_smartctl_full(json.dumps(unknown_series_data), 0)
        self.assertFalse(unknown_series["sata"]["vendor_supported"])
        self.assertIsNone(unknown_series["ssd_life_remaining_pct"])
        self.assertIsNone(unknown_series["total_written_bytes"])

        wrong_name_data = json.loads(json.dumps(samsung_data))
        wrong_name_data["ata_smart_attributes"]["table"][0]["name"] = "Vendor_Specific_Attribute"
        wrong_name = parse_smartctl_full(json.dumps(wrong_name_data), 0)
        self.assertIsNone(wrong_name["ssd_life_remaining_pct"])
        self.assertIsNone(wrong_name["sata"]["pe_cycles"])

        intel_data = {
            "model_name": "INTEL SSDSC2BB480G4",
            "smart_status": {"passed": True},
            "temperature": {"current": 32},
            "ata_smart_attributes": {"table": [
                {"id": 233, "name": "Media_Wearout_Indicator", "value": 95, "worst": 95, "thresh": 0, "raw": {"value": 5, "string": "5"}},
                {"id": 241, "name": "Host_Writes_32MiB", "value": 99, "worst": 99, "thresh": 0, "raw": {"value": 10, "string": "10"}},
                {"id": 232, "name": "Available_Reserved_Space", "value": 100, "worst": 100, "thresh": 10, "raw": {"value": 100, "string": "100"}},
                {"id": 187, "name": "Reported_Uncorrect", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
                {"id": 199, "name": "UDMA_CRC_Error_Count", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 0, "string": "0"}},
            ]},
        }
        intel = parse_smartctl_full(json.dumps(intel_data), 0)
        self.assertEqual(intel["sata"]["vendor_profile"], "intel_sata_ssdsc")
        self.assertTrue(intel["sata"]["vendor_supported"])
        self.assertEqual(intel["ssd_life_remaining_pct"], 95.0)
        self.assertEqual(intel["total_written_bytes"], 10 * 32 * 1024 * 1024)
        self.assertEqual(intel["sata"]["available_spare"], 100.0)

        nvme_data = {
            "model_name": "NVMe Test",
            "smart_status": {"passed": True},
            "nvme_smart_health_information_log": {
                "critical_warning": 0,
                "temperature": 40,
                "available_spare": 100,
                "available_spare_threshold": 10,
                "percentage_used": 5,
                "data_units_written": 10,
                "power_cycles": 7,
                "power_on_hours": 100,
                "media_errors": 1,
                "num_err_log_entries": 2,
                "warning_temp_time": 3,
                "critical_comp_time": 0,
                "temperature_sensors": [40, 41],
                "thm_temp1_trans_count": 1,
                "thm_temp1_total_time": 5,
            },
            "nvme_error_information_log": {"entries": [
                {"error_number": 1, "status": "err", "message": "nvme error"},
            ]},
        }
        nvme = parse_smartctl_full(json.dumps(nvme_data), 0)
        self.assertEqual(nvme["type"], "nvme")
        self.assertEqual(nvme["ssd_life_remaining_pct"], 95.0)
        self.assertEqual(nvme["total_written_bytes"], 10 * 512000.0)
        self.assertEqual(nvme["power_cycle_count"], 7)
        self.assertEqual(nvme["nvme"]["critical_warning"], 0)
        self.assertEqual(nvme["nvme"]["available_spare"], 100)
        self.assertEqual(nvme["nvme"]["media_errors"], 1)
        self.assertEqual(nvme["nvme"]["temperature_sensors"], [40, 41])
        self.assertEqual(nvme["nvme"]["thm_temp1_trans_count"], 1)
        self.assertTrue(nvme["error_log"]["supported"])
        self.assertEqual(nvme["error_log"]["count"], 2)
        self.assertEqual(len(nvme["error_log"]["entries"]), 1)

        # Exit status alone must not be treated as standby; JSON messages disambiguate states.
        self.assertEqual(parse_smartctl_full("{}", 2)["state"], "error")
        standby = parse_smartctl_full(json.dumps({"smartctl": {"messages": [{"string": "Device is in STANDBY mode, exit(2)"}]}}), 2)
        self.assertEqual(standby["state"], "sleeping")
        open_failed = parse_smartctl_full(json.dumps({"smartctl": {"messages": [{"string": "Smartctl open device: /dev/sda failed: No such device"}]}}), 2)
        self.assertEqual(open_failed["state"], "open_failed")
        unsupported = parse_smartctl_full(json.dumps({"smartctl": {"messages": [{"string": "Unsupported device"}]}}), 1)
        self.assertEqual(unsupported["state"], "unsupported")
        error_state = parse_smartctl_full(json.dumps({"smartctl": {"messages": [{"string": "Some SMART or other ATA command to the disk failed"}]}}), 2)
        self.assertEqual(error_state["state"], "error")

        # ATA error log revision is not an error count.
        rev_only = parse_smartctl_full(json.dumps({
            "smart_status": {"passed": True},
            "ata_smart_error_log": {"summary": {"revision": 7}},
        }), 0)
        self.assertEqual(rev_only["error_log"]["count"], 0)
        self.assertTrue(rev_only["error_log"]["supported"])

    def test_gpu_drm_parser_and_network_parsers(self):
        sys_root = self.root / "sys"
        card = sys_root / "class/drm/card0"
        dev = card / "device"
        dev.mkdir(parents=True)
        (dev / "vendor").write_text("0x1002\n")
        (dev / "device").write_text("0x73bf\n")
        (dev / "gpu_busy_percent").write_text("42\n")
        (dev / "mem_info_vram_used").write_text("1048576\n")
        (dev / "mem_info_vram_total").write_text("2097152\n")
        hm = dev / "hwmon/hwmon0"
        hm.mkdir(parents=True)
        (hm / "temp1_input").write_text("55000\n")
        (hm / "power1_average").write_text("120000000\n")
        (hm / "freq1_input").write_text("2000000000\n")
        gpu = GpuCollector()._read_drm_device(card, lspci_bin=None, now_mono=1.0)
        self.assertEqual(gpu["vendor"], "AMD")
        self.assertEqual(gpu["util_pct"], 42.0)
        self.assertEqual(gpu["vram_used_bytes"], 1048576.0)
        self.assertEqual(gpu["temp_c"], 55.0)
        self.assertAlmostEqual(gpu["power_w"], 120.0)
        self.assertAlmostEqual(gpu["freq_mhz"], 2000.0)

        addr = parse_ip_addr_json([
            {"ifname": "eth0", "address": "aa:bb:cc:dd:ee:ff", "addr_info": [
                {"family": "inet", "local": "8.8.8.8", "prefixlen": 24, "scope": "global"},
                {"family": "inet", "local": "192.168.1.10", "prefixlen": 24, "scope": "global"},
                {"family": "inet6", "local": "2001:4860:4860::8888", "prefixlen": 64, "scope": "global"},
            ]},
            {"ifname": "tailscale0", "addr_info": [
                {"family": "inet", "local": "100.64.0.1", "prefixlen": 32, "scope": "global"},
            ]},
        ])
        self.assertIn("8.8.8.8", addr["public_ipv4"])
        self.assertIn("2001:4860:4860::8888", addr["public_ipv6"])
        self.assertIn("192.168.1.10", addr["lan_ips"])
        self.assertIn("100.64.0.1", addr["tailscale_ips"])
        routes = parse_ip_route_json([
            {"dst": "default", "gateway": "192.168.1.1", "dev": "eth0", "table": "main", "metric": 100},
            {"dst": "10.0.0.0/8", "dev": "eth0", "table": "1101"},
        ], "ipv4")
        self.assertEqual(len(routes["default"]), 1)
        rules = parse_ip_rule_json([{"priority": 100, "src": "192.168.1.0/24", "table": "1101", "action": "lookup"}], "ipv4")
        self.assertEqual(rules[0]["priority"], 100)
        wg = parse_wg_dump("wg0\tpriv\tpub\t51820\toff\nwg0\tpeerpub\t(none)\t1.2.3.4:51820\t10.0.0.2/32\t0\t10\t20\toff\n")
        self.assertEqual(len(wg), 2)
        self.assertEqual(wg[1]["type"], "wireguard")
        self.assertEqual(wg[1]["rx_bytes"], 10)
        ts = parse_tailscale_status({"Self": {"HostName": "self", "TailscaleIPs": ["100.64.0.1"], "Online": True, "BackendState": "Running"}, "Peer": {"p1": {"HostName": "peer", "TailscaleIPs": ["100.64.0.2"], "Online": True, "LastHandshake": "2026-01-01T00:00:00Z"}}})
        self.assertEqual(len(ts), 2)
        self.assertEqual(ts[1]["type"], "tailscale")

    def test_storage_services_gitops_and_role_parsers(self):
        vdevs = parse_zpool_status_vdevs("""  pool: tank
 state: ONLINE
config:

        NAME        STATE     READ WRITE CKSUM
        tank        ONLINE       0     0     0
          mirror-0  DEGRADED     0     0     0
            sda     ONLINE       0     0     0
            sdb     FAULTED      1     2     3

errors: No known data errors
""")
        self.assertEqual(len(vdevs["tank"]), 3)
        self.assertEqual(vdevs["tank"][0]["type"], "mirror")
        self.assertEqual(vdevs["tank"][2]["state"], "FAULTED")
        self.assertEqual(vdevs["tank"][2]["cksum_errors"], 3)
        raid = parse_mdstat("""Personalities : [raid1]
md0 : active raid1 sda1[0] sdb1[1](F)
       [U_]
unused devices: <none>
""")
        self.assertTrue(raid[0]["degraded"])
        self.assertEqual(raid[0]["level"], "raid1")

        proc = self.root / "proc"
        (proc / "net").mkdir(parents=True)
        (proc / "net/tcp").write_text(
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 4242 1 0 100 0 0 10 0\n",
            encoding="utf-8",
        )
        pid_dir = proc / "123"
        (pid_dir / "fd").mkdir(parents=True)
        (pid_dir / "comm").write_text("demo\n")
        (pid_dir / "cmdline").write_text("demo\x00--flag\x00")
        (pid_dir / "cgroup").write_text("0::/system.slice/demo.service\n")
        (pid_dir / "fd" / "5").symlink_to("socket:[4242]")
        sockets = collect_listening_sockets(proc)
        self.assertEqual(len(sockets), 1)
        self.assertEqual(sockets[0]["port"], 8080)
        self.assertEqual(sockets[0]["unit"], "demo.service")
        self.assertEqual(sockets[0]["process"], "demo")

        state_dir = self.root / "deploy-state"
        store = self.root / "store"
        store.mkdir()
        sha0, sha1, sha2 = "1" * 40, "2" * 40, "3" * 40
        cand0, cand1, cand2 = store / "cand0", store / "cand1", store / "cand2"
        for path in (cand0, cand1, cand2):
            path.mkdir()

        def write_tx(sha, doc, mtime):
            tx = state_dir / "transactions" / sha
            tx.mkdir(parents=True)
            res = tx / "result.json"
            res.write_text(json.dumps(doc), encoding="utf-8")
            os.utime(res, (mtime, mtime))

        write_tx(sha0, {
            "phase": "committed", "target": sha0, "candidate": str(cand0),
            "mode": "live", "rollbackAttempt": 0, "lastSuccessful": None,
        }, 1000)
        write_tx(sha1, {
            "phase": "committed", "target": sha1, "candidate": str(cand1),
            "previous": str(cand0), "previousDefault": str(cand0), "lastSuccessful": sha0,
            "mode": "live", "rollbackAttempt": 0,
        }, 2000)
        write_tx(sha2, {
            "phase": "rolled-back", "target": sha2, "candidate": str(cand2),
            "previous": str(cand1), "previousDefault": str(cand1), "lastSuccessful": sha1,
            "mode": "boot-confirmed", "rollbackAttempt": 1,
        }, 3000)
        (state_dir / "last-good.json").write_text(json.dumps({
            "storePath": str(cand0), "revision": sha0, "generation": 3,
        }), encoding="utf-8")
        repo = self.root / "repo"
        (repo / ".git/refs/nixos-deploy").mkdir(parents=True)
        (repo / ".git/refs/nixos-deploy/last-successful").write_text(sha1 + "\n", encoding="utf-8")

        current = self.root / "current-system"
        current.symlink_to(cand1)
        gen_link = self.root / "system-7-link"
        gen_link.symlink_to(cand1)
        profile = self.root / "system"
        profile.symlink_to(gen_link)
        dep = collect_deployment_state(state_dir, profile_link=profile, current_system=current, repo_dir=repo)
        self.assertEqual(dep["commit"], sha1)
        self.assertTrue(dep["commit_verified"])
        self.assertEqual(dep["commit_source"], "transaction-committed")
        self.assertEqual(dep["git_ref_commit"], sha1)
        self.assertEqual(dep["last_successful_commit"], sha1)
        self.assertEqual(dep["last_good_commit"], sha0)
        self.assertEqual(dep["sync_phase"], "rolled-back")
        self.assertEqual(dep["generation"], 7)

        # Manual switch back to the previous generation must map to its own commit.
        current.unlink()
        current.symlink_to(cand0)
        gen_link.unlink()
        gen_link.symlink_to(cand0)
        dep_old = collect_deployment_state(state_dir, profile_link=profile, current_system=current, repo_dir=repo)
        self.assertEqual(dep_old["commit"], sha0)
        self.assertTrue(dep_old["commit_verified"])

        # An unknown/manual closure must not be reported as the last-successful Git ref.
        cand_unknown = store / "cand-manual"
        cand_unknown.mkdir()
        current.unlink()
        current.symlink_to(cand_unknown)
        dep_manual = collect_deployment_state(state_dir, profile_link=profile, current_system=current, repo_dir=repo)
        self.assertIsNone(dep_manual["commit"])
        self.assertFalse(dep_manual["commit_verified"])
        self.assertEqual(dep_manual["git_ref_commit"], sha1)
        self.assertEqual(dep_manual["last_successful_commit"], sha1)

        proxies = parse_mihomo_proxies({"proxies": {
            "PROXY": {"type": "Selector", "now": "aws-01-v4"},
            "aws-01-v4": {"type": "Hysteria2", "alive": True, "history": [{"delay": 42, "time": "2026-01-01T00:00:00Z"}]},
        }})
        self.assertEqual(len(proxies), 1)
        self.assertEqual(proxies[0]["delay_ms"], 42.0)
        self.assertEqual(proxies[0]["type"], "Hysteria2")
        dom = parse_virsh_dominfo("Name: test\nState: running\nCPU(s): 4\nMax memory: 2097152 KiB\n")
        self.assertEqual(dom["vcpu"], 4)
        self.assertEqual(dom["memory_bytes"], 2097152 * 1024)

        osrel = self.root / "os-release"
        osrel.write_text('NAME="NixOS"\nVERSION_ID="27.05"\nBUILD_ID="abc"\nPRETTY_NAME="NixOS 27.05"\n', encoding="utf-8")
        fields = read_os_release(osrel)
        self.assertEqual(fields["os_name"], "NixOS")
        self.assertEqual(fields["os_version_id"], "27.05")
        self.assertEqual(fields["os_pretty_name"], "NixOS 27.05")

    def test_deployment_target_and_status_matrix(self):
        sha0, sha1, sha2, sha3, sha4 = ("1" * 40, "2" * 40, "3" * 40, "4" * 40, "5" * 40)

        def make_env(name):
            root = self.root / name
            root.mkdir(parents=True, exist_ok=True)
            state = root / "state"
            (state / "transactions").mkdir(parents=True, exist_ok=True)
            store = root / "store"
            store.mkdir(exist_ok=True)
            repo = root / "repo"
            repo.mkdir(exist_ok=True)
            cur = root / "current"
            boot = root / "booted"
            prof = root / "profile"
            return root, state, store, repo, cur, boot, prof

        def make_cand(store: Path, name: str) -> Path:
            path = store / name
            path.mkdir(parents=True, exist_ok=True)
            return path

        # Successful current commit with 1 / 8 / 19 historical blocked records.
        root, state, store, repo, cur, boot, prof = make_env("deploy-blocked")
        cand1 = make_cand(store, "cand1")
        _write_tx(state, sha1, {
            "phase": "committed", "target": sha1, "candidate": str(cand1),
            "mode": "live", "rollbackAttempt": 0,
        }, mtime=2000)
        blocked_hashes = [f"{100 + i:040x}" for i in range(19)]
        for idx, bsha in enumerate(blocked_hashes):
            _write_tx(state, bsha, None, blocked=True)
        cur.symlink_to(cand1)
        boot.symlink_to(cand1)
        prof.symlink_to(cand1)
        _write_repo(repo, head_sha=sha1, fetch_sha=sha1, success_sha=sha1)
        for wanted in (19, 8, 1):
            dep = collect_deployment_state(state, profile_link=prof, current_system=cur, booted_system=boot, repo_dir=repo)
            self.assertEqual(dep["status"], "ok")
            self.assertEqual(dep["status_reason"], "committed")
            self.assertEqual(dep["blocked_count"], wanted)
            self.assertEqual(dep["target_commit"], sha1)
            self.assertFalse(dep["target_blocked"])
            self.assertEqual(dep["commit"], sha1)
            self.assertTrue(dep["commit_verified"])
            if wanted > 1:
                next_wanted = 8 if wanted == 19 else 1
                import shutil
                for bsha in blocked_hashes[next_wanted:wanted]:
                    shutil.rmtree(state / "transactions" / bsha)

        # Historical rollback followed by a new successful target.
        cand2 = make_cand(store, "cand2")
        _write_tx(state, sha2, {"phase": "rolled-back", "target": sha2, "candidate": str(cand2), "mode": "live"}, mtime=2500, blocked=True)
        cand3 = make_cand(store, "cand3")
        _write_tx(state, sha3, {
            "phase": "committed", "target": sha3, "candidate": str(cand3),
            "previous": str(cand1), "previousDefault": str(cand1), "lastSuccessful": sha1,
            "mode": "live", "rollbackAttempt": 0,
        }, mtime=3000)
        cur.unlink(); cur.symlink_to(cand3)
        _write_repo(repo, head_sha=sha3, fetch_sha=sha3, success_sha=sha3)
        dep = collect_deployment_state(state, profile_link=prof, current_system=cur, booted_system=boot, repo_dir=repo)
        self.assertEqual((dep["status"], dep["status_reason"]), ("ok", "committed"))
        self.assertEqual(dep["commit"], sha3)
        self.assertEqual(dep["blocked_count"], 2)

        # Build in progress (pre-created blocked + running deploy service) vs failed build.
        cand4 = make_cand(store, "cand4")
        _write_tx(state, sha4, None, blocked=True)
        _write_repo(repo, head_sha=sha3, fetch_sha=sha4, success_sha=sha3)
        building = collect_deployment_state(
            state, profile_link=prof, current_system=cur, booted_system=boot,
            repo_dir=repo, deployment_service_active=True,
        )
        self.assertEqual((building["status"], building["status_reason"]), ("in_progress", "deploying"))
        self.assertEqual(building["target_commit"], sha4)
        failed_build = collect_deployment_state(
            state, profile_link=prof, current_system=cur, booted_system=boot,
            repo_dir=repo, deployment_service_active=False,
        )
        self.assertEqual((failed_build["status"], failed_build["status_reason"]), ("warn", "target_blocked"))

        # Current target rolled back takes precedence over its leftover blocked marker.
        _write_tx(state, sha4, {"phase": "rolled-back", "target": sha4, "candidate": str(cand4), "mode": "live"}, mtime=3200, blocked=True)
        rolled = collect_deployment_state(
            state, profile_link=prof, current_system=cur, booted_system=boot,
            repo_dir=repo, deployment_service_active=False,
        )
        self.assertEqual((rolled["status"], rolled["status_reason"]), ("warn", "rolled_back"))

        # Rollback failed via pending.json.
        (state / "pending.json").write_text(json.dumps({"phase": "rollback-failed", "target": sha4, "mode": "live"}), encoding="utf-8")
        rollback_failed = collect_deployment_state(
            state, profile_link=prof, current_system=cur, booted_system=boot,
            repo_dir=repo, deployment_service_active=False,
        )
        self.assertEqual((rollback_failed["status"], rollback_failed["status_reason"]), ("error", "rollback_failed"))
        self.assertIsNotNone(rollback_failed["pending_target"])

        # Live and Boot-confirmed pending phases.
        for phase in (
            "armed", "persisting", "boot-staging", "boot-armed",
            "boot-verifying", "boot-persisting", "rolling-back",
            "boot-rolling-back-pending", "boot-rolling-back",
        ):
            (state / "pending.json").write_text(json.dumps({"phase": phase, "target": sha4, "mode": "boot-confirmed"}), encoding="utf-8")
            dep_phase = collect_deployment_state(
                state, profile_link=prof, current_system=cur, booted_system=boot,
                repo_dir=repo, deployment_service_active=False,
            )
            self.assertEqual((dep_phase["status"], dep_phase["status_reason"]), ("in_progress", "deploying"), phase)

        # Pending committed cleanup keeps the committed verdict despite leftover blocked marker.
        _write_tx(state, sha4, {"phase": "committed", "target": sha4, "candidate": str(cand4), "mode": "live"}, mtime=3300, blocked=True)
        (state / "pending.json").write_text(json.dumps({"phase": "committed", "target": sha4, "candidate": str(cand4), "mode": "live"}), encoding="utf-8")
        cur.unlink(); cur.symlink_to(cand4)
        _write_repo(repo, head_sha=sha4, fetch_sha=sha4, success_sha=sha4)
        pending_committed = collect_deployment_state(
            state, profile_link=prof, current_system=cur, booted_system=boot,
            repo_dir=repo, deployment_service_active=True,
        )
        self.assertEqual((pending_committed["status"], pending_committed["status_reason"]), ("ok", "committed"))
        (state / "pending.json").unlink()

        # FETCH_HEAD ahead of local HEAD and success ref must not inherit old target state.
        root2, state2, store2, repo2, cur2, boot2, prof2 = make_env("deploy-fetch")
        c_old = make_cand(store2, "old")
        c_new = make_cand(store2, "new")
        _write_tx(state2, sha1, {"phase": "committed", "target": sha1, "candidate": str(c_old), "mode": "live"}, mtime=1000)
        cur2.symlink_to(c_old); boot2.symlink_to(c_old); prof2.symlink_to(c_old)
        _write_repo(repo2, head_sha=sha1, fetch_sha=sha2, success_sha=sha1)
        ahead = collect_deployment_state(state2, profile_link=prof2, current_system=cur2, booted_system=boot2, repo_dir=repo2)
        self.assertEqual(ahead["target_commit"], sha2)
        self.assertEqual(ahead["commit"], sha1)
        self.assertEqual((ahead["status"], ahead["status_reason"]), ("unknown", "unknown"))
        # Packed refs and detached HEAD resolve to valid commits.
        _write_repo(repo2, head_sha=sha2, fetch_sha=None, success_sha=sha1, packed=True)
        packed_dep = collect_deployment_state(state2, profile_link=prof2, current_system=cur2, booted_system=boot2, repo_dir=repo2)
        self.assertEqual(packed_dep["target_commit"], sha2)
        (repo2 / ".git/FETCH_HEAD").unlink()
        _write_repo(repo2, head_sha=sha2, success_sha=sha1, detached=True)
        detached_dep = collect_deployment_state(state2, profile_link=prof2, current_system=cur2, booted_system=boot2, repo_dir=repo2)
        self.assertEqual(detached_dep["target_commit"], sha2)

        # Multiple commits sharing one closure prefer the committed transaction matching target + success ref.
        root3, state3, store3, repo3, cur3, boot3, prof3 = make_env("deploy-closure")
        shared = make_cand(store3, "shared")
        _write_tx(state3, sha1, {"phase": "committed", "target": sha1, "candidate": str(shared), "mode": "live"}, mtime=1000)
        _write_tx(state3, sha2, {"phase": "committed", "target": sha2, "candidate": str(shared), "mode": "live"}, mtime=2000)
        cur3.symlink_to(shared); boot3.symlink_to(shared); prof3.symlink_to(shared)
        _write_repo(repo3, head_sha=sha2, fetch_sha=sha2, success_sha=sha2)
        closure = collect_deployment_state(state3, profile_link=prof3, current_system=cur3, booted_system=boot3, repo_dir=repo3)
        self.assertEqual(closure["status"], "ok")
        self.assertEqual(closure["commit"], sha2)
        self.assertEqual(closure["commit_source"], "transaction-committed")

        # Manual switch to historical generation and unknown closure.
        c_old2 = make_cand(store3, "old")
        _write_tx(state3, sha1, {"phase": "committed", "target": sha1, "candidate": str(c_old2), "mode": "live"}, mtime=900)
        cur3.unlink(); cur3.symlink_to(c_old2)
        historical = collect_deployment_state(state3, profile_link=prof3, current_system=cur3, booted_system=boot3, repo_dir=repo3)
        self.assertEqual(historical["commit"], sha1)
        self.assertEqual((historical["status"], historical["status_reason"]), ("unknown", "unknown"))
        unknown_cand = make_cand(store3, "manual")
        cur3.unlink(); cur3.symlink_to(unknown_cand)
        manual = collect_deployment_state(state3, profile_link=prof3, current_system=cur3, booted_system=boot3, repo_dir=repo3)
        self.assertIsNone(manual["commit"])
        self.assertEqual((manual["status"], manual["status_reason"]), ("unknown", "unknown"))

        # Corrupted pending/result metadata is unknown, never success.
        cur3.unlink(); cur3.symlink_to(shared)
        (state3 / "pending.json").write_text("{broken", encoding="utf-8")
        corrupt_pending = collect_deployment_state(state3, profile_link=prof3, current_system=cur3, booted_system=boot3, repo_dir=repo3)
        self.assertEqual((corrupt_pending["status"], corrupt_pending["status_reason"]), ("unknown", "unknown"))
        (state3 / "pending.json").unlink()
        (state3 / "transactions" / sha2 / "result.json").write_text("{broken", encoding="utf-8")
        corrupt_result = collect_deployment_state(state3, profile_link=prof3, current_system=cur3, booted_system=boot3, repo_dir=repo3)
        self.assertEqual((corrupt_result["status"], corrupt_result["status_reason"]), ("unknown", "unknown"))

        # Missing compared success ref must not be reported as committed success.
        root5, state5, store5, repo5, cur5, boot5, prof5 = make_env("deploy-missing-ref")
        c5 = make_cand(store5, "c5")
        _write_tx(state5, sha1, {"phase": "committed", "target": sha1, "candidate": str(c5), "mode": "live"}, mtime=1000)
        cur5.symlink_to(c5); boot5.symlink_to(c5); prof5.symlink_to(c5)
        _write_repo(repo5, head_sha=sha1, fetch_sha=sha1, success_sha=None)
        missing_ref = collect_deployment_state(state5, profile_link=prof5, current_system=cur5, booted_system=boot5, repo_dir=repo5)
        self.assertIsNone(missing_ref["git_ref_commit"])
        self.assertEqual(missing_ref["commit"], sha1)
        self.assertEqual((missing_ref["status"], missing_ref["status_reason"]), ("unknown", "unknown"))
        (state5 / "pending.json").write_text(json.dumps({"phase": "committed", "target": sha1, "candidate": str(c5), "mode": "live"}), encoding="utf-8")
        pending_missing_ref = collect_deployment_state(state5, profile_link=prof5, current_system=cur5, booted_system=boot5, repo_dir=repo5)
        self.assertIsNone(pending_missing_ref["git_ref_commit"])
        self.assertEqual((pending_missing_ref["status"], pending_missing_ref["status_reason"]), ("unknown", "unknown"))

        # Summary and services detail share the same deployment verdict.
        cfg = HostAgentConfig.from_dict({
            "hostname": "deploy-01", "port": 8449,
            "tls": {"cert_file": str(self.root / "c.pem"), "key_file": str(self.root / "k.pem")},
            "access_control": {"allowed_ips": ["10.0.0.1"], "allowed_origins": ["http://127.0.0.1:8765"]},
            "dcg": {"enable": False},
            "monitoring": {"enable": True, "storage_dir": str(self.root / "summary-state")},
        })
        app = create_app(cfg, start_monitor_background=False)
        rt = app.state.monitor_runtime
        self.addCleanup(rt.stop)
        verdict = {
            "status": "warn", "status_reason": "target_blocked", "target_commit": sha2,
            "target_blocked": True, "commit": sha1, "commit_verified": True,
            "generation": 7, "blocked_count": 19,
        }
        rt.ctx.update_current("deployment", verdict)
        client = TestClient(app, client=("10.0.0.1", 50000))
        hdr = {"Origin": "http://127.0.0.1:8765"}
        summary = client.get("/api/v1/summary", headers=hdr).json()
        self.assertEqual(summary["deployment_status"], "warn")
        self.assertEqual(summary["deployment_status_reason"], "target_blocked")
        self.assertEqual(summary["deployment_target_commit"], sha2)
        self.assertIs(summary["deployment_target_blocked"], True)
        detail = client.get("/api/v1/services", headers=hdr).json()
        self.assertEqual(detail["deployment"]["status_reason"], "target_blocked")
        self.assertEqual(detail["deployment"]["target_commit"], sha2)
        self.assertIs(detail["deployment"]["target_blocked"], True)

    def test_deployment_event_ignores_historical_blocked_count(self):
        collector = ServiceStatusCollector()
        events = []

        class FakeStore:
            def record_event(self, **kwargs):
                events.append(kwargs)

        ctx = SimpleNamespace(
            config=SimpleNamespace(monitoring=SimpleNamespace(
                integrations={"nixos_deploy": {
                    "enable": True,
                    "state_dir": str(self.root / "event-state"),
                    "repo_dir": str(self.root / "event-repo"),
                    "profile_link": str(self.root / "event-profile"),
                }},
            )),
            tool=lambda name: None,
            store=FakeStore(),
            update_current=lambda section, data: None,
        )
        base = {
            "generation": 7, "status": "ok", "status_reason": "committed",
            "target_commit": "a" * 40, "target_blocked": False, "blocked_count": 1,
            "pending_phase": None, "pending_target": None, "latest_phase": "committed",
            "latest_target": "a" * 40, "commit": "a" * 40, "commit_verified": True,
        }
        with mock.patch("host_agent.collectors.services.query_deployment_service_active", return_value=None), \
             mock.patch("host_agent.collectors.services.collect_deployment_state", side_effect=lambda **kw: dict(base)):
            collector.collect_deployment(ctx)
            collector.collect_deployment(ctx)
            self.assertEqual(events, [])
            base["blocked_count"] = 19
            collector.collect_deployment(ctx)
            self.assertEqual(events, [])
            base["status"] = "warn"
            base["status_reason"] = "rolled_back"
            collector.collect_deployment(ctx)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["severity"], "warn")
            self.assertEqual(events[0]["details"]["status_reason"], "rolled_back")
            base["status"] = "error"
            base["status_reason"] = "rollback_failed"
            collector.collect_deployment(ctx)
            self.assertEqual(events[-1]["severity"], "error")

    def test_virtual_disk_model_rules_smart_and_hwmon_filtering(self):
        true_cases = [
            ("VMware Virtual NVMe Disk", None),
            ("VMware Virtual S", None),
            ("VMware, VMware Virtual S", None),
            ("VMware Virtual SATA Hard Drive", None),
            ("Amazon Elastic Block Store", None),
            ("Virtual disk", "VMware"),
            ("Virtual Disk", "Msft"),
            ("QEMU HARDDISK", None),
            ("QEMU NVMe Ctrl", None),
            ("Virtio Block Device", None),
            ("Msft Virtual Disk", None),
            ("VBOX HARDDISK", None),
            ("XENSRC PVDISK", None),
            ("Virtual HDD 0", None),
            ("Parallels Virtual Disk", None),
        ]
        for model, vendor in true_cases:
            self.assertTrue(is_virtual_disk(model, vendor), f"{model!r} / {vendor!r}")
        false_cases = [
            ("", "0x1af4"),
            (None, "0x1af4"),
            ("Virtual Disk", None),
            ("Disk", None),
            ("NVMe", None),
            ("Virtual", None),
            ("VMware Virtual S", "Samsung"),
            ("Samsung SSD 860 EVO", "Samsung"),
            ("WD PC SN740", "WD"),
        ]
        for model, vendor in false_cases:
            self.assertFalse(is_virtual_disk(model, vendor), f"{model!r} / {vendor!r}")
        self.assertFalse(is_virtual_disk_identity(["VMware Virtual S", "Samsung SSD 860"], "VMware"))

        # VMware NVMe 11759.0 SMART / 11758850 hwmon reproduction.
        vm_nvme = {
            "model_name": "VMware Virtual NVMe Disk",
            "smart_status": {"passed": True},
            "temperature": {"current": 11759.0},
            "nvme_smart_health_information_log": {
                "temperature": 11759,
                "temperature_sensors": [11759, 0],
                "percentage_used": 3,
                "data_units_written": 10,
                "power_cycles": 2,
                "power_on_hours": 100,
                "media_errors": 0,
            },
        }
        parsed_nvme = parse_smartctl_full(json.dumps(vm_nvme), 0)
        self.assertTrue(parsed_nvme["virtual"])
        self.assertIsNone(parsed_nvme["temp_c"])
        self.assertIsNone(parsed_nvme["max_temp_c"])
        self.assertEqual(parsed_nvme["nvme"]["temperature_sensors"], [])
        self.assertEqual(parsed_nvme["ssd_life_remaining_pct"], 97.0)
        self.assertEqual(parsed_nvme["total_written_bytes"], 10 * 512000.0)

        vm_ata = {
            "model_name": "VMware, VMware Virtual S",
            "smart_status": {"passed": True},
            "temperature": {"current": 35},
            "ata_smart_attributes": {"table": [
                {"id": 194, "name": "Temperature_Celsius", "value": 65, "worst": 50, "thresh": 0, "raw": {"value": 35, "string": "35 (Min/Max 20/50)"}},
                {"id": 190, "name": "Airflow_Temperature_Cel", "value": 60, "worst": 50, "thresh": 0, "raw": {"value": 35, "string": "35"}},
                {"id": 9, "name": "Power_On_Hours", "value": 95, "worst": 95, "thresh": 0, "raw": {"value": 1234, "string": "1234"}},
                {"id": 5, "name": "Reallocated_Sector_Ct", "value": 100, "worst": 100, "thresh": 10, "raw": {"value": 2, "string": "2"}},
            ]},
        }
        parsed_ata = parse_smartctl_full(json.dumps(vm_ata), 0, vendor="VMware")
        self.assertTrue(parsed_ata["virtual"])
        self.assertIsNone(parsed_ata["temp_c"])
        self.assertIsNone(parsed_ata["max_temp_c"])
        self.assertIsNone(parsed_ata["ata_attributes"]["194"]["raw"])
        self.assertIsNone(parsed_ata["ata_attributes"]["194"]["raw_string"])
        self.assertIsNone(parsed_ata["ata_attributes"]["190"]["raw"])
        self.assertEqual(parsed_ata["ata_attributes"]["09"]["raw"], 1234)
        self.assertEqual(parsed_ata["hdd"]["05"], 2.0)
        self.assertTrue(parsed_ata["passed"])

        # Real passthrough disk and empty-model VirtIO interface keep temperatures.
        real_data = json.loads(json.dumps(vm_ata))
        real_data["model_name"] = "Samsung SSD 860 EVO 500GB"
        real = parse_smartctl_full(json.dumps(real_data), 0, vendor="Samsung")
        self.assertFalse(real["virtual"])
        self.assertEqual(real["temp_c"], 35.0)
        self.assertEqual(real["max_temp_c"], 50.0)
        self.assertEqual(real["ata_attributes"]["194"]["raw"], 35)
        empty_model = parse_smartctl_full(json.dumps({
            "smart_status": {"passed": True},
            "temperature": {"current": 35},
        }), 0, vendor="0x1af4")
        self.assertFalse(empty_model["virtual"])
        self.assertEqual(empty_model["temp_c"], 35.0)

        # hwmon: virtual disk inputs (including 35C / 0C / 11758850) ignored; real + CPU kept.
        sys_root = self.root / "hwmon-sys"
        hm0 = sys_root / "class/hwmon/hwmon0"
        hm0.mkdir(parents=True)
        (hm0 / "name").write_text("nvme\n", encoding="utf-8")
        (hm0 / "temp1_input").write_text("35000\n", encoding="utf-8")
        (hm0 / "temp2_input").write_text("0\n", encoding="utf-8")
        (hm0 / "temp3_input").write_text("11758850\n", encoding="utf-8")
        nvme_dev = sys_root / "devices/pci/nvme/nvme0"
        nvme_dev.mkdir(parents=True)
        (nvme_dev / "model").write_text("VMware Virtual NVMe Disk\n", encoding="utf-8")
        (hm0 / "device").symlink_to(nvme_dev)
        hm1 = sys_root / "class/hwmon/hwmon1"
        hm1.mkdir(parents=True)
        (hm1 / "name").write_text("drivetemp\n", encoding="utf-8")
        (hm1 / "temp1_input").write_text("36000\n", encoding="utf-8")
        sda = sys_root / "devices/ata/block/sda"
        (sda / "device").mkdir(parents=True)
        (sda / "device/model").write_text("Samsung SSD 860 EVO\n", encoding="utf-8")
        (sda / "device/vendor").write_text("ATA\n", encoding="utf-8")
        (hm1 / "device").symlink_to(sda)
        hm2 = sys_root / "class/hwmon/hwmon2"
        hm2.mkdir(parents=True)
        (hm2 / "name").write_text("coretemp\n", encoding="utf-8")
        (hm2 / "temp1_input").write_text("51000\n", encoding="utf-8")
        (hm2 / "temp1_label").write_text("Package id 0\n", encoding="utf-8")
        cpu, sensors = read_cpu_temperatures(sys_root)
        chips = [s["chip"] for s in sensors]
        self.assertNotIn("nvme", chips)
        self.assertIn("drivetemp", chips)
        self.assertIn("coretemp", chips)
        self.assertEqual(cpu, 51.0)
        self.assertEqual(max(s["temp_c"] for s in sensors), 51.0)
        # Only virtual hwmon present -> no valid temperature -> null.
        sys_only_vm = self.root / "hwmon-only-vm"
        hm_vm = sys_only_vm / "class/hwmon/hwmon0"
        hm_vm.mkdir(parents=True)
        (hm_vm / "name").write_text("nvme\n", encoding="utf-8")
        (hm_vm / "temp1_input").write_text("35000\n", encoding="utf-8")
        vm_dev = sys_only_vm / "devices/nvme/nvme0"
        vm_dev.mkdir(parents=True)
        (vm_dev / "model").write_text("VMware Virtual NVMe Disk\n", encoding="utf-8")
        (hm_vm / "device").symlink_to(vm_dev)
        self.assertEqual(read_cpu_temperatures(sys_only_vm), (None, []))

    def test_history_disk_temperature_filtering_is_readonly(self):
        cfg = HostAgentConfig.from_dict({
            "hostname": "disk-01", "port": 8449,
            "tls": {"cert_file": str(self.root / "c.pem"), "key_file": str(self.root / "k.pem")},
            "access_control": {"allowed_ips": ["10.0.0.1"], "allowed_origins": ["http://127.0.0.1:8765"]},
            "dcg": {"enable": False},
            "monitoring": {
                "enable": True,
                "storage_dir": str(self.root / "disk-history-state"),
                "metrics": {"disk.temp_c": {"interval_sec": 5, "persist_tier": "1m"}},
            },
        })
        app = create_app(cfg, start_monitor_background=False)
        rt = app.state.monitor_runtime
        self.addCleanup(rt.stop)
        base = 1767225600
        # Inventory snapshots: sda was a VMware virtual disk, later reused by a real Samsung disk.
        rt.store.save_inventory_if_changed({
            "hostname": "disk-01",
            "disks": [
                {"name": "sda", "id": "serial:VM1", "model": "VMware Virtual S", "vendor": "VMware", "serial": "VM1"},
                {"name": "nvme0n1", "id": "wwn:naa.5000c500aabbccdd", "model": "Samsung SSD 970 EVO", "vendor": "Samsung", "serial": "S1", "wwn": "naa.5000c500aabbccdd"},
            ],
        }, captured_at=base)
        rt.store.save_inventory_if_changed({
            "hostname": "disk-01",
            "disks": [
                {"name": "sda", "id": "serial:PH1", "model": "Samsung SSD 860 EVO", "vendor": "Samsung", "serial": "PH1"},
                {"name": "nvme0n1", "id": "wwn:naa.5000c500aabbccdd", "model": "Samsung SSD 970 EVO", "vendor": "Samsung", "serial": "S1", "wwn": "naa.5000c500aabbccdd"},
            ],
        }, captured_at=base + 3600)
        rt.ctx.update_current("storage", {
            "ts": base + 7200,
            "smart": {
                "sda": {"device": "sda", "stable_id": "serial:PH1", "serial": "PH1", "model": "Samsung SSD 860 EVO", "vendor": "Samsung", "virtual": False},
                "nvme0n1": {"device": "nvme0n1", "stable_id": "wwn:naa.5000c500aabbccdd", "serial": "S1", "model": "Samsung SSD 970 EVO", "vendor": "Samsung", "virtual": False},
            },
        })
        # Virtual stable ID and legacy device label series plus real disk + other metric.
        rt.aggregator.record("disk.temp_c", {"disk": "serial:VM1"}, base + 10, 35.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("disk.temp_c", {"dev": "sda"}, base + 10, 35.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("disk.temp_c", {"disk": "serial:PH1"}, base + 10, 40.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("disk.temp_c", {"disk": "serial:VM1"}, base + 3610, 36.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("disk.temp_c", {"dev": "sda"}, base + 3610, 41.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("disk.temp_c", {"disk": "serial:PH1"}, base + 3610, 41.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("disk.temp_c", {"disk": "unknown-legacy"}, base + 10, 30.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("cpu.total_pct", None, base + 10, 11.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.record("cpu.total_pct", None, base + 3610, 12.0, persist_tier="1m", interval_sec=5)
        # Raw ring points for the 30m window.
        now = int(time.time())
        for ts in (now - 120, now - 110):
            rt.ring.append("disk.temp_c", {"disk": "serial:VM1"}, ts, 35.0, interval_sec=5)
            rt.ring.append("disk.temp_c", {"disk": "serial:PH1"}, ts, 40.0, interval_sec=5)
            rt.ring.append("cpu.total_pct", None, ts, 20.0, interval_sec=5)
        rt.aggregator.flush_completed(base + 7200, force_all=True)

        def db_dump():
            conn = sqlite3.connect(str(rt.store.db_path))
            try:
                tables = ["metric_series", "samples_1m", "samples_5m", "samples_1h", "samples_1d", "inventory_snapshots", "events"]
                return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables}
            finally:
                conn.close()

        before = db_dump()
        client = TestClient(app, client=("10.0.0.1", 50000))
        hdr = {"Origin": "http://127.0.0.1:8765"}

        # /api/v1/series filters virtual ring and persisted series.
        series_resp = client.get("/api/v1/series", headers=hdr).json()
        persisted_labels = [s["labels"] for s in series_resp["persisted"] if s["metric"] == "disk.temp_c"]
        ring_labels = [s["labels"] for s in series_resp["ring"] if s["metric"] == "disk.temp_c"]
        self.assertNotIn({"disk": "serial:VM1"}, persisted_labels)
        self.assertIn({"disk": "serial:PH1"}, persisted_labels)
        self.assertIn({"disk": "unknown-legacy"}, persisted_labels)
        self.assertNotIn({"disk": "serial:VM1"}, ring_labels)
        self.assertIn({"disk": "serial:PH1"}, ring_labels)

        # Raw query: virtual series gone, real + cpu aligned.
        raw = client.get(
            f"/api/v1/metrics?metrics=disk.temp_c,cpu.total_pct&start={now - 300}&end={now}&resolution=raw",
            headers=hdr,
        ).json()
        raw_keys = list(raw["series"].keys())
        self.assertFalse(any("serial:VM1" in k for k in raw_keys))
        self.assertTrue(any("serial:PH1" in k for k in raw_keys))
        self.assertIn("cpu.total_pct", raw["series"])
        self.assertEqual(len(raw["timestamps"]), 2)
        self.assertEqual(raw["series"]["cpu.total_pct"]["val"], [20.0, 20.0])

        # Persisted 1m query: stable virtual gone, exact-label query gone, real + cpu aligned.
        persisted = client.get(
            f"/api/v1/metrics?metrics=disk.temp_c,cpu.total_pct&start={base}&end={base + 7200}&resolution=1m&aggs=avg,max",
            headers=hdr,
        ).json()
        keys = list(persisted["series"].keys())
        self.assertFalse(any("serial:VM1" in k for k in keys))
        self.assertTrue(any("serial:PH1" in k for k in keys))
        self.assertTrue(any("unknown-legacy" in k for k in keys))
        self.assertIn("cpu.total_pct", persisted["series"])
        # Reused device name: first bucket virtual filtered, second physical kept.
        sda_key = next(k for k in keys if '"dev":"sda"' in k)
        sda_avg = persisted["series"][sda_key]["avg"]
        self.assertIsNone(sda_avg[0])
        self.assertEqual(sda_avg[1], 41.0)
        # Timestamp alignment preserved by other metrics.
        self.assertEqual(len(persisted["timestamps"]), 2)
        self.assertEqual(persisted["series"]["cpu.total_pct"]["avg"], [11.0, 12.0])
        exact = client.get(
            f"/api/v1/metrics?metrics=disk.temp_c%7C%7B%22disk%22%3A%22serial%3AVM1%22%7D&start={base}&end={base + 7200}&resolution=1m",
            headers=hdr,
        ).json()
        self.assertEqual(exact["series"], {})
        # auto resolution (span 7200 -> 1m) and coarser tiers keep filtering.
        for res in ("auto", "5m", "1h", "1d"):
            resp = client.get(
                f"/api/v1/metrics?metrics=disk.temp_c&start={base}&end={base + 7200}&resolution={res}",
                headers=hdr,
            ).json()
            self.assertFalse(any("serial:VM1" in k for k in resp["series"].keys()), res)

        after = db_dump()
        self.assertEqual(before, after)


    def test_history_filter_only_loads_inventory_for_disk_temp_queries(self):
        cfg = HostAgentConfig.from_dict({
            "hostname": "perf-01", "port": 8449,
            "tls": {"cert_file": str(self.root / "c.pem"), "key_file": str(self.root / "k.pem")},
            "access_control": {"allowed_ips": ["10.0.0.1"], "allowed_origins": ["http://127.0.0.1:8765"]},
            "dcg": {"enable": False},
            "monitoring": {
                "enable": True,
                "storage_dir": str(self.root / "perf-history-state"),
                "metrics": {"cpu.total_pct": {"interval_sec": 5, "persist_tier": "1m"}},
            },
        })
        app = create_app(cfg, start_monitor_background=False)
        rt = app.state.monitor_runtime
        self.addCleanup(rt.stop)
        now = int(time.time())
        rt.ring.append("cpu.total_pct", None, now - 10, 50.0, interval_sec=5)
        rt.aggregator.record("cpu.total_pct", None, now - 10, 50.0, persist_tier="1m", interval_sec=5)
        rt.aggregator.flush_completed(now + 60, force_all=True)
        client = TestClient(app, client=("10.0.0.1", 50000))
        hdr = {"Origin": "http://127.0.0.1:8765"}

        with mock.patch.object(
            rt.store,
            "list_inventory_snapshots",
            wraps=rt.store.list_inventory_snapshots,
        ) as snapshots:
            raw = client.get(
                f"/api/v1/metrics?metrics=cpu.total_pct&start={now - 300}&end={now}&resolution=raw",
                headers=hdr,
            )
            self.assertEqual(raw.status_code, 200)
            persisted = client.get(
                f"/api/v1/metrics?metrics=cpu.total_pct&start={now - 300}&end={now}&resolution=1m",
                headers=hdr,
            )
            self.assertEqual(persisted.status_code, 200)
            listed = client.get("/api/v1/series", headers=hdr)
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(snapshots.call_count, 0)

            rt.ring.append("disk.temp_c", {"disk": "serial:V"}, now - 5, 35.0, interval_sec=5)
            disk_resp = client.get(
                f"/api/v1/metrics?metrics=disk.temp_c&start={now - 300}&end={now}&resolution=raw",
                headers=hdr,
            )
            self.assertEqual(disk_resp.status_code, 200)
            self.assertEqual(snapshots.call_count, 1)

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
