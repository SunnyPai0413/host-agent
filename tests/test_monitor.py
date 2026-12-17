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
from host_agent.collectors.services import collect_deployment_state, collect_listening_sockets
from host_agent.collectors.roles.proxy import parse_mihomo_proxies
from host_agent.collectors.roles.compute import parse_virsh_dominfo
from host_agent.collectors.inventory import read_os_release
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
