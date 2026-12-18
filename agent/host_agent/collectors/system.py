"""Core procfs/sysfs collectors: CPU, memory, disk (accurate await/util/qdepth), net, PSI, temp, FS."""

import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from .base import CollectorContext, TickSnapshot, read_text_safe
from .disk_identity import is_virtual_disk_identity, stable_disk_id

VIRTUAL_FS_TYPES = frozenset({
    "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "cgroup", "cgroup2",
    "pstore", "securityfs", "debugfs", "tracefs", "configfs", "fusectl",
    "mqueue", "hugetlbfs", "autofs", "rpc_pipefs", "nfsd", "overlay",
    "squashfs", "nsfs", "ramfs", "efivarfs", "bpf", "binfmt_misc",
    "fuse.portal", "fuse.gvfsd-fuse",
})

IGNORED_NET_PREFIXES = ("lo", "veth", "docker", "br-", "virbr")


def _cpu_pct_from_delta(prev: List[int], curr: List[int]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Return (total_busy_pct, softirq_pct, steal_pct) from /proc/stat jiffies."""
    n = min(len(prev), len(curr))
    if n < 4:
        return None, None, None
    deltas = [curr[i] - prev[i] for i in range(n)]
    if any(d < 0 for d in deltas):
        return None, None, None
    total = sum(deltas)
    if total <= 0:
        return None, None, None
    idle = deltas[3] + (deltas[4] if n > 4 else 0)
    busy_pct = max(0.0, min(100.0, ((total - idle) / total) * 100.0))
    softirq_pct = (deltas[6] / total) * 100.0 if n > 6 else None
    steal_pct = (deltas[7] / total) * 100.0 if n > 7 else None
    return busy_pct, softirq_pct, steal_pct


def compute_disk_metrics(
    prev: Dict[str, int],
    curr: Dict[str, int],
    dt: float,
) -> Optional[Dict[str, Optional[float]]]:
    """Compute disk throughput, IOPS, accurate await_ms, util_pct, and queue_depth.

    - await_ms = (delta_rd_ticks + delta_wr_ticks + delta_dc_ticks + delta_fl_ticks) / delta_ios
      (weighted by delta_ios during rollup)
    - util_pct = min(100.0, delta_tot_ticks / (dt * 1000.0) * 100.0)
    - queue_depth = delta_rq_ticks / (dt * 1000.0)
    """
    if dt <= 0.0:
        return None
    d_rd_ios = curr["rd_ios"] - prev["rd_ios"]
    d_wr_ios = curr["wr_ios"] - prev["wr_ios"]
    d_dc_ios = curr.get("dc_ios", 0) - prev.get("dc_ios", 0)
    d_fl_ios = curr.get("fl_ios", 0) - prev.get("fl_ios", 0)
    d_rd_sec = curr["rd_sectors"] - prev["rd_sectors"]
    d_wr_sec = curr["wr_sectors"] - prev["wr_sectors"]
    d_rd_ticks = curr["rd_ticks"] - prev["rd_ticks"]
    d_wr_ticks = curr["wr_ticks"] - prev["wr_ticks"]
    d_dc_ticks = curr.get("dc_ticks", 0) - prev.get("dc_ticks", 0)
    d_fl_ticks = curr.get("fl_ticks", 0) - prev.get("fl_ticks", 0)
    d_tot_ticks = curr["tot_ticks"] - prev["tot_ticks"]
    d_rq_ticks = curr["rq_ticks"] - prev["rq_ticks"]

    if any(x < 0 for x in (d_rd_ios, d_wr_ios, d_rd_sec, d_wr_sec, d_tot_ticks, d_rq_ticks)):
        return None

    read_bytes = float(d_rd_sec * 512)
    write_bytes = float(d_wr_sec * 512)
    total_ios = d_rd_ios + d_wr_ios + max(0, d_dc_ios) + max(0, d_fl_ios)
    total_wait_ms = max(0, d_rd_ticks) + max(0, d_wr_ticks) + max(0, d_dc_ticks) + max(0, d_fl_ticks)

    await_ms: Optional[float] = (total_wait_ms / total_ios) if total_ios > 0 else None
    read_await_ms: Optional[float] = (max(0, d_rd_ticks) / d_rd_ios) if d_rd_ios > 0 else None
    write_await_ms: Optional[float] = (max(0, d_wr_ticks) / d_wr_ios) if d_wr_ios > 0 else None
    util_pct = max(0.0, min(100.0, (d_tot_ticks / (dt * 1000.0)) * 100.0))
    queue_depth = max(0.0, d_rq_ticks / (dt * 1000.0))

    return {
        "read_bytes": read_bytes,
        "write_bytes": write_bytes,
        "read_bps": read_bytes / dt,
        "write_bps": write_bytes / dt,
        "read_ios": float(d_rd_ios),
        "write_ios": float(d_wr_ios),
        "read_iops": d_rd_ios / dt,
        "write_iops": d_wr_ios / dt,
        "total_ios": float(total_ios),
        "await_ms": await_ms,
        "read_await_ms": read_await_ms,
        "write_await_ms": write_await_ms,
        "util_pct": util_pct,
        "queue_depth": queue_depth,
        "in_flight": float(curr["ios_pgr"]),
    }


def _nonempty_text(path: Path) -> Optional[str]:
    raw = read_text_safe(path)
    if raw is None:
        return None
    value = " ".join(raw.replace("\x00", " ").splitlines()).strip()
    return value or None


def _hwmon_related_dirs(hm: Path, sys_root: Path) -> List[Path]:
    """Resolve a hwmon class entry to candidate real sysfs device directories."""
    candidates: List[Path] = []

    def add(path: Optional[Path]) -> None:
        if path is None:
            return
        try:
            if path not in candidates:
                candidates.append(path)
        except TypeError:
            pass

    resolved: Optional[Path] = None
    device_link = hm / "device"
    try:
        if device_link.exists() or device_link.is_symlink():
            resolved = device_link.resolve()
    except OSError:
        resolved = None
    if resolved is not None:
        add(resolved)
        # SCSI/ATA devices often expose model/vendor directly in the device dir
        # or one level up (the SCSI target device).
        add(resolved / "device")
        try:
            add(resolved.parent)
        except (IndexError, ValueError):
            pass
        parts = resolved.parts
        for idx, part in enumerate(parts):
            if part == "block" and idx + 1 < len(parts):
                dev_name = parts[idx + 1]
                add(sys_root / "block" / dev_name)
                add(sys_root / "class/block" / dev_name)
            nvme_ns = re.fullmatch(r"(nvme\d+)n\d+", part)
            if nvme_ns:
                add(sys_root / "class/nvme" / nvme_ns.group(1))
                add(sys_root / "block" / part)
            elif re.fullmatch(r"nvme\d+", part):
                add(sys_root / "class/nvme" / part)
            elif re.fullmatch(r"(?:sd[a-z]+|vd[a-z]+|hd[a-z]+)", part):
                add(sys_root / "block" / part)
                add(sys_root / "class/block" / part)
    # Some test/older layouts place device/model directly under hwmon/device.
    if device_link.is_dir():
        add(device_link)
    return candidates


def _hwmon_disk_model(hm: Path, sys_root: Path) -> Tuple[Optional[str], Optional[str]]:
    model: Optional[str] = None
    vendor: Optional[str] = None
    for base in _hwmon_related_dirs(hm, sys_root):
        for model_path in (base / "model", base / "device/model"):
            if model is None:
                model = _nonempty_text(model_path)
        for vendor_path in (base / "vendor", base / "device/vendor"):
            if vendor is None:
                vendor = _nonempty_text(vendor_path)
        if model is not None and vendor is not None:
            break
    return model, vendor


def read_cpu_temperatures(sys_root: Path = Path("/sys")) -> Tuple[Optional[float], List[Dict[str, Any]]]:
    """Read CPU package and all hwmon/thermal temperatures without spawning subprocesses."""
    sensors: List[Dict[str, Any]] = []
    cpu_candidates: List[float] = []

    hwmon_dir = sys_root / "class/hwmon"
    if hwmon_dir.is_dir():
        for hm in sorted(hwmon_dir.iterdir()):
            name = (read_text_safe(hm / "name") or hm.name).strip()
            disk_model, disk_vendor = _hwmon_disk_model(hm, sys_root)
            if is_virtual_disk_identity([disk_model], disk_vendor):
                # Explicit virtual disk hwmon: ignore every temperature input,
                # including plausible-looking 35 C or 0 C readings.
                continue
            for inp in sorted(hm.glob("temp*_input")):
                raw = read_text_safe(inp)
                if not raw:
                    continue
                try:
                    temp_c = int(raw.strip()) / 1000.0
                except ValueError:
                    continue
                if temp_c <= -40.0 or temp_c >= 150.0:
                    continue
                prefix = inp.name[:-6]
                label = (read_text_safe(hm / f"{prefix}_label") or prefix).strip()
                sensors.append({"chip": name, "label": label, "temp_c": round(temp_c, 2)})
                lname = f"{name} {label}".lower()
                if any(k in lname for k in ("coretemp", "k10temp", "zenpower", "package", "tctl", "tdie", "cpu")):
                    cpu_candidates.append(temp_c)

    if not sensors:
        tz_dir = sys_root / "class/thermal"
        if tz_dir.is_dir():
            for tz in sorted(tz_dir.glob("thermal_zone*")):
                raw = read_text_safe(tz / "temp")
                if not raw:
                    continue
                try:
                    temp_c = int(raw.strip()) / 1000.0
                except ValueError:
                    continue
                if temp_c <= -40.0 or temp_c >= 150.0:
                    continue
                t_type = (read_text_safe(tz / "type") or tz.name).strip()
                sensors.append({"chip": "thermal_zone", "label": t_type, "temp_c": round(temp_c, 2)})
                if any(k in t_type.lower() for k in ("pkg", "x86", "cpu", "soc", "acpi")):
                    cpu_candidates.append(temp_c)

    cpu_temp = max(cpu_candidates) if cpu_candidates else (max(s["temp_c"] for s in sensors) if sensors else None)
    return cpu_temp, sensors


def collect_filesystems(proc_root: Path = Path("/proc")) -> Dict[str, Any]:
    """Parse /proc/self/mountinfo, deduplicate bind mounts and ZFS pool layers."""
    txt = read_text_safe(proc_root / "self/mountinfo")
    if not txt:
        return {"mounts": [], "storage_used_bytes": None, "storage_effective_bytes": None}

    seen_dev_root: Set[Tuple[str, str]] = set()
    seen_sources: Set[str] = set()
    seen_zfs_pools: Set[str] = set()
    mounts: List[Dict[str, Any]] = []
    total_used = 0
    total_effective = 0
    counted_any = False

    for line in txt.splitlines():
        if " - " not in line:
            continue
        left, right = line.split(" - ", 1)
        lcols = left.split()
        rcols = right.split()
        if len(lcols) < 5 or len(rcols) < 2:
            continue
        maj_min = lcols[2]
        fs_root = lcols[3]
        mountpoint = lcols[4].replace("\\040", " ")
        fstype = rcols[0]
        source = rcols[1]

        if fstype in VIRTUAL_FS_TYPES:
            continue
        if mountpoint.startswith(("/proc", "/sys", "/dev", "/run", "/snap")):
            continue
        # 跳过 NixOS /nix/store 只读 bind mount，避免与根分区重复计入容量
        if mountpoint == "/nix/store" and fs_root != "/":
            continue
        if (maj_min, fs_root) in seen_dev_root:
            continue
        seen_dev_root.add((maj_min, fs_root))

        # 同一物理块设备/btrfs 子卷多次挂载仅计一次全局容量
        counts_global = True
        pool_name: Optional[str] = None
        if fstype == "zfs":
            pool_name = source.split("/", 1)[0]
            # ZFS 的多个子 Dataset 共享同一 Pool，避免把子 Dataset 叠加计入全局有效容量
            if pool_name in seen_zfs_pools:
                counts_global = False
            else:
                seen_zfs_pools.add(pool_name)
        else:
            if source in seen_sources:
                counts_global = False
            else:
                seen_sources.add(source)

        try:
            st = os.statvfs(mountpoint)
        except OSError:
            continue

        total_bytes = st.f_blocks * st.f_frsize
        avail_bytes = st.f_bavail * st.f_frsize
        free_bytes = st.f_bfree * st.f_frsize
        used_bytes = max(0, total_bytes - free_bytes)
        effective_bytes = used_bytes + avail_bytes
        if total_bytes <= 0:
            continue
        used_pct = (used_bytes / effective_bytes * 100.0) if effective_bytes > 0 else 0.0

        mounts.append({
            "mountpoint": mountpoint,
            "source": source,
            "fstype": fstype,
            "pool": pool_name,
            "total_bytes": total_bytes,
            "effective_bytes": effective_bytes,
            "used_bytes": used_bytes,
            "avail_bytes": avail_bytes,
            "used_pct": round(used_pct, 2),
            "counts_toward_global_capacity": counts_global,
        })

        if counts_global:
            total_used += used_bytes
            total_effective += effective_bytes
            counted_any = True

    return {
        "mounts": mounts,
        "storage_used_bytes": total_used if counted_any else None,
        "storage_effective_bytes": total_effective if counted_any else None,
    }


class SystemCollector:
    """High-efficiency procfs/sysfs collector serving common + fast base signals."""

    def __init__(self):
        self._prev_cpu: Dict[str, List[int]] = {}
        self._prev_disk: Dict[str, Tuple[Dict[str, int], float]] = {}
        self._prev_net: Dict[str, Tuple[Dict[str, int], float]] = {}
        self._last_boot_id: str = ""
        self._last_fs_ts: float = 0.0
        self._last_temp_ts: float = 0.0
        self._last_load_ts: float = 0.0

    def _check_reboot(self, boot_id: str) -> bool:
        if boot_id and self._last_boot_id and boot_id != self._last_boot_id:
            self._prev_cpu.clear()
            self._prev_disk.clear()
            self._prev_net.clear()
            self._last_boot_id = boot_id
            return True
        if boot_id and not self._last_boot_id:
            self._last_boot_id = boot_id
        return False

    def collect_cpu(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        self._check_reboot(snap.boot_id())
        stat = snap.proc_stat()
        if not stat or "cpu" not in stat:
            return

        total_curr = stat["cpu"]
        total_prev = self._prev_cpu.get("cpu")
        self._prev_cpu["cpu"] = total_curr

        cores_pct: Dict[str, float] = {}
        core_count = 0
        for k, vals in stat.items():
            if k == "cpu":
                continue
            core_count += 1
            prev_v = self._prev_cpu.get(k)
            self._prev_cpu[k] = vals
            if prev_v is not None:
                busy, _, _ = _cpu_pct_from_delta(prev_v, vals)
                if busy is not None:
                    cores_pct[k] = round(busy, 2)
                    ctx.record_metric("cpu.core_pct", busy, snap.ts, labels={"core": k})

        if total_prev is None:
            ctx.patch_current("cpu", {"cores": core_count or os.cpu_count() or 1})
            return

        busy, softirq, steal = _cpu_pct_from_delta(total_prev, total_curr)
        if busy is not None:
            ctx.record_metric("cpu.total_pct", busy, snap.ts)
        if softirq is not None:
            ctx.record_metric("cpu.softirq_pct", softirq, snap.ts)
        if steal is not None:
            ctx.record_metric("cpu.steal_pct", steal, snap.ts)

        ctx.patch_current("cpu", {
            "cores": core_count or os.cpu_count() or 1,
            "total_pct": round(busy, 2) if busy is not None else None,
            "softirq_pct": round(softirq, 2) if softirq is not None else None,
            "steal_pct": round(steal, 2) if steal is not None else None,
            "per_core_pct": cores_pct if cores_pct else None,
            "ts": int(snap.ts),
        })

    def collect_memory(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        mi = snap.proc_meminfo()
        total = mi.get("MemTotal")
        if not total or total <= 0:
            return
        avail = mi.get("MemAvailable", mi.get("MemFree", 0))
        used = max(0, total - avail)
        used_pct = (used / total) * 100.0
        swap_total = mi.get("SwapTotal", 0)
        swap_free = mi.get("SwapFree", 0)
        swap_used = max(0, swap_total - swap_free)

        ctx.record_metric("mem.used_bytes", float(used), snap.ts)
        ctx.record_metric("mem.used_pct", used_pct, snap.ts)
        ctx.record_metric("swap.used_bytes", float(swap_used), snap.ts)

        ctx.update_current("memory", {
            "total_bytes": total,
            "used_bytes": used,
            "available_bytes": avail,
            "used_pct": round(used_pct, 2),
            "swap_total_bytes": swap_total,
            "swap_used_bytes": swap_used,
            "ts": int(snap.ts),
        })

    def collect_disk(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        self._check_reboot(snap.boot_id())
        dstats = snap.proc_diskstats()
        phys_devs = snap.physical_block_devices()
        if not phys_devs:
            # 降级回退：在测试/容器无 /sys/block 时从 diskstats 识别常见物理盘名
            phys_devs = [
                d for d in sorted(dstats)
                if not d.startswith(("loop", "ram", "zram", "dm-", "sr"))
                and not (d[-1].isdigit() and not d.startswith("nvme"))
            ]

        total_read_bps = 0.0
        total_write_bps = 0.0
        total_read_bytes = 0.0
        total_write_bytes = 0.0
        any_valid = False
        per_dev: Dict[str, Any] = {}

        for dev in phys_devs:
            curr = dstats.get(dev)
            if curr is None:
                continue
            prev_pair = self._prev_disk.get(dev)
            self._prev_disk[dev] = (curr, snap.mono)
            if prev_pair is None:
                continue
            prev, prev_mono = prev_pair
            m = compute_disk_metrics(prev, curr, snap.mono - prev_mono)
            if m is None:
                continue
            any_valid = True
            total_read_bps += m["read_bps"]
            total_write_bps += m["write_bps"]
            total_read_bytes += m["read_bytes"]
            total_write_bytes += m["write_bytes"]

            disk_id = stable_disk_id(dev, snap.sys_root)
            lbl = {"disk": disk_id}
            ctx.record_metric("disk.dev_read_bps", m["read_bps"], snap.ts, labels=lbl, sum_increment=m["read_bytes"])
            ctx.record_metric("disk.dev_write_bps", m["write_bps"], snap.ts, labels=lbl, sum_increment=m["write_bytes"])
            ctx.record_metric("disk.dev_read_iops", m["read_iops"], snap.ts, labels=lbl, sum_increment=m["read_ios"])
            ctx.record_metric("disk.dev_write_iops", m["write_iops"], snap.ts, labels=lbl, sum_increment=m["write_ios"])
            if m["await_ms"] is not None and m["total_ios"] > 0:
                ctx.record_metric(
                    "disk.dev_await_ms",
                    m["await_ms"],
                    snap.ts,
                    labels=lbl,
                    weight=m["total_ios"],
                )
            if m.get("read_await_ms") is not None and m["read_ios"] > 0:
                ctx.record_metric(
                    "disk.dev_read_await_ms",
                    m["read_await_ms"],
                    snap.ts,
                    labels=lbl,
                    weight=m["read_ios"],
                )
            if m.get("write_await_ms") is not None and m["write_ios"] > 0:
                ctx.record_metric(
                    "disk.dev_write_await_ms",
                    m["write_await_ms"],
                    snap.ts,
                    labels=lbl,
                    weight=m["write_ios"],
                )
            ctx.record_metric("disk.dev_util_pct", m["util_pct"], snap.ts, labels=lbl)
            ctx.record_metric("disk.dev_queue_depth", m["queue_depth"], snap.ts, labels=lbl)

            per_dev[dev] = {
                "id": disk_id,
                "read_bps": round(m["read_bps"], 2),
                "write_bps": round(m["write_bps"], 2),
                "read_iops": round(m["read_iops"], 2),
                "write_iops": round(m["write_iops"], 2),
                "await_ms": round(m["await_ms"], 3) if m["await_ms"] is not None else None,
                "read_await_ms": round(m["read_await_ms"], 3) if m.get("read_await_ms") is not None else None,
                "write_await_ms": round(m["write_await_ms"], 3) if m.get("write_await_ms") is not None else None,
                "util_pct": round(m["util_pct"], 2),
                "queue_depth": round(m["queue_depth"], 3),
                "in_flight": int(m["in_flight"]),
            }

        if any_valid:
            ctx.record_metric("disk.total_read_bps", total_read_bps, snap.ts, sum_increment=total_read_bytes)
            ctx.record_metric("disk.total_write_bps", total_write_bps, snap.ts, sum_increment=total_write_bytes)
            ctx.update_current("disk", {
                "total_read_bps": round(total_read_bps, 2),
                "total_write_bps": round(total_write_bps, 2),
                "devices": per_dev,
                "ts": int(snap.ts),
            })

    def collect_network(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        self._check_reboot(snap.boot_id())
        ndev = snap.proc_net_dev()
        if not ndev:
            return

        configured_egress = list(ctx.config.monitoring.public_egress_interfaces)
        if configured_egress == ["auto"]:
            egress_ifaces = set(snap.default_route_interfaces())
        else:
            egress_ifaces = set(configured_egress)

        total_rx_bps = 0.0
        total_tx_bps = 0.0
        total_rx_bytes = 0.0
        total_tx_bytes = 0.0
        pub_rx_bps = 0.0
        pub_tx_bps = 0.0
        pub_rx_bytes = 0.0
        pub_tx_bytes = 0.0
        any_valid = False
        any_pub = False
        per_iface: Dict[str, Any] = {}

        for iface, curr in sorted(ndev.items()):
            if iface.startswith(IGNORED_NET_PREFIXES):
                continue
            prev_pair = self._prev_net.get(iface)
            self._prev_net[iface] = (curr, snap.mono)
            if prev_pair is None:
                continue
            prev, prev_mono = prev_pair
            dt = snap.mono - prev_mono
            if dt <= 0.0:
                continue

            d_rx = curr["rx_bytes"] - prev["rx_bytes"]
            d_tx = curr["tx_bytes"] - prev["tx_bytes"]
            d_rx_p = curr["rx_packets"] - prev["rx_packets"]
            d_tx_p = curr["tx_packets"] - prev["tx_packets"]
            d_errs = (curr["rx_errs"] - prev["rx_errs"]) + (curr["tx_errs"] - prev["tx_errs"])
            d_drops = (curr["rx_drop"] - prev["rx_drop"]) + (curr["tx_drop"] - prev["tx_drop"])
            if min(d_rx, d_tx, d_rx_p, d_tx_p, d_errs, d_drops) < 0:
                continue

            any_valid = True
            rx_bps = d_rx / dt
            tx_bps = d_tx / dt
            rx_pps = d_rx_p / dt
            tx_pps = d_tx_p / dt

            # 总吞吐排除配置的隧道虚口前缀，避免底层物理网卡与 overlay 隧道重复累加
            ignored_prefixes = ctx.config.monitoring.ignored_total_net_prefixes
            if not (ignored_prefixes and iface.startswith(ignored_prefixes)):
                total_rx_bps += rx_bps
                total_tx_bps += tx_bps
                total_rx_bytes += float(d_rx)
                total_tx_bytes += float(d_tx)

            if iface in egress_ifaces:
                any_pub = True
                pub_rx_bps += rx_bps
                pub_tx_bps += tx_bps
                pub_rx_bytes += float(d_rx)
                pub_tx_bytes += float(d_tx)

            lbl = {"iface": iface}
            ctx.record_metric("net.iface_rx_bps", rx_bps, snap.ts, labels=lbl, sum_increment=float(d_rx))
            ctx.record_metric("net.iface_tx_bps", tx_bps, snap.ts, labels=lbl, sum_increment=float(d_tx))
            ctx.record_metric("net.iface_rx_pps", rx_pps, snap.ts, labels=lbl, sum_increment=float(d_rx_p))
            ctx.record_metric("net.iface_tx_pps", tx_pps, snap.ts, labels=lbl, sum_increment=float(d_tx_p))
            ctx.record_metric("net.iface_errors", float(d_errs), snap.ts, labels=lbl, sum_increment=float(d_errs))
            ctx.record_metric("net.iface_drops", float(d_drops), snap.ts, labels=lbl, sum_increment=float(d_drops))

            per_iface[iface] = {
                "rx_bps": round(rx_bps, 2),
                "tx_bps": round(tx_bps, 2),
                "rx_pps": round(rx_pps, 2),
                "tx_pps": round(tx_pps, 2),
                "errors_delta": d_errs,
                "drops_delta": d_drops,
                "is_public_egress": iface in egress_ifaces,
            }

        if any_valid:
            ctx.record_metric("net.total_rx_bps", total_rx_bps, snap.ts, sum_increment=total_rx_bytes)
            ctx.record_metric("net.total_tx_bps", total_tx_bps, snap.ts, sum_increment=total_tx_bytes)
            if any_pub:
                ctx.record_metric("net.public_rx_bps", pub_rx_bps, snap.ts, sum_increment=pub_rx_bytes)
                ctx.record_metric("net.public_tx_bps", pub_tx_bps, snap.ts, sum_increment=pub_tx_bytes)
                ctx.record_metric("net.public_rx_bytes", pub_rx_bytes, snap.ts, sum_increment=pub_rx_bytes)
                ctx.record_metric("net.public_tx_bytes", pub_tx_bytes, snap.ts, sum_increment=pub_tx_bytes)

            ctx.patch_current("network", {
                "total_rx_bps": round(total_rx_bps, 2),
                "total_tx_bps": round(total_tx_bps, 2),
                "public_rx_bps": round(pub_rx_bps, 2) if any_pub else None,
                "public_tx_bps": round(pub_tx_bps, 2) if any_pub else None,
                "public_egress_interfaces": sorted(egress_ifaces),
                "interfaces": per_iface,
                "ts": int(snap.ts),
            })

    def collect_load_and_psi(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        load = snap.proc_loadavg()
        if load is not None:
            ctx.record_metric("system.load1", load[0], snap.ts)
            ctx.record_metric("system.load5", load[1], snap.ts)
            ctx.record_metric("system.load15", load[2], snap.ts)
        psi = snap.proc_psi()
        if psi.get("cpu") is not None:
            ctx.record_metric("psi.cpu_some_pct", psi["cpu"], snap.ts)
        if psi.get("memory") is not None:
            ctx.record_metric("psi.mem_some_pct", psi["memory"], snap.ts)
        if psi.get("io") is not None:
            ctx.record_metric("psi.io_some_pct", psi["io"], snap.ts)

        ctx.update_current("pressure", {
            "load1": load[0] if load else None,
            "load5": load[1] if load else None,
            "load15": load[2] if load else None,
            "psi_cpu_some_pct": psi.get("cpu"),
            "psi_mem_some_pct": psi.get("memory"),
            "psi_io_some_pct": psi.get("io"),
            "ts": int(snap.ts),
        })

    def collect_temperatures(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        cpu_temp, sensors = read_cpu_temperatures(snap.sys_root)
        if cpu_temp is not None:
            ctx.record_metric("temp.cpu_c", cpu_temp, snap.ts)
        max_temp = max((s["temp_c"] for s in sensors), default=None)
        ctx.update_current("temperatures", {
            "cpu_c": round(cpu_temp, 2) if cpu_temp is not None else None,
            "max_c": round(max_temp, 2) if max_temp is not None else None,
            "sensors": sensors,
            "ts": int(snap.ts),
        })

    def collect_filesystems(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        fs_data = collect_filesystems(snap.proc_root)
        for m in fs_data["mounts"]:
            lbl = {"mount": m["mountpoint"]}
            ctx.record_metric("fs.used_bytes", float(m["used_bytes"]), snap.ts, labels=lbl)
            ctx.record_metric("fs.used_pct", float(m["used_pct"]), snap.ts, labels=lbl)
        fs_data["ts"] = int(snap.ts)
        ctx.update_current("filesystems", fs_data)
