"""Background monitoring scheduler isolated from FastAPI request handling."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from ..aggregation import AggregationEngine, CounterTracker
from ..storage import MemoryRingBuffer, SqliteHistoryStore
from .base import CollectorContext, RateLimitedLogger, TickSnapshot
from .inventory import collect_full_inventory
from .roles import register_role_collectors
from .services import ServiceStatusCollector, read_unit_cgroup_resources
from .system import SystemCollector

TupleHook = tuple[str, float, Callable]


class MonitorRuntime:
    """Owns RAM ring buffer, SQLite WAL store, aggregation engine, and isolated background threads."""

    def __init__(self, config, *, start_background: bool = True):
        self.config = config
        self.mcfg = config.monitoring
        self._start_background = start_background and self.mcfg.enable

        budget_bytes = int(max(0.5, float(self.mcfg.memory_budget_mb)) * 1024 * 1024)
        self.ring = MemoryRingBuffer(max_bytes=budget_bytes)
        db_path = Path(self.mcfg.storage_dir) / "monitor.db"
        self.store = SqliteHistoryStore(db_path, cache_kb=self.mcfg.sqlite_cache_kb)
        self.aggregator = AggregationEngine(self.store, self.ring)
        self.counters = CounterTracker()
        self.logger = RateLimitedLogger(interval_sec=600.0)
        self.ctx = CollectorContext(
            config=config,
            counters=self.counters,
            aggregator=self.aggregator,
            store=self.store,
            logger=self.logger,
        )

        self.system_collector = SystemCollector()
        self.service_collector = ServiceStatusCollector()
        self._role_fast_hooks: List[TupleHook] = []
        self._role_slow_hooks: List[TupleHook] = []
        self._inventory_hook: Optional[Callable[[CollectorContext], Dict[str, Any]]] = collect_full_inventory

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._slow_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="monitor-slow")
        self._slow_inflight: Dict[str, bool] = {}
        self._slow_lock = threading.Lock()
        self._last_run: Dict[str, float] = {}
        self._last_flush_mono = 0.0
        self._last_rollup_mono = 0.0
        self._inventory_hash: Optional[str] = None
        self._started = False

        register_role_collectors(self)

    def register_fast_hook(self, name: str, interval_sec: float, fn: Callable[[CollectorContext, TickSnapshot], None]) -> None:
        self._role_fast_hooks.append((name, max(1.0, float(interval_sec)), fn))

    def register_slow_hook(self, name: str, interval_sec: float, fn: Callable[[CollectorContext], None]) -> None:
        self._role_slow_hooks.append((name, max(5.0, float(interval_sec)), fn))

    def start(self) -> None:
        if self._started or not self._start_background:
            return
        self._started = True
        self._stop_event.clear()

        snap = TickSnapshot(time.time(), time.monotonic())
        boot_id = snap.boot_id()
        if boot_id:
            prev_boot = self.store.get_meta("last_boot_id")
            if prev_boot is not None and prev_boot != boot_id:
                self.store.record_event(
                    category="system",
                    severity="warn",
                    source=self.config.hostname,
                    event_type="host_reboot",
                    message=f"Host reboot detected ({prev_boot[:8]} -> {boot_id[:8]})",
                    details={"prev_boot_id": prev_boot, "boot_id": boot_id},
                )
            self.store.set_meta("last_boot_id", boot_id)

        self._submit_slow("startup_rollup", lambda: self.aggregator.run_rollups_and_retention(time.time()))
        if self._inventory_hook is not None:
            self._submit_slow("inventory", self._run_inventory)

        self._thread = threading.Thread(target=self._loop, name="monitor-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._started:
            self._stop_event.set()
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=3.0)
            self._started = False
        try:
            self.aggregator.flush_completed(time.time(), force_all=True)
        except Exception:
            pass
        self._slow_pool.shutdown(wait=False, cancel_futures=True)
        self.store.close()

    def _submit_slow(self, task_name: str, fn: Callable[[], Any]) -> None:
        with self._slow_lock:
            if self._slow_inflight.get(task_name):
                return
            self._slow_inflight[task_name] = True

        def _wrapped() -> None:
            try:
                fn()
            except Exception as exc:
                self.logger.error(f"slow:{task_name}", "task failed: %s", exc)
            finally:
                with self._slow_lock:
                    self._slow_inflight[task_name] = False

        try:
            self._slow_pool.submit(_wrapped)
        except RuntimeError:
            with self._slow_lock:
                self._slow_inflight[task_name] = False

    def _interval_for(self, metric_names: List[str], default: float) -> float:
        intervals = [
            float(self.mcfg.metrics[m]["interval_sec"])
            for m in metric_names
            if m in self.mcfg.metrics
        ]
        return max(1.0, min(intervals)) if intervals else default

    def _due(self, name: str, interval_sec: float, mono: float) -> bool:
        last = self._last_run.get(name)
        if last is None or (mono - last) >= interval_sec:
            self._last_run[name] = mono
            return True
        return False

    def _run_inventory(self) -> None:
        if self._inventory_hook is None:
            return
        payload = self._inventory_hook(self.ctx)
        changed, content_hash, diff_summary = self.store.save_inventory_if_changed(payload)
        self._inventory_hash = content_hash
        if changed and diff_summary != ["initial_snapshot"]:
            self.store.record_event(
                category="system",
                severity="info",
                source=self.config.hostname,
                event_type="inventory_changed",
                message=f"Hardware or system inventory changed: {', '.join(diff_summary[:6])}",
                details={"content_hash": content_hash, "changes": diff_summary},
            )

    def tick_once(self, ts: Optional[float] = None, mono: Optional[float] = None) -> None:
        now_ts = time.time() if ts is None else ts
        now_mono = time.monotonic() if mono is None else mono
        snap = TickSnapshot(now_ts, now_mono)

        cpu_iv = self._interval_for(["cpu.total_pct", "cpu.core_pct", "cpu.softirq_pct", "cpu.steal_pct"], 5.0)
        if self._due("cpu", cpu_iv, now_mono):
            self.system_collector.collect_cpu(self.ctx, snap)

        mem_iv = self._interval_for(["mem.used_bytes", "mem.used_pct", "swap.used_bytes"], 10.0)
        if self._due("mem", mem_iv, now_mono):
            self.system_collector.collect_memory(self.ctx, snap)

        disk_iv = self._interval_for(
            ["disk.total_read_bps", "disk.dev_read_bps", "disk.dev_read_iops", "disk.dev_await_ms"],
            5.0,
        )
        if self._due("disk", disk_iv, now_mono):
            self.system_collector.collect_disk(self.ctx, snap)

        net_iv = self._interval_for(
            ["net.total_rx_bps", "net.iface_rx_bps", "net.public_rx_bps", "net.iface_errors"],
            5.0,
        )
        if self._due("net", net_iv, now_mono):
            self.system_collector.collect_network(self.ctx, snap)

        load_iv = self._interval_for(["system.load1", "psi.cpu_some_pct", "psi.mem_some_pct", "psi.io_some_pct"], 30.0)
        if self._due("load_psi", load_iv, now_mono):
            self.system_collector.collect_load_and_psi(self.ctx, snap)

        temp_iv = self._interval_for(["temp.cpu_c"], 30.0)
        if self._due("temp", temp_iv, now_mono):
            self.system_collector.collect_temperatures(self.ctx, snap)

        fs_iv = self._interval_for(["fs.used_bytes", "fs.used_pct"], 300.0)
        if self._due("fs", fs_iv, now_mono):
            self.system_collector.collect_filesystems(self.ctx, snap)

        for name, interval, fn in self._role_fast_hooks:
            if self._due(f"fast:{name}", interval, now_mono):
                try:
                    fn(self.ctx, snap)
                except Exception as exc:
                    self.logger.error(f"fast:{name}", "collector error: %s", exc)

        svc_iv = float(self.mcfg.collectors.get("services", {}).get("interval_sec", 30.0))
        if self._due("systemd", svc_iv, now_mono):
            self._submit_slow(
                "systemd",
                lambda: self.service_collector.collect_systemd(self.ctx, interval_sec=svc_iv),
            )

        if (self.mcfg.integrations.get("nixos_deploy") or {}).get("enable"):
            dep_iv = float(self.mcfg.collectors.get("deployment", {}).get("interval_sec", 60.0))
            if self._due("deployment", dep_iv, now_mono):
                self._submit_slow("deployment", lambda: self.service_collector.collect_deployment(self.ctx))

        if self.mcfg.integrations.get("acme_dir"):
            acme_iv = float(self.mcfg.collectors.get("acme", {}).get("interval_sec", 86400.0))
            if self._due("acme", acme_iv, now_mono):
                self._submit_slow("acme", lambda: self.service_collector.collect_acme(self.ctx))

        inv_iv = float(self.mcfg.collectors.get("inventory", {}).get("interval_sec", 86400.0))
        if self._inventory_hook is not None and self._due("inventory", inv_iv, now_mono):
            self._submit_slow("inventory", self._run_inventory)

        for name, interval, fn in self._role_slow_hooks:
            if self._due(f"slow:{name}", interval, now_mono):
                self._submit_slow(name, lambda f=fn: f(self.ctx))

        if now_mono - self._last_flush_mono >= 60.0:
            self._last_flush_mono = now_mono
            self._submit_slow("flush", lambda t=now_ts: self.aggregator.flush_completed(t))

        if now_mono - self._last_rollup_mono >= 900.0:
            self._last_rollup_mono = now_mono
            self._submit_slow("rollup", lambda t=now_ts: self.aggregator.run_rollups_and_retention(t))

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.tick_once(time.time(), started)
            except Exception as exc:
                self.logger.error("scheduler_tick", "tick error: %s", exc)
            elapsed = time.monotonic() - started
            self._stop_event.wait(max(0.05, 1.0 - elapsed))

    def build_summary(self, *, dcg_service=None) -> Dict[str, Any]:
        cur = self.ctx.snapshot_current()
        cpu = cur.get("cpu") or {}
        mem = cur.get("memory") or {}
        fs = cur.get("filesystems") or {}
        net = cur.get("network") or {}
        temps = cur.get("temperatures") or {}
        systemd = cur.get("systemd") or {}
        deployment = cur.get("deployment") or {}
        storage_role = cur.get("storage") or {}
        desktop_role = cur.get("desktop") or {}

        temp_vals = []
        if temps.get("max_c") is not None:
            temp_vals.append(float(temps["max_c"]))
        if storage_role.get("max_disk_temp_c") is not None:
            temp_vals.append(float(storage_role["max_disk_temp_c"]))
        if desktop_role.get("gpu_temp_c") is not None:
            temp_vals.append(float(desktop_role["gpu_temp_c"]))
        max_temp = round(max(temp_vals), 2) if temp_vals else None

        storage_used = fs.get("storage_used_bytes")
        storage_eff = fs.get("storage_effective_bytes")
        if storage_role.get("pools"):
            zfs_used = sum(p.get("alloc_bytes", 0) for p in storage_role["pools"] if p.get("alloc_bytes") is not None)
            zfs_eff = sum(p.get("size_bytes", 0) for p in storage_role["pools"] if p.get("size_bytes") is not None)
            non_zfs_used = sum(
                m["used_bytes"] for m in fs.get("mounts", [])
                if m.get("counts_toward_global_capacity") and m.get("fstype") != "zfs"
            )
            non_zfs_eff = sum(
                m["effective_bytes"] for m in fs.get("mounts", [])
                if m.get("counts_toward_global_capacity") and m.get("fstype") != "zfs"
            )
            storage_used = zfs_used + non_zfs_used
            storage_eff = zfs_eff + non_zfs_eff

        dcg_pending = None
        dcg_active = None
        if dcg_service is not None and self.config.dcg.enable:
            try:
                q = dcg_service.list_queue()
                dcg_pending = len(q.get("pending", []))
                dcg_active = len(q.get("active", []))
            except Exception:
                dcg_pending = 0
                dcg_active = 0

        inv_hash = self._inventory_hash
        if inv_hash is None:
            latest_inv = self.store.get_latest_inventory()
            if latest_inv:
                inv_hash = latest_inv["content_hash"]
                self._inventory_hash = inv_hash

        snap = TickSnapshot(time.time(), time.monotonic())
        return {
            "hostname": self.config.hostname,
            "host_class": self.mcfg.host_class,
            "parent_host": self.mcfg.parent_host,
            "location": self.mcfg.location,
            "zone": self.mcfg.zone,
            "profiles": list(self.mcfg.profiles),
            "dcg_enabled": self.config.dcg.enable,
            "uptime_sec": snap.uptime_sec(),
            "cpu_cores": cpu.get("cores"),
            "cpu_pct": cpu.get("total_pct"),
            "mem_used_bytes": mem.get("used_bytes"),
            "mem_total_bytes": mem.get("total_bytes"),
            "mem_used_pct": mem.get("used_pct"),
            "storage_used_bytes": storage_used,
            "storage_effective_bytes": storage_eff,
            "public_rx_bps": net.get("public_rx_bps"),
            "public_tx_bps": net.get("public_tx_bps"),
            "total_rx_bps": net.get("total_rx_bps"),
            "total_tx_bps": net.get("total_tx_bps"),
            "max_temp_c": max_temp,
            "min_ssd_life_pct": storage_role.get("min_ssd_life_pct"),
            "services_ok": systemd.get("ok_count"),
            "services_failed": systemd.get("failed_count"),
            "deployment_status": deployment.get("status"),
            "deployment_status_reason": deployment.get("status_reason"),
            "deployment_generation": deployment.get("generation"),
            "deployment_commit": deployment.get("commit"),
            "deployment_target_commit": deployment.get("target_commit"),
            "deployment_target_blocked": deployment.get("target_blocked"),
            "inventory_hash": inv_hash,
            "dcg_pending_count": dcg_pending,
            "dcg_active_count": dcg_active,
            "agent_stats": {
                "ring": self.ring.stats(),
                "db_bytes": self.store.db_size_bytes(),
            },
            "ts": datetime.now(timezone.utc).isoformat(),
        }

    def build_services_detail(self, *, include_resources: bool = False) -> Dict[str, Any]:
        cur = self.ctx.snapshot_current()
        systemd = dict(cur.get("systemd") or {"available": False, "units": [], "timers": []})
        if include_resources and systemd.get("units"):
            enriched = []
            for u in systemd["units"]:
                item = dict(u)
                item["resources"] = read_unit_cgroup_resources(u.get("cgroup", ""))
                enriched.append(item)
            systemd["units"] = enriched
        return {
            "hostname": self.config.hostname,
            "systemd": systemd,
            "deployment": cur.get("deployment"),
            "acme": cur.get("acme"),
            "dedicated": {
                "gateway": cur.get("gateway"),
                "storage": cur.get("storage"),
                "compute": cur.get("compute"),
                "proxy": cur.get("proxy"),
                "desktop": cur.get("desktop"),
                "iot": cur.get("iot"),
            },
            "ts": datetime.now(timezone.utc).isoformat(),
        }
