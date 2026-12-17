"""Compute role collector: Nix build tasks/resources and accurate Nix Store SQLite narSize."""

import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional

from ..base import CollectorContext, TickSnapshot, read_text_safe


def query_nix_store_bytes(db_path: Path = Path("/nix/var/nix/db/db.sqlite")) -> Optional[int]:
    """Accurately measure /nix/store size via read-only Nix DB ValidPaths.narSize (never statvfs)."""
    if not db_path.is_file():
        return None
    conn = None
    try:
        uri = f"file:{db_path}?mode=ro&immutable=0"
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute("SELECT COALESCE(SUM(narSize), 0) FROM ValidPaths").fetchone()
        if row is None or row[0] is None:
            return None
        return int(row[0])
    except (sqlite3.Error, OSError):
        return None
    finally:
        if conn is not None:
            conn.close()


def scan_nix_build_processes(proc_root: Path = Path("/proc")) -> Dict[str, Any]:
    """Scan /proc for active Nix build workers (nixbld* UIDs or nix-daemon builder cgroup) without subprocesses."""
    jobs = 0
    total_rss_bytes = 0
    total_cpu_jiffies = 0
    clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096

    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return {"jobs": 0, "mem_bytes": 0, "cpu_jiffies": 0, "clk_tck": clk_tck}

    for p in entries:
        if not p.name.isdigit():
            continue
        cgroup = read_text_safe(p / "cgroup") or ""
        cmdline = read_text_safe(p / "cmdline") or ""
        is_nix_builder = (
            "nix-daemon.service" in cgroup
            and ("nix-build" in cmdline or "builder" in cmdline or "nixbld" in cgroup or "--daemon" not in cmdline)
        )
        if not is_nix_builder:
            continue
        # 排除 nix-daemon 自身常驻守护进程
        if "nix-daemon" in cmdline and "--daemon" in cmdline:
            continue
        jobs += 1
        statm = read_text_safe(p / "statm")
        if statm:
            parts = statm.split()
            if len(parts) >= 2 and parts[1].isdigit():
                total_rss_bytes += int(parts[1]) * page_size
        stat = read_text_safe(p / "stat")
        if stat and ")" in stat:
            after = stat.rsplit(")", 1)[1].split()
            if len(after) >= 13:
                try:
                    total_cpu_jiffies += int(after[11]) + int(after[12])
                except ValueError:
                    pass

    return {
        "jobs": jobs,
        "mem_bytes": total_rss_bytes,
        "cpu_jiffies": total_cpu_jiffies,
        "clk_tck": clk_tck,
    }


class ComputeCollector:
    """Remote build and Nix store collector."""

    def __init__(self, nix_db_path: Path = Path("/nix/var/nix/db/db.sqlite")):
        self._nix_db_path = nix_db_path
        self._last_jobs = 0

    def collect_builds(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        info = scan_nix_build_processes(snap.proc_root)
        jobs = info["jobs"]
        mem_bytes = info["mem_bytes"]

        d_jiffies, dt, _ = ctx.counters.update(
            "compute:nix_build_jiffies", float(info["cpu_jiffies"]), snap.mono, boot_id=snap.boot_id()
        )
        cpu_pct: Optional[float] = None
        if d_jiffies is not None and dt and dt > 0:
            cpu_pct = max(0.0, (d_jiffies / float(info["clk_tck"])) / dt * 100.0)
        elif jobs == 0:
            cpu_pct = 0.0

        ctx.record_metric("nix.build_jobs", float(jobs), snap.ts)
        ctx.record_metric("nix.build_mem_bytes", float(mem_bytes), snap.ts)
        if cpu_pct is not None:
            ctx.record_metric("nix.build_cpu_pct", cpu_pct, snap.ts)

        if self._last_jobs > 0 and jobs == 0:
            ctx.store.record_event(
                category="build",
                severity="info",
                source="nix-daemon",
                event_type="build_batch_completed",
                message="本地 Nix 构建任务队列已清空",
                details={"prev_jobs": self._last_jobs},
                ts=int(snap.ts),
            )
        self._last_jobs = jobs

        ctx.patch_current("compute", {
            "build_jobs": jobs,
            "build_mem_bytes": mem_bytes,
            "build_cpu_pct": round(cpu_pct, 2) if cpu_pct is not None else None,
            "ts": int(snap.ts),
        })

    def collect_nix_store(self, ctx: CollectorContext) -> None:
        now = time.time()
        store_bytes = query_nix_store_bytes(self._nix_db_path)
        if store_bytes is not None:
            ctx.record_metric("nix.store_bytes", float(store_bytes), now)
        ctx.patch_current("compute", {
            "nix_store_bytes": store_bytes,
            "ts": int(now),
        })


def parse_virsh_dominfo(text: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        k, v = [p.strip() for p in line.split(":", 1)]
        if k == "State":
            out["state"] = v
        elif k == "CPU(s)":
            try:
                out["vcpu"] = int(v)
            except ValueError:
                pass
        elif k in ("Max memory", "Used memory"):
            m = re.match(r"^(\d+)", v)
            if m:
                out["memory_bytes" if k == "Max memory" else "memory_used_bytes"] = int(m.group(1)) * 1024
    return out


def parse_incus_list(data: Any) -> List[Dict[str, Any]]:
    vms: List[Dict[str, Any]] = []
    if not isinstance(data, list):
        return vms
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not name:
            continue
        state = item.get("status") or (item.get("state") or {}).get("status") or "unknown"
        st = item.get("state") or {}
        cpu = st.get("cpu") or {}
        mem = st.get("memory") or {}
        vms.append({
            "name": name,
            "state": state,
            "vcpu": cpu.get("number") if isinstance(cpu, dict) else None,
            "memory_bytes": mem.get("usage") if isinstance(mem, dict) else None,
            "memory_peak_bytes": mem.get("usage_peak") if isinstance(mem, dict) else None,
            "backend": "incus",
        })
    return vms


class ComputeVmCollector:
    """Read-only VM inventory for libvirt or Incus when the backend is present."""

    def collect(self, ctx: CollectorContext) -> None:
        now = time.time()
        backend = None
        vms: List[Dict[str, Any]] = []
        virsh = ctx.tool("virsh")
        if virsh:
            rc, out, _ = run_readonly_cmd([virsh, "list", "--all", "--name"], timeout=4.0)
            if rc == 0:
                backend = "libvirt"
                for name in [l.strip() for l in out.splitlines() if l.strip()]:
                    rc_i, info, _ = run_readonly_cmd([virsh, "dominfo", name], timeout=3.0)
                    parsed = parse_virsh_dominfo(info) if rc_i == 0 else {}
                    vms.append({
                        "name": name,
                        "state": parsed.get("state") or "unknown",
                        "vcpu": parsed.get("vcpu"),
                        "memory_bytes": parsed.get("memory_bytes"),
                        "memory_used_bytes": parsed.get("memory_used_bytes"),
                        "backend": "libvirt",
                    })
        if backend is None:
            incus = ctx.tool("incus")
            if incus:
                rc, out, _ = run_readonly_cmd([incus, "list", "--format", "json"], timeout=4.0)
                if rc == 0 and out.strip():
                    try:
                        data = json.loads(out)
                    except ValueError:
                        data = None
                    if isinstance(data, list):
                        backend = "incus"
                        vms = parse_incus_list(data)
        ctx.patch_current("compute", {
            "vms": vms,
            "vms_backend": backend,
            "vms_available": backend is not None,
            "ts": int(now),
        })
