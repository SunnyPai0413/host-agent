"""Hardware-driven GPU collector for Intel / AMD / NVIDIA, including multi-GPU hosts."""

from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd

VENDOR_NAMES = {
    "0x10de": "NVIDIA",
    "0x1002": "AMD",
    "0x8086": "Intel",
}


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text.upper() in ("N/A", "[N/A]", "[NOT SUPPORTED]", "UNKNOWN"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _int_text(path: Path) -> Optional[int]:
    raw = read_text_safe(path)
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _first_int(paths: List[Path]) -> Optional[int]:
    for path in paths:
        value = _int_text(path)
        if value is not None:
            return value
    return None


def pci_name_from_lspci(slot: str, lspci_bin: Optional[str]) -> Optional[str]:
    if not lspci_bin or not slot:
        return None
    rc, out, _ = run_readonly_cmd([lspci_bin, "-mm", "-s", slot], timeout=2.0)
    if rc != 0 or not out.strip():
        return None
    quoted = re.findall(r'"([^"]*)"', out.splitlines()[0])
    if len(quoted) >= 3:
        vendor, device = quoted[1], quoted[2]
        vendor = re.sub(r"\s+(Corporation|Inc\.?|Ltd\.?|Co\.,?\s*Ltd\.?)$", "", vendor).strip()
        if device and device != vendor:
            return f"{vendor} {device}".strip()
        return device or vendor or None
    return None


def _read_hwmon(device: Path) -> Dict[str, Optional[float]]:
    out: Dict[str, Optional[float]] = {"temp_c": None, "power_w": None, "freq_mhz": None}
    hwmon_dirs: List[Path] = []
    hm = device / "hwmon"
    if hm.is_dir():
        hwmon_dirs.extend(sorted(p for p in hm.iterdir() if p.is_dir()))
    for d in hwmon_dirs:
        if out["temp_c"] is None:
            raw = _int_text(d / "temp1_input")
            if raw is not None:
                out["temp_c"] = raw / 1000.0
        if out["power_w"] is None:
            raw = _first_int([d / "power1_average", d / "power1_input"])
            if raw is not None:
                out["power_w"] = raw / 1_000_000.0
        if out["freq_mhz"] is None:
            raw = _int_text(d / "freq1_input")
            if raw is not None:
                out["freq_mhz"] = raw / 1_000_000.0
    return out


def _first_existing_float(paths: List[Path]) -> Optional[float]:
    for path in paths:
        raw = _int_text(path)
        if raw is not None:
            return float(raw)
    return None


def _intel_idle_files(device: Path) -> List[Path]:
    files: List[Path] = []
    for pattern in (
        "tile*/gt*/gtidle/idle_residency_ms",
        "gt/gt*/gtidle/idle_residency_ms",
        "tile*/gt*/gt*/gtidle/idle_residency_ms",
    ):
        for p in sorted(device.glob(pattern)):
            if p.is_file() and p not in files:
                files.append(p)
    return files


class GpuCollector:
    """Collect per-device GPU metrics independently of the Desktop role."""

    def __init__(self):
        self._prev_idle: Dict[str, Tuple[float, float]] = {}
        self._last_recorded: Dict[Tuple[str, str], float] = {}

    def _due(self, ctx: CollectorContext, metric: str, gpu_id: str, now: float) -> bool:
        mcfg = ctx.metric_cfg(metric)
        if mcfg is None:
            return False
        interval = max(1.0, float(mcfg.get("interval_sec", 5.0)))
        key = (metric, gpu_id)
        prev = self._last_recorded.get(key)
        if prev is not None and now - prev < interval * 0.9:
            return False
        self._last_recorded[key] = now
        return True

    def _read_drm_device(
        self,
        card: Path,
        *,
        lspci_bin: Optional[str],
        now_mono: float,
    ) -> Optional[Dict[str, Any]]:
        device = card / "device"
        if not device.is_dir():
            return None
        vendor_id = (read_text_safe(device / "vendor") or "").strip().lower() or None
        device_id = (read_text_safe(device / "device") or "").strip().lower() or None
        driver = None
        drv = device / "driver"
        if drv.is_symlink():
            try:
                driver = drv.resolve().name
            except OSError:
                driver = None
        slot = None
        try:
            if device.is_symlink():
                slot = device.resolve().name
        except OSError:
            slot = None
        if not slot or not re.match(r"^[0-9a-fA-F]{4}:", slot):
            slot = None
        gpu_id = f"pci:{slot}" if slot else f"drm:{card.name}"
        name = pci_name_from_lspci(slot or "", lspci_bin)
        if not name:
            label = read_text_safe(device / "label")
            if label and label.strip():
                name = label.strip()
        if not name:
            vname = VENDOR_NAMES.get(vendor_id or "", "GPU")
            name = f"{vname} {device_id}" if device_id else vname

        util = None
        raw_busy = _int_text(device / "gpu_busy_percent")
        if raw_busy is not None:
            util = float(raw_busy)
        else:
            idle_files = _intel_idle_files(device)
            if idle_files:
                idle_vals = [_int_text(p) for p in idle_files]
                if all(v is not None for v in idle_vals):
                    total_idle = float(sum(v for v in idle_vals if v is not None))
                    prev = self._prev_idle.get(gpu_id)
                    self._prev_idle[gpu_id] = (total_idle, now_mono)
                    if prev is not None:
                        prev_idle, prev_mono = prev
                        dt_ms = (now_mono - prev_mono) * 1000.0
                        d_idle = total_idle - prev_idle
                        if dt_ms > 0 and d_idle >= 0:
                            busy = 100.0 * (1.0 - d_idle / (dt_ms * len(idle_files)))
                            util = max(0.0, min(100.0, busy))

        vram_used = _first_existing_float([
            device / "mem_info_vram_used",
            device / "lmem_used_bytes",
            device / "tile0/lmem_used_bytes",
        ])
        vram_total = _first_existing_float([
            device / "mem_info_vram_total",
            device / "lmem_total_bytes",
            device / "tile0/lmem_total_bytes",
        ])
        if vram_used is None or vram_total is None:
            for p in sorted(device.glob("tile*/lmem_used_bytes")):
                vram_used = _first_existing_float([p])
                if vram_used is not None:
                    break
            for p in sorted(device.glob("tile*/lmem_total_bytes")):
                vram_total = _first_existing_float([p])
                if vram_total is not None:
                    break

        hw = _read_hwmon(device)
        freq = hw["freq_mhz"]
        if freq is None:
            for p in (
                device / "gt/gt0/freq0/cur_freq",
                device / "tile0/gt0/freq0/cur_freq",
                device / "tile0/gt0/freq0/act_freq",
            ):
                raw = _int_text(p)
                if raw is not None:
                    freq = raw / 1_000_000.0 if raw > 100000 else float(raw)
                    break
        return {
            "id": gpu_id,
            "card": card.name,
            "vendor": VENDOR_NAMES.get(vendor_id or "", vendor_id),
            "vendor_id": vendor_id,
            "device_id": device_id,
            "name": name,
            "pci": slot,
            "driver": driver,
            "util_pct": util,
            "vram_used_bytes": vram_used,
            "vram_total_bytes": vram_total,
            "temp_c": hw["temp_c"],
            "power_w": hw["power_w"],
            "freq_mhz": freq,
            "available": True,
        }

    def _collect_drm(self, ctx: CollectorContext, snap: TickSnapshot) -> List[Dict[str, Any]]:
        drm_dir = snap.sys_root / "class/drm"
        if not drm_dir.is_dir():
            return []
        lspci_bin = ctx.tool("lspci")
        devices: List[Dict[str, Any]] = []
        for card in sorted(drm_dir.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev = self._read_drm_device(card, lspci_bin=lspci_bin, now_mono=snap.mono)
            if dev is not None:
                devices.append(dev)
        return devices

    def _collect_nvidia(self, ctx: CollectorContext) -> List[Dict[str, Any]]:
        smi = ctx.tool("nvidia-smi")
        if not smi:
            return []
        rc, out, _ = run_readonly_cmd(
            [
                smi,
                "--query-gpu=index,uuid,pci.bus_id,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,clocks.gr",
                "--format=csv,noheader,nounits",
            ],
            timeout=3.0,
        )
        if rc != 0 or not out.strip():
            return []
        devices: List[Dict[str, Any]] = []
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 10:
                continue
            idx, uuid, pci_bus, name, util, mem_used, mem_total, temp, power, clk = parts[:10]
            gpu_id = f"nvidia:{uuid}" if uuid and uuid.upper() != "N/A" else (f"pci:{pci_bus}" if pci_bus else f"nvidia:{idx}")
            util_v = _num(util)
            mem_used_v = _num(mem_used)
            mem_total_v = _num(mem_total)
            devices.append({
                "id": gpu_id,
                "card": pci_bus or f"nvidia{idx}",
                "vendor": "NVIDIA",
                "vendor_id": "0x10de",
                "device_id": None,
                "name": name if name and name.upper() != "N/A" else "NVIDIA GPU",
                "pci": pci_bus if pci_bus and pci_bus.upper() != "N/A" else None,
                "driver": "nvidia",
                "util_pct": util_v,
                "vram_used_bytes": mem_used_v * 1024 * 1024 if mem_used_v is not None else None,
                "vram_total_bytes": mem_total_v * 1024 * 1024 if mem_total_v is not None else None,
                "temp_c": _num(temp),
                "power_w": _num(power),
                "freq_mhz": _num(clk),
                "available": True,
            })
        return devices

    def collect_fast(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        drm_devices = self._collect_drm(ctx, snap)
        nvidia_devices = self._collect_nvidia(ctx)
        if nvidia_devices:
            nvidia_ids = {d["pci"] for d in nvidia_devices if d.get("pci")}
            drm_devices = [
                d for d in drm_devices
                if not (d.get("vendor_id") == "0x10de" or (d.get("pci") and d["pci"] in nvidia_ids))
            ]
        devices = sorted(drm_devices + nvidia_devices, key=lambda d: d["id"])
        now = snap.ts
        if not devices:
            ctx.patch_current("gpu", {"devices": [], "available": False, "ts": int(now)})
            return
        for d in devices:
            d["ts"] = int(now)
            labels = {"gpu": d["id"]}
            if d.get("util_pct") is not None and self._due(ctx, "gpu.util_pct", d["id"], now):
                ctx.record_metric("gpu.util_pct", d["util_pct"], now, labels=labels)
            if d.get("vram_used_bytes") is not None and self._due(ctx, "gpu.vram_used_bytes", d["id"], now):
                ctx.record_metric("gpu.vram_used_bytes", d["vram_used_bytes"], now, labels=labels)
            if d.get("freq_mhz") is not None and self._due(ctx, "gpu.freq_mhz", d["id"], now):
                ctx.record_metric("gpu.freq_mhz", d["freq_mhz"], now, labels=labels)
            if d.get("temp_c") is not None and self._due(ctx, "temp.gpu_c", d["id"], now):
                ctx.record_metric("temp.gpu_c", d["temp_c"], now, labels=labels)
            if d.get("power_w") is not None and self._due(ctx, "power.gpu_w", d["id"], now):
                ctx.record_metric("power.gpu_w", d["power_w"], now, labels=labels)
        ctx.patch_current("gpu", {"devices": devices, "available": True, "ts": int(now)})
