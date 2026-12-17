"""Stable disk identifiers shared by system, inventory, and SMART collectors."""

from pathlib import Path
from typing import Any, Dict, Optional

from .base import read_text_safe


def _first_text(*paths: Path) -> Optional[str]:
    for path in paths:
        raw = read_text_safe(path)
        if raw is not None:
            value = " ".join(raw.splitlines()).strip()
            if value:
                return value
    return None


def stable_disk_id(name: str, sys_root: Path = Path("/sys")) -> str:
    """Return a device-name independent identifier (prefer WWN, then serial)."""
    block = sys_root / "block" / name
    wwid = _first_text(block / "device/wwid", block / "device/vpd_pg83")
    if wwid:
        return f"wwn:{wwid}"
    serial = _first_text(block / "device/serial", block / "serial", block / "device/vpd_pg80")
    if serial:
        return f"serial:{serial}"
    wwn = _first_text(block / "device/wwn")
    if wwn:
        return f"wwn:{wwn}"
    return f"dev:{name}"


def disk_identity(name: str, sys_root: Path = Path("/sys")) -> Dict[str, Any]:
    """Read static identity fields for a block device from sysfs."""
    block = sys_root / "block" / name
    model = _first_text(block / "device/model", block / "device/name")
    vendor = _first_text(block / "device/vendor")
    serial = _first_text(block / "device/serial", block / "serial")
    wwn = _first_text(block / "device/wwid")
    firmware = _first_text(block / "device/rev", block / "device/firmware_rev")
    rotational_raw = _first_text(block / "queue/rotational")
    rotational = None
    if rotational_raw in ("0", "1"):
        rotational = rotational_raw == "1"
    iface = "nvme" if name.startswith("nvme") else ("virtio" if name.startswith("vd") else "sata_sas")
    return {
        "id": stable_disk_id(name, sys_root),
        "name": name,
        "model": model,
        "vendor": vendor,
        "serial": serial,
        "wwn": wwn,
        "firmware": firmware,
        "rotational": rotational,
        "interface": iface,
    }
