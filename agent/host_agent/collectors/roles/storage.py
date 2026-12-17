"""Storage role collector: ZFS ARC/Pool/Scrub and standby-safe SMART/NVMe health."""

import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional

from ..base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd


def parse_zfs_arcstats(proc_root: Path = Path("/proc")) -> Optional[Dict[str, float]]:
    txt = read_text_safe(proc_root / "spl/kstat/zfs/arcstats")
    if not txt:
        return None
    kv: Dict[str, int] = {}
    for line in txt.splitlines()[2:]:
        parts = line.split()
        if len(parts) >= 3 and parts[2].isdigit():
            kv[parts[0]] = int(parts[2])
    size = kv.get("size")
    hits = kv.get("hits")
    misses = kv.get("misses")
    if size is None:
        return None
    total = (hits or 0) + (misses or 0)
    hit_pct = (hits / total * 100.0) if (hits is not None and total > 0) else None
    return {
        "arc_bytes": float(size),
        "arc_max_bytes": float(kv.get("c_max", 0)) if "c_max" in kv else None,
        "hits": float(hits or 0),
        "misses": float(misses or 0),
        "hit_pct": hit_pct,
    }


def parse_zfs_pool_kstat_io(pool_name: str, proc_root: Path = Path("/proc")) -> Optional[Dict[str, int]]:
    """Read ZFS pool cumulative read/write bytes directly from procfs kstat (zero subprocesses)."""
    txt = read_text_safe(proc_root / "spl/kstat/zfs" / pool_name / "io")
    if not txt:
        return None
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    if len(lines) < 3:
        return None
    headers = lines[1].split()
    values = lines[2].split()
    if len(headers) != len(values):
        return None
    row = {h: int(v) for h, v in zip(headers, values) if v.isdigit()}
    if "nread" in row and "nwritten" in row:
        return {"nread": row["nread"], "nwritten": row["nwritten"]}
    return None


def parse_smartctl_json(raw_json: str, rc: int) -> Dict[str, Any]:
    """Parse smartctl -n standby -j output; standby bit (rc & 2) means HDD is sleeping."""
    if rc != -1 and (rc & 2) != 0:
        return {"state": "sleeping", "woken": False}
    try:
        data = json.loads(raw_json)
    except ValueError:
        return {"state": "unavailable"}

    passed = (data.get("smart_status") or {}).get("passed")
    temp_c = (data.get("temperature") or {}).get("current")
    power_on_hours = (data.get("power_on_time") or {}).get("hours")

    ssd_life_remaining = None
    total_written_bytes = None
    smart_errors = 0

    nvme_log = data.get("nvme_smart_health_information_log")
    if isinstance(nvme_log, dict):
        if "percentage_used" in nvme_log:
            ssd_life_remaining = max(0.0, min(100.0, 100.0 - float(nvme_log["percentage_used"])))
        if "data_units_written" in nvme_log:
            # NVMe 规范：1 data unit = 512,000 bytes
            total_written_bytes = float(nvme_log["data_units_written"]) * 512000.0
        if "temperature" in nvme_log and temp_c is None:
            temp_c = float(nvme_log["temperature"])
        if "power_on_hours" in nvme_log and power_on_hours is None:
            power_on_hours = float(nvme_log["power_on_hours"])
        smart_errors += int(nvme_log.get("media_errors", 0))

    ata_table = (data.get("ata_smart_attributes") or {}).get("table") or []
    for attr in ata_table:
        aid = attr.get("id")
        raw_val = (attr.get("raw") or {}).get("value")
        val = attr.get("value")
        if aid in (5, 187, 197, 198) and isinstance(raw_val, int):
            smart_errors += raw_val
        elif aid in (231, 233) and isinstance(val, (int, float)) and ssd_life_remaining is None:
            ssd_life_remaining = max(0.0, min(100.0, float(val)))
        elif aid == 241 and isinstance(raw_val, int) and total_written_bytes is None:
            total_written_bytes = float(raw_val) * 512.0

    return {
        "state": "active",
        "passed": passed,
        "temp_c": float(temp_c) if temp_c is not None else None,
        "ssd_life_remaining_pct": ssd_life_remaining,
        "total_written_bytes": total_written_bytes,
        "power_on_hours": float(power_on_hours) if power_on_hours is not None else None,
        "smart_errors_raw": smart_errors,
    }


def parse_zpool_scrub(status_stdout: str) -> Dict[str, Any]:
    pools: Dict[str, Dict[str, Any]] = {}
    cur_pool = None
    for line in status_stdout.splitlines():
        s = line.strip()
        if s.startswith("pool:"):
            cur_pool = s.split(":", 1)[1].strip()
            pools[cur_pool] = {"state": None, "scan": None, "scrub_in_progress": False}
        elif cur_pool:
            if s.startswith("state:"):
                pools[cur_pool]["state"] = s.split(":", 1)[1].strip()
            elif s.startswith("scan:"):
                scan_txt = s.split(":", 1)[1].strip()
                pools[cur_pool]["scan"] = scan_txt
                pools[cur_pool]["scrub_in_progress"] = "in progress" in scan_txt.lower()
    return pools


class StorageCollector:
    """ZFS pool/ARC/scrub and standby-safe SMART/NVMe collector."""

    def __init__(self):
        self._last_pool_health: Dict[str, str] = {}
        self._last_scrub_active: Dict[str, bool] = {}
        self._last_arc_ts = 0.0

    def collect_zfs_fast(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        # 1. ZFS Pool 吞吐（纯 procfs kstat，5s 一次零子进程）
        zfs_dir = snap.proc_root / "spl/kstat/zfs"
        if not zfs_dir.is_dir():
            return
        pool_io: Dict[str, Any] = {}
        for entry in sorted(zfs_dir.iterdir()):
            if not entry.is_dir() or not (entry / "io").is_file():
                continue
            pname = entry.name
            io_vals = parse_zfs_pool_kstat_io(pname, snap.proc_root)
            if not io_vals:
                continue
            dr, dt_r, _ = ctx.counters.update(f"zfs:{pname}:read", float(io_vals["nread"]), snap.mono, boot_id=snap.boot_id())
            dw, dt_w, _ = ctx.counters.update(f"zfs:{pname}:write", float(io_vals["nwritten"]), snap.mono, boot_id=snap.boot_id())
            if dr is not None and dt_r and dt_r > 0:
                ctx.record_metric("zfs.pool_read_bps", dr / dt_r, snap.ts, labels={"pool": pname}, sum_increment=dr)
            if dw is not None and dt_w and dt_w > 0:
                ctx.record_metric("zfs.pool_write_bps", dw / dt_w, snap.ts, labels={"pool": pname}, sum_increment=dw)
            pool_io[pname] = {
                "read_bps": round(dr / dt_r, 2) if (dr is not None and dt_r) else None,
                "write_bps": round(dw / dt_w, 2) if (dw is not None and dt_w) else None,
            }

        # 2. ZFS ARC 与命中率（30s 节流）
        arc_out = None
        if snap.mono - self._last_arc_ts >= 30.0:
            self._last_arc_ts = snap.mono
            arc = parse_zfs_arcstats(snap.proc_root)
            if arc:
                ctx.record_metric("zfs.arc_bytes", arc["arc_bytes"], snap.ts)
                dh, _, _ = ctx.counters.update("zfs:arc:hits", arc["hits"], snap.mono, boot_id=snap.boot_id())
                dm, _, _ = ctx.counters.update("zfs:arc:misses", arc["misses"], snap.mono, boot_id=snap.boot_id())
                if dh is not None and dm is not None and (dh + dm) > 0:
                    interval_hit_pct = (dh / (dh + dm)) * 100.0
                    ctx.record_metric("zfs.arc_hit_pct", interval_hit_pct, snap.ts)
                    arc["interval_hit_pct"] = round(interval_hit_pct, 2)
                arc_out = arc

        patch: Dict[str, Any] = {"pool_io": pool_io, "ts": int(snap.ts)}
        if arc_out is not None:
            patch["arc"] = arc_out
        ctx.patch_current("storage", patch)

    def collect_zfs_pools(self, ctx: CollectorContext) -> None:
        zpool = ctx.tool("zpool")
        if not zpool or not Path("/proc/spl/kstat/zfs").is_dir():
            return
        now = time.time()
        rc, out, _ = run_readonly_cmd(
            [zpool, "list", "-Hp", "-o", "name,size,alloc,free,health"],
            timeout=5.0,
        )
        if rc != 0 or not out.strip():
            return

        rc_s, out_s, _ = run_readonly_cmd([zpool, "status"], timeout=5.0)
        scrub_map = parse_zpool_scrub(out_s) if rc_s == 0 else {}

        pools: List[Dict[str, Any]] = []
        for line in out.splitlines():
            cols = line.split("\t")
            if len(cols) < 5:
                continue
            pname = cols[0]
            try:
                size_b = int(cols[1])
                alloc_b = int(cols[2])
                free_b = int(cols[3])
            except ValueError:
                continue
            health = cols[4]
            used_pct = (alloc_b / size_b * 100.0) if size_b > 0 else 0.0
            ctx.record_metric("zfs.pool_used_bytes", float(alloc_b), now, labels={"pool": pname})
            ctx.record_metric("zfs.pool_used_pct", used_pct, now, labels={"pool": pname})

            prev_h = self._last_pool_health.get(pname)
            if prev_h is not None and prev_h != health:
                sev = "info" if health == "ONLINE" else "error"
                ctx.store.record_event(
                    category="storage",
                    severity=sev,
                    source=f"zpool:{pname}",
                    event_type="pool_health_change",
                    message=f"ZFS Pool {pname} 健康状态变化：{prev_h} -> {health}",
                    details={"pool": pname, "prev": prev_h, "health": health},
                    ts=int(now),
                )
            self._last_pool_health[pname] = health

            sinfo = scrub_map.get(pname, {})
            scrub_running = bool(sinfo.get("scrub_in_progress"))
            prev_scrub = self._last_scrub_active.get(pname)
            if prev_scrub is True and not scrub_running:
                ctx.store.record_event(
                    category="storage",
                    severity="info",
                    source=f"zpool:{pname}",
                    event_type="scrub_finished",
                    message=f"ZFS Pool {pname} Scrub/Resilver 完成：{sinfo.get('scan')}",
                    details={"pool": pname, "scan": sinfo.get("scan")},
                    ts=int(now),
                )
            self._last_scrub_active[pname] = scrub_running

            pools.append({
                "name": pname,
                "size_bytes": size_b,
                "alloc_bytes": alloc_b,
                "free_bytes": free_b,
                "used_pct": round(used_pct, 2),
                "health": health,
                "scan": sinfo.get("scan"),
                "scrub_in_progress": scrub_running,
            })

        ctx.patch_current("storage", {"pools": pools, "ts": int(now)})

    def collect_smart_and_nvme(self, ctx: CollectorContext) -> None:
        smartctl = ctx.tool("smartctl")
        if not smartctl:
            return
        now = time.time()
        mono = time.monotonic()
        snap = TickSnapshot(now, mono)
        devs = snap.physical_block_devices()
        smart_out: Dict[str, Any] = {}
        disk_temps: List[float] = []
        ssd_lives: List[float] = []
        all_healthy = True

        for dev in devs:
            if dev.startswith("vd"):
                continue
            # 强制 -n standby，严禁唤醒休眠中的机械硬盘！
            rc, out, _ = run_readonly_cmd(
                [smartctl, "-n", "standby", "-j", "-H", "-A", f"/dev/{dev}"],
                timeout=8.0,
            )
            parsed = parse_smartctl_json(out, rc)
            smart_out[dev] = parsed
            if parsed.get("state") != "active":
                continue

            lbl = {"dev": dev}
            if parsed.get("passed") is False:
                all_healthy = False
            if parsed.get("temp_c") is not None:
                disk_temps.append(parsed["temp_c"])
                ctx.record_metric("disk.temp_c", parsed["temp_c"], now, labels=lbl)
            if parsed.get("ssd_life_remaining_pct") is not None:
                ssd_lives.append(parsed["ssd_life_remaining_pct"])
                ctx.record_metric("disk.ssd_life_remaining_pct", parsed["ssd_life_remaining_pct"], now, labels=lbl)
            if parsed.get("total_written_bytes") is not None:
                ctx.record_metric("disk.total_written_bytes", parsed["total_written_bytes"], now, labels=lbl)
            if parsed.get("power_on_hours") is not None:
                ctx.record_metric("disk.power_on_hours", parsed["power_on_hours"], now, labels=lbl)
            if parsed.get("smart_errors_raw") is not None:
                d_err, _, _ = ctx.counters.update(
                    f"smart:{dev}:errors", float(parsed["smart_errors_raw"]), mono, boot_id=snap.boot_id()
                )
                if d_err is not None:
                    ctx.record_metric("disk.smart_errors", d_err, now, labels=lbl, sum_increment=d_err)

        ctx.record_metric("hw.health_ok", 1.0 if all_healthy else 0.0, now)
        ctx.patch_current("storage", {
            "smart": smart_out,
            "max_disk_temp_c": round(max(disk_temps), 2) if disk_temps else None,
            "min_ssd_life_pct": round(min(ssd_lives), 2) if ssd_lives else None,
            "ts": int(now),
        })
