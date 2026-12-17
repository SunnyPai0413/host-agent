"""Storage role collector: ZFS pools/ARC/vdev, md RAID, and mirror sync state.

SMART collection is decoupled into host_agent.collectors.smart and runs for every host
with physical disks; parse_smartctl_json is re-exported here for compatibility.
"""

from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional

from ..base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd
from ..smart import parse_smartctl_json
from .gateway import parse_mirror_log_tail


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


def parse_zpool_status_vdevs(status_stdout: str) -> Dict[str, List[Dict[str, Any]]]:
    """Parse `zpool status` config trees into per-pool vdev topology summaries."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    cur_pool: Optional[str] = None
    in_config = False
    base_indent: Optional[int] = None
    for raw_line in (status_stdout or "").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("pool:"):
            cur_pool = stripped.split(":", 1)[1].strip()
            out[cur_pool] = []
            in_config = False
            base_indent = None
            continue
        if not cur_pool:
            continue
        if stripped.startswith("config:"):
            in_config = True
            continue
        if not in_config:
            continue
        if not stripped:
            if out[cur_pool]:
                in_config = False
            continue
        if stripped.startswith(("NAME", "errors:")):
            if stripped.startswith("errors:"):
                in_config = False
            continue
        cols = stripped.split()
        if len(cols) < 2:
            continue
        name = cols[0]
        state = cols[1]
        if name == cur_pool and base_indent is None:
            base_indent = len(raw_line) - len(raw_line.lstrip(" "))
            continue
        if name == cur_pool:
            continue
        reads = writes = cksum = None
        if len(cols) >= 5:
            try:
                reads, writes, cksum = int(cols[2]), int(cols[3]), int(cols[4])
            except ValueError:
                pass
        if name.startswith(("mirror", "raidz", "draid")):
            vtype = re.sub(r"-\d+$", "", name)
        elif name.startswith("spare"):
            vtype = "spare"
        elif name.startswith(("log", "logs")):
            vtype = "log"
        elif name.startswith(("cache", "special", "dedup")):
            vtype = name
        else:
            vtype = "disk"
        out[cur_pool].append({
            "name": name,
            "type": vtype,
            "state": state,
            "read_errors": reads,
            "write_errors": writes,
            "cksum_errors": cksum,
        })
    return out


def parse_mdstat(text: str) -> List[Dict[str, Any]]:
    arrays: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in (text or "").splitlines():
        m = re.match(r"^(md\S+)\s*:\s*(\w+)\s+(\S+)(.*)$", line.strip())
        if m:
            name, state, level, rest = m.groups()
            devices = []
            for tok in rest.split():
                dm = re.match(r"^([^\[]+)\[(\d+)\](\S*)$", tok)
                if dm:
                    devices.append({
                        "name": dm.group(1),
                        "index": int(dm.group(2)),
                        "state": "failed" if "(F)" in dm.group(3) else "active",
                    })
            current = {
                "name": name,
                "state": state,
                "level": level,
                "degraded": "_" in rest or any(d["state"] == "failed" for d in devices),
                "devices": devices,
                "sync": None,
            }
            arrays.append(current)
            continue
        if current is not None:
            sm = re.search(r"(recovery|resync|reshape|check)\s*=\s*([0-9.]+)%", line)
            if sm:
                current["sync"] = f"{sm.group(1)} {sm.group(2)}%"
            elif line.strip().startswith("unused devices"):
                current = None
    return arrays


class StorageCollector:
    """ZFS pool/ARC/vdev, md RAID and mirror sync collector."""

    def __init__(self):
        self._last_pool_health: Dict[str, str] = {}
        self._last_scrub_active: Dict[str, bool] = {}
        self._last_arc_ts = 0.0
        self._last_mirror_active: Dict[str, bool] = {}

    def collect_zfs_fast(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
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
        vdev_map = parse_zpool_status_vdevs(out_s) if rc_s == 0 else {}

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
                "vdevs": vdev_map.get(pname, []),
            })

        ctx.patch_current("storage", {"pools": pools, "vdevs": vdev_map, "ts": int(now)})

    def collect_raid(self, ctx: CollectorContext) -> None:
        txt = read_text_safe(Path("/proc/mdstat"))
        if txt is None:
            return
        arrays = parse_mdstat(txt)
        ctx.patch_current("storage", {"raid": arrays, "ts": int(time.time())})

    def collect_mirrors(self, ctx: CollectorContext) -> None:
        mirrors = ctx.config.monitoring.integrations.get("rsync_mirrors") or []
        if not mirrors:
            return
        now = time.time()
        systemctl = ctx.tool("systemctl") or "systemctl"
        out: Dict[str, Any] = {}
        for item in mirrors:
            name = item.get("name")
            unit = item.get("unit")
            log_file = item.get("log_file")
            if not name or not unit:
                continue
            rc, active_out, _ = run_readonly_cmd(
                [systemctl, "show", "--no-pager", "-p", "ActiveState", "-p", "Result", "-p", "ExecMainStatus", unit],
                timeout=3.0,
            )
            props = {}
            if rc == 0:
                for line in active_out.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        props[k] = v
            is_running = props.get("ActiveState") in ("activating", "active")
            tail_info = parse_mirror_log_tail(Path(log_file)) if log_file else {"exists": False}
            prev_running = self._last_mirror_active.get(name)
            if prev_running is True and not is_running:
                res = props.get("Result", "unknown")
                sev = "info" if res == "success" else "error"
                ctx.store.record_event(
                    category="mirror",
                    severity=sev,
                    source=unit,
                    event_type="sync_finished",
                    message=f"Mirror sync {name} finished: result={res}, transferred={tail_info.get('transferred_bytes')}",
                    details={"mirror": name, "result": res, **tail_info},
                    ts=int(now),
                )
            self._last_mirror_active[name] = is_running
            out[name] = {
                "running": is_running,
                "active_state": props.get("ActiveState"),
                "result": props.get("Result"),
                **tail_info,
            }
        ctx.patch_current("storage", {"mirrors": out, "ts": int(now)})
