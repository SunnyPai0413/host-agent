"""Static hardware and system inventory collector (11 categories, change-snapshot only)."""

import json
import os
from pathlib import Path
import platform
import re
from typing import Any, Dict, List, Optional

from .base import CollectorContext, read_text_safe, run_readonly_cmd
from .disk_identity import is_virtual_disk_identity

# 复用 host-info.sh 的 DMI 占位符过滤清单，避免把固件占位词当作真实硬件型号。
DMI_PLACEHOLDERS = frozenset({
    "", "to be filled by o.e.m.", "to be filled by oem", "default string",
    "system product name", "system version", "system manufacturer",
    "not specified", "not applicable", "empty", "oem", "none", "invalid",
    "chassis manufacture", "1234567890", "type1productconfigid",
    "default", "unknown",
})


def _dmi(name: str, sys_root: Path = Path("/sys")) -> Optional[str]:
    raw = read_text_safe(sys_root / "class/dmi/id" / name)
    if raw is None:
        return None
    val = " ".join(raw.splitlines()).strip()
    if val.lower() in DMI_PLACEHOLDERS:
        return None
    return val


def read_os_release(path: Path = Path("/etc/os-release")) -> Dict[str, Optional[str]]:
    fields: Dict[str, Optional[str]] = {
        "os_name": None,
        "os_version": None,
        "os_version_id": None,
        "os_build_id": None,
        "os_pretty_name": None,
        "os_id": None,
    }
    raw = read_text_safe(path)
    if not raw:
        return fields
    values: Dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        v = v.replace('\\"', '"').replace('\\\\', '\\')
        values[k.strip()] = v
    fields["os_name"] = values.get("NAME") or None
    fields["os_version"] = values.get("VERSION") or values.get("VERSION_ID") or None
    fields["os_version_id"] = values.get("VERSION_ID") or None
    fields["os_build_id"] = values.get("BUILD_ID") or None
    fields["os_pretty_name"] = values.get("PRETTY_NAME") or values.get("NAME") or None
    fields["os_id"] = values.get("ID") or None
    return fields


def collect_board_and_system(ctx: CollectorContext, sys_root: Path = Path("/sys")) -> Dict[str, Any]:
    virt = None
    sdv = ctx.tool("systemd-detect-virt") or "systemd-detect-virt"
    rc, out, _ = run_readonly_cmd([sdv], timeout=2.0)
    if rc == 0:
        v = out.strip()
        virt = None if v in ("", "none") else v

    chipset = None
    lspci = ctx.tool("lspci")
    if lspci:
        rc_p, out_p, _ = run_readonly_cmd([lspci, "-mm"], timeout=3.0)
        if rc_p == 0:
            for cls_name in ("ISA bridge", "Host bridge"):
                for line in out_p.splitlines():
                    parts = re.findall(r'"([^"]*)"', line)
                    if len(parts) >= 3 and parts[0] == cls_name:
                        chipset = f"{parts[1]} {parts[2]}".strip()
                        break
                if chipset:
                    break

    return {
        "board_vendor": _dmi("board_vendor", sys_root),
        "board_name": _dmi("board_name", sys_root),
        "product_vendor": _dmi("sys_vendor", sys_root),
        "product_name": _dmi("product_name", sys_root),
        "chipset": chipset,
        "bios_vendor": _dmi("bios_vendor", sys_root),
        "bios_version": _dmi("bios_version", sys_root),
        "bios_date": _dmi("bios_date", sys_root),
        "virtualization": virt,
        "kernel": platform.release(),
        "arch": platform.machine(),
        **read_os_release(),
    }


def collect_cpu_inventory(proc_root: Path = Path("/proc"), sys_root: Path = Path("/sys")) -> Dict[str, Any]:
    model = None
    logical = 0
    phys_ids = set()
    core_pairs = set()
    txt = read_text_safe(proc_root / "cpuinfo") or ""
    cur_phys = None
    for line in txt.splitlines():
        if ":" not in line:
            continue
        k, v = [p.strip() for p in line.split(":", 1)]
        if k == "processor":
            logical += 1
        elif k in ("model name", "Hardware", "Model") and model is None:
            model = v
        elif k == "physical id":
            cur_phys = v
            phys_ids.add(v)
        elif k == "core id":
            core_pairs.add((cur_phys or "0", v))

    caches: List[Dict[str, str]] = []
    cache_dir = sys_root / "devices/system/cpu/cpu0/cache"
    if cache_dir.is_dir():
        for idx in sorted(cache_dir.glob("index*")):
            lvl = (read_text_safe(idx / "level") or "").strip()
            ctype = (read_text_safe(idx / "type") or "").strip()
            size = (read_text_safe(idx / "size") or "").strip()
            if lvl and size:
                caches.append({"level": f"L{lvl}", "type": ctype, "size": size})

    max_khz = read_text_safe(sys_root / "devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
    min_khz = read_text_safe(sys_root / "devices/system/cpu/cpu0/cpufreq/cpuinfo_min_freq")
    return {
        "model": model,
        "arch": platform.machine(),
        "sockets": len(phys_ids) if phys_ids else None,
        "physical_cores": len(core_pairs) if core_pairs else None,
        "logical_threads": logical or os.cpu_count(),
        "caches": caches or None,
        "min_mhz": round(int(min_khz.strip()) / 1000.0, 1) if min_khz and min_khz.strip().isdigit() else None,
        "max_mhz": round(int(max_khz.strip()) / 1000.0, 1) if max_khz and max_khz.strip().isdigit() else None,
    }


def collect_memory_inventory(ctx: CollectorContext, proc_root: Path = Path("/proc")) -> Dict[str, Any]:
    total_bytes = None
    txt = read_text_safe(proc_root / "meminfo") or ""
    for line in txt.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                total_bytes = int(parts[1]) * 1024
            break

    dimms: List[Dict[str, Any]] = []
    ecc = None
    dmidecode = ctx.tool("dmidecode")
    if dmidecode:
        rc, out, _ = run_readonly_cmd([dmidecode, "-t", "memory"], timeout=4.0)
        if rc == 0:
            cur: Dict[str, str] = {}
            in_device = False
            for line in out.splitlines():
                s = line.strip()
                if s.startswith("Error Correction Type:"):
                    ec = s.split(":", 1)[1].strip()
                    if ec.lower() not in ("none", "unknown"):
                        ecc = ec
                if s == "Memory Device":
                    if cur and cur.get("Size", "").lower() not in ("", "no module installed"):
                        dimms.append({
                            "locator": cur.get("Locator"),
                            "size": cur.get("Size"),
                            "type": cur.get("Type"),
                            "speed": cur.get("Configured Memory Speed") or cur.get("Speed"),
                            "manufacturer": cur.get("Manufacturer"),
                            "part_number": cur.get("Part Number"),
                        })
                    cur = {}
                    in_device = True
                elif in_device and ":" in s:
                    k, v = [p.strip() for p in s.split(":", 1)]
                    if v.lower() not in DMI_PLACEHOLDERS:
                        cur[k] = v
            if cur and cur.get("Size", "").lower() not in ("", "no module installed"):
                dimms.append({
                    "locator": cur.get("Locator"),
                    "size": cur.get("Size"),
                    "type": cur.get("Type"),
                    "speed": cur.get("Configured Memory Speed") or cur.get("Speed"),
                    "manufacturer": cur.get("Manufacturer"),
                    "part_number": cur.get("Part Number"),
                })

    return {
        "total_bytes": total_bytes,
        "ecc": ecc,
        "dimms": dimms or None,
    }


def collect_disks_inventory(ctx: CollectorContext, sys_root: Path = Path("/sys")) -> List[Dict[str, Any]]:
    disks: List[Dict[str, Any]] = []
    block_dir = sys_root / "block"
    if not block_dir.is_dir():
        return disks

    smartctl = ctx.tool("smartctl")
    for p in sorted(block_dir.iterdir()):
        name = p.name
        if name.startswith(("loop", "ram", "zram", "dm-", "md", "sr", "fd", "zd")):
            continue
        size_s = (read_text_safe(p / "size") or "").strip()
        if not size_s.isdigit() or int(size_s) == 0:
            continue
        size_bytes = int(size_s) * 512
        rotational = (read_text_safe(p / "queue/rotational") or "").strip()
        model = (read_text_safe(p / "device/model") or "").strip() or None
        vendor = (read_text_safe(p / "device/vendor") or "").strip() or None
        firmware = (read_text_safe(p / "device/rev") or read_text_safe(p / "device/firmware_rev") or "").strip() or None
        serial = (read_text_safe(p / "device/serial") or "").strip() or None
        wwn = (read_text_safe(p / "device/wwid") or "").strip() or None
        iface = "nvme" if name.startswith("nvme") else ("virtio" if name.startswith("vd") else "sata_sas")

        # 分区列表（与物理盘分开建模）
        partitions = []
        for child in sorted(p.iterdir()):
            if child.name.startswith(name) and (child / "partition").is_file():
                psize = (read_text_safe(child / "size") or "").strip()
                partitions.append({
                    "name": child.name,
                    "size_bytes": int(psize) * 512 if psize.isdigit() else None,
                })

        # SMART 静态识别信息：强制 -n standby 避免唤醒休眠机械硬盘
        if smartctl and not name.startswith("vd"):
            rc, out, _ = run_readonly_cmd(
                [smartctl, "-n", "standby", "-j", "-i", f"/dev/{name}"],
                timeout=5.0,
            )
            if rc != -1 and (rc & 2) == 0 and out.strip():
                try:
                    info = json.loads(out)
                    model = info.get("model_name") or model
                    serial = info.get("serial_number") or serial
                    firmware = info.get("firmware_version") or firmware
                    wwn_obj = info.get("wwn")
                    if isinstance(wwn_obj, dict) and wwn_obj.get("naa") is not None:
                        wwn = f"{wwn_obj.get('naa'):x}-{wwn_obj.get('oui', 0):06x}-{wwn_obj.get('id', 0):09x}"
                except ValueError:
                    pass

        disks.append({
            "name": name,
            "id": stable_disk_id(name, sys_root),
            "model": model,
            "vendor": vendor,
            "serial": serial,
            "wwn": wwn,
            "size_bytes": size_bytes,
            "interface": iface,
            "rotational": rotational == "1" if rotational in ("0", "1") else None,
            "firmware": firmware,
            "partitions": partitions,
            "virtual": is_virtual_disk_identity([model], vendor),
        })
    return disks


def _gpu_name_from_lspci(slot: Optional[str], lspci_bin: Optional[str]) -> Optional[str]:
    if not slot or not lspci_bin:
        return None
    rc, out, _ = run_readonly_cmd([lspci_bin, "-mm", "-s", slot], timeout=2.0)
    if rc != 0 or not out.strip():
        return None
    quoted = re.findall(r'"([^"]*)"', out.splitlines()[0])
    if len(quoted) >= 3:
        vendor_name, device_name = quoted[1], quoted[2]
        vendor_name = re.sub(r"\s+(Corporation|Inc\.?|Ltd\.?|Co\.,?\s*Ltd\.?)$", "", vendor_name).strip()
        if device_name and device_name != vendor_name:
            return f"{vendor_name} {device_name}".strip()
        return device_name or vendor_name or None
    return None


def collect_gpus_inventory(ctx: CollectorContext, sys_root: Path = Path("/sys")) -> List[Dict[str, Any]]:
    gpus: List[Dict[str, Any]] = []
    drm_dir = sys_root / "class/drm"
    if not drm_dir.is_dir():
        return gpus
    lspci_bin = ctx.tool("lspci")
    for card in sorted(drm_dir.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev = card / "device"
        if not dev.is_dir():
            continue
        vendor = (read_text_safe(dev / "vendor") or "").strip() or None
        device = (read_text_safe(dev / "device") or "").strip() or None
        driver_link = dev / "driver"
        driver = driver_link.resolve().name if driver_link.is_symlink() else None
        slot = None
        try:
            if dev.is_symlink():
                resolved = dev.resolve().name
                if re.match(r"^[0-9a-fA-F]{4}:", resolved):
                    slot = resolved
        except OSError:
            slot = None
        name = _gpu_name_from_lspci(slot, lspci_bin)
        vram_raw = (read_text_safe(dev / "mem_info_vram_total") or "").strip()
        if not vram_raw.isdigit():
            vram_raw = (read_text_safe(dev / "lmem_total_bytes") or "").strip()
        gpus.append({
            "card": card.name,
            "name": name,
            "pci_slot": slot,
            "vendor_id": vendor,
            "device_id": device,
            "driver": driver,
            "vram_total_bytes": int(vram_raw) if vram_raw.isdigit() else None,
        })
    return gpus


def collect_nics_and_sfp_inventory(ctx: CollectorContext, sys_root: Path = Path("/sys")) -> List[Dict[str, Any]]:
    nics: List[Dict[str, Any]] = []
    net_dir = sys_root / "class/net"
    if not net_dir.is_dir():
        return nics
    ethtool = ctx.tool("ethtool")
    for p in sorted(net_dir.iterdir()):
        name = p.name
        if name == "lo" or name.startswith(("veth", "docker", "br-", "virbr")):
            continue
        mac = (read_text_safe(p / "address") or "").strip() or None
        oper = (read_text_safe(p / "operstate") or "").strip() or None
        speed_s = (read_text_safe(p / "speed") or "").strip()
        speed_mbps = int(speed_s) if speed_s.lstrip("-").isdigit() and int(speed_s) > 0 else None
        driver_link = p / "device/driver"
        driver = driver_link.resolve().name if driver_link.is_symlink() else None
        sfp_info: Optional[Dict[str, Any]] = None
        if ethtool and driver and not name.startswith(("tailscale", "ppp", "wg")):
            rc, out, _ = run_readonly_cmd([ethtool, "-m", name], timeout=2.0)
            if rc == 0 and out.strip():
                sfp_info = _parse_ethtool_module_static(out)
        nics.append({
            "name": name,
            "mac": mac,
            "operstate": oper,
            "speed_mbps": speed_mbps,
            "driver": driver,
            "sfp": sfp_info,
        })
    return nics


def _parse_ethtool_module_static(stdout: str) -> Dict[str, Optional[str]]:
    fields = {}
    for line in stdout.splitlines():
        if ":" not in line:
            continue
        k, v = [p.strip() for p in line.split(":", 1)]
        lk = k.lower()
        if lk == "vendor name":
            fields["vendor"] = v
        elif lk == "vendor pn":
            fields["part_number"] = v
        elif lk == "vendor sn":
            fields["serial"] = v
        elif lk == "laser wavelength":
            fields["wavelength"] = v
        elif lk == "transceiver type":
            fields["transceiver"] = v
    return fields or None


def collect_pcie_inventory(sys_root: Path = Path("/sys")) -> List[Dict[str, Any]]:
    devs: List[Dict[str, Any]] = []
    pci_dir = sys_root / "bus/pci/devices"
    if not pci_dir.is_dir():
        return devs
    for p in sorted(pci_dir.iterdir()):
        cur_spd = (read_text_safe(p / "current_link_speed") or "").strip() or None
        cur_w = (read_text_safe(p / "current_link_width") or "").strip() or None
        max_spd = (read_text_safe(p / "max_link_speed") or "").strip() or None
        max_w = (read_text_safe(p / "max_link_width") or "").strip() or None
        if not cur_spd and not max_spd:
            continue
        driver = (p / "driver").resolve().name if (p / "driver").is_symlink() else None
        devs.append({
            "slot": p.name,
            "vendor": (read_text_safe(p / "vendor") or "").strip() or None,
            "device": (read_text_safe(p / "device") or "").strip() or None,
            "class": (read_text_safe(p / "class") or "").strip() or None,
            "driver": driver,
            "current_link": f"{cur_spd} x{cur_w}" if cur_spd and cur_w else cur_spd,
            "max_link": f"{max_spd} x{max_w}" if max_spd and max_w else max_spd,
        })
    return devs


def collect_power_and_peripherals(sys_root: Path = Path("/sys")) -> Dict[str, Any]:
    power_supplies: List[Dict[str, Any]] = []
    ps_dir = sys_root / "class/power_supply"
    if ps_dir.is_dir():
        for p in sorted(ps_dir.iterdir()):
            power_supplies.append({
                "name": p.name,
                "type": (read_text_safe(p / "type") or "").strip() or None,
                "manufacturer": (read_text_safe(p / "manufacturer") or "").strip() or None,
                "model": (read_text_safe(p / "model_name") or "").strip() or None,
            })

    usb_devices: List[Dict[str, Any]] = []
    usb_dir = sys_root / "bus/usb/devices"
    if usb_dir.is_dir():
        for p in sorted(usb_dir.iterdir()):
            vid = (read_text_safe(p / "idVendor") or "").strip()
            pid = (read_text_safe(p / "idProduct") or "").strip()
            if not vid or not pid:
                continue
            usb_devices.append({
                "bus_id": p.name,
                "vendor_id": vid,
                "product_id": pid,
                "manufacturer": (read_text_safe(p / "manufacturer") or "").strip() or None,
                "product": (read_text_safe(p / "product") or "").strip() or None,
            })

    ipmi_present = Path("/dev/ipmi0").exists()
    return {
        "power_supplies": power_supplies or None,
        "usb_devices": usb_devices or None,
        "ipmi_present": ipmi_present,
    }


def collect_full_inventory(ctx: CollectorContext) -> Dict[str, Any]:
    """Collect all 11 static hardware & system categories for change-only snapshot."""
    return {
        "hostname": ctx.config.hostname,
        "host_class": ctx.config.monitoring.host_class,
        "profiles": list(ctx.config.monitoring.profiles),
        "board": collect_board_and_system(ctx),
        "cpu": collect_cpu_inventory(),
        "memory": collect_memory_inventory(ctx),
        "disks": collect_disks_inventory(ctx),
        "gpus": collect_gpus_inventory(ctx),
        "nics": collect_nics_and_sfp_inventory(ctx),
        "pcie": collect_pcie_inventory(),
        "power_and_peripherals": collect_power_and_peripherals(),
    }
