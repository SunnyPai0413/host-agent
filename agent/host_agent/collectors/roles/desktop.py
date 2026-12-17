"""Desktop role collector: GPU, CPU/GPU freq (RAM-only), fans (RAM-only), power, battery, USB events."""

from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from ..base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd


def read_gpu_metrics(sys_root: Path = Path("/sys"), nvidia_smi: Optional[str] = None) -> Dict[str, Any]:
    """Read AMD/Intel DRM sysfs GPU metrics, with read-only nvidia-smi fallback."""
    drm = sys_root / "class/drm"
    util = None
    vram_used = None
    vram_total = None
    freq_mhz = None
    temp_c = None
    power_w = None

    if drm.is_dir():
        for card in sorted(drm.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev = card / "device"
            busy = read_text_safe(dev / "gpu_busy_percent")
            if busy and busy.strip().isdigit():
                util = float(busy.strip())
            vu = read_text_safe(dev / "mem_info_vram_used")
            vt = read_text_safe(dev / "mem_info_vram_total")
            if vu and vu.strip().isdigit():
                vram_used = float(vu.strip())
            if vt and vt.strip().isdigit():
                vram_total = float(vt.strip())
            hm_dir = dev / "hwmon"
            if hm_dir.is_dir():
                for hm in sorted(hm_dir.iterdir()):
                    t_raw = read_text_safe(hm / "temp1_input")
                    if t_raw and t_raw.strip().isdigit():
                        temp_c = int(t_raw.strip()) / 1000.0
                    p_raw = read_text_safe(hm / "power1_average") or read_text_safe(hm / "power1_input")
                    if p_raw and p_raw.strip().isdigit():
                        power_w = int(p_raw.strip()) / 1_000_000.0
                    f_raw = read_text_safe(hm / "freq1_input")
                    if f_raw and f_raw.strip().isdigit():
                        freq_mhz = int(f_raw.strip()) / 1_000_000.0
            if any(x is not None for x in (util, vram_used, temp_c, power_w)):
                break

    if util is None and nvidia_smi:
        rc, out, _ = run_readonly_cmd(
            [
                nvidia_smi,
                "--query-gpu=utilization.gpu,memory.used,memory.total,clocks.gr,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            timeout=3.0,
        )
        if rc == 0 and out.strip():
            parts = [p.strip() for p in out.splitlines()[0].split(",")]
            if len(parts) >= 6:
                def _f(s: str) -> Optional[float]:
                    try:
                        return float(s)
                    except ValueError:
                        return None
                util = _f(parts[0])
                mu = _f(parts[1])
                mt = _f(parts[2])
                vram_used = mu * 1024 * 1024 if mu is not None else None
                vram_total = mt * 1024 * 1024 if mt is not None else None
                freq_mhz = _f(parts[3])
                temp_c = _f(parts[4])
                power_w = _f(parts[5])

    return {
        "util_pct": util,
        "vram_used_bytes": vram_used,
        "vram_total_bytes": vram_total,
        "freq_mhz": freq_mhz,
        "temp_c": temp_c,
        "power_w": power_w,
    }


def read_battery_metrics(sys_root: Path = Path("/sys")) -> Optional[Dict[str, Any]]:
    ps_dir = sys_root / "class/power_supply"
    if not ps_dir.is_dir():
        return None
    for p in sorted(ps_dir.iterdir()):
        ptype = (read_text_safe(p / "type") or "").strip().lower()
        if ptype != "battery":
            continue
        cap = read_text_safe(p / "capacity")
        status = (read_text_safe(p / "status") or "").strip() or None
        pw_raw = read_text_safe(p / "power_now")
        ef = read_text_safe(p / "energy_full") or read_text_safe(p / "charge_full")
        efd = read_text_safe(p / "energy_full_design") or read_text_safe(p / "charge_full_design")

        pct = float(cap.strip()) if cap and cap.strip().isdigit() else None
        power_w = int(pw_raw.strip()) / 1_000_000.0 if pw_raw and pw_raw.strip().lstrip("-").isdigit() else None
        health_pct = None
        if ef and efd and ef.strip().isdigit() and efd.strip().isdigit() and int(efd.strip()) > 0:
            health_pct = round(int(ef.strip()) / int(efd.strip()) * 100.0, 2)
        return {
            "name": p.name,
            "status": status,
            "pct": pct,
            "power_w": round(power_w, 2) if power_w is not None else None,
            "health_pct": health_pct,
        }
    return None


def scan_usb_devices(sys_root: Path = Path("/sys")) -> Set[Tuple[str, str, str]]:
    usb_dir = sys_root / "bus/usb/devices"
    found: Set[Tuple[str, str, str]] = set()
    if not usb_dir.is_dir():
        return found
    for p in usb_dir.iterdir():
        vid = (read_text_safe(p / "idVendor") or "").strip()
        pid = (read_text_safe(p / "idProduct") or "").strip()
        if not vid or not pid:
            continue
        prod = (read_text_safe(p / "product") or f"{vid}:{pid}").strip()
        found.add((vid, pid, prod))
    return found


class DesktopCollector:
    """Workstation / laptop collector."""

    def __init__(self):
        self._last_usb: Optional[Set[Tuple[str, str, str]]] = None

    def collect_fast(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        # 1. CPU 平均频率（仅内存不落盘）
        freqs: List[float] = []
        cpu_dir = snap.sys_root / "devices/system/cpu"
        if cpu_dir.is_dir():
            for p in cpu_dir.glob("cpu[0-9]*/cpufreq/scaling_cur_freq"):
                raw = read_text_safe(p)
                if raw and raw.strip().isdigit():
                    freqs.append(int(raw.strip()) / 1000.0)
        cpu_mhz = (sum(freqs) / len(freqs)) if freqs else None
        if cpu_mhz is not None:
            ctx.record_metric("cpu.freq_mhz", cpu_mhz, snap.ts)

        # 2. GPU 利用率 / 显存 / 频率
        gpu = read_gpu_metrics(snap.sys_root, ctx.tool("nvidia-smi"))
        if gpu["util_pct"] is not None:
            ctx.record_metric("gpu.util_pct", gpu["util_pct"], snap.ts)
        if gpu["vram_used_bytes"] is not None:
            ctx.record_metric("gpu.vram_used_bytes", gpu["vram_used_bytes"], snap.ts)
        if gpu["freq_mhz"] is not None:
            ctx.record_metric("gpu.freq_mhz", gpu["freq_mhz"], snap.ts)

        ctx.patch_current("desktop", {
            "cpu_freq_mhz": round(cpu_mhz, 1) if cpu_mhz is not None else None,
            "gpu_util_pct": gpu["util_pct"],
            "gpu_vram_used_bytes": gpu["vram_used_bytes"],
            "gpu_vram_total_bytes": gpu["vram_total_bytes"],
            "gpu_freq_mhz": gpu["freq_mhz"],
            "gpu_temp_c": gpu["temp_c"],
            "gpu_power_w": gpu["power_w"],
            "ts": int(snap.ts),
        })

    def collect_sensors_and_battery(self, ctx: CollectorContext) -> None:
        now = time.time()
        sys_root = Path("/sys")

        # 1. GPU 温度/功耗
        gpu = read_gpu_metrics(sys_root, ctx.tool("nvidia-smi"))
        if gpu["temp_c"] is not None:
            ctx.record_metric("temp.gpu_c", gpu["temp_c"], now)
        if gpu["power_w"] is not None:
            ctx.record_metric("power.gpu_w", gpu["power_w"], now)

        # 2. 风扇转速（仅内存不落盘）
        fans: Dict[str, int] = {}
        hm_dir = sys_root / "class/hwmon"
        if hm_dir.is_dir():
            for hm in sorted(hm_dir.iterdir()):
                for fp in sorted(hm.glob("fan*_input")):
                    raw = read_text_safe(fp)
                    if raw and raw.strip().isdigit():
                        rpm = int(raw.strip())
                        label = f"{hm.name}:{fp.name[:-6]}"
                        fans[label] = rpm
                        ctx.record_metric("fan.rpm", float(rpm), now, labels={"fan": label})

        # 3. 电池电量 / 充放电功率 / 健康度
        bat = read_battery_metrics(sys_root)
        if bat:
            if bat["pct"] is not None:
                ctx.record_metric("battery.pct", bat["pct"], now)
            if bat["power_w"] is not None:
                ctx.record_metric("battery.power_w", bat["power_w"], now)
            if bat["health_pct"] is not None:
                ctx.record_metric("battery.health_pct", bat["health_pct"], now)

        # 4. 外接 USB 设备变化事件
        usb_now = scan_usb_devices(sys_root)
        if self._last_usb is not None and usb_now != self._last_usb:
            added = usb_now - self._last_usb
            removed = self._last_usb - usb_now
            for vid, pid, prod in sorted(added):
                ctx.store.record_event(
                    category="device",
                    severity="info",
                    source=f"usb:{vid}:{pid}",
                    event_type="usb_connected",
                    message=f"外接 USB 设备接入：{prod} ({vid}:{pid})",
                    details={"vendor_id": vid, "product_id": pid, "product": prod},
                    ts=int(now),
                )
            for vid, pid, prod in sorted(removed):
                ctx.store.record_event(
                    category="device",
                    severity="info",
                    source=f"usb:{vid}:{pid}",
                    event_type="usb_disconnected",
                    message=f"外接 USB 设备断开：{prod} ({vid}:{pid})",
                    details={"vendor_id": vid, "product_id": pid, "product": prod},
                    ts=int(now),
                )
        self._last_usb = usb_now

        ctx.patch_current("desktop", {
            "fans_rpm": fans or None,
            "battery": bat,
            "gpu_temp_c": gpu["temp_c"],
            "gpu_power_w": gpu["power_w"],
            "ts": int(now),
        })
