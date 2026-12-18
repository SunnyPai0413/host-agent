"""Stable disk identifiers and shared virtual-disk model recognition.

The model rules in this module are deliberately conservative: only explicit,
well-known virtual disk model strings (or a known virtualization vendor paired
with an explicit virtual disk model) are treated as virtual.  Device names,
bus types, PCI vendor IDs, VM roles/hostnames and broad keywords such as
"Virtual", "Disk" or "NVMe" are never sufficient on their own.
"""

import json
from pathlib import Path
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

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


# Known vendor prefixes sometimes concatenated into smartctl/sysfs model strings,
# e.g. smartctl reports "VMware, VMware Virtual S" while sysfs reports
# "VMware Virtual S".  Only the comma-qualified vendor label is stripped so the
# actual model portion remains intact for explicit matching.
_KNOWN_VENDOR_PREFIXES = (
    "vmware,",
    "microsoft,",
    "msft,",
    "qemu,",
    "virtualbox,",
    "innotek,",
    "xen,",
    "xensource,",
    "parallels,",
    "amazon,",
    "aws,",
    "virtio,",
)

_VIRTUAL_PLATFORM_VENDOR_PREFIXES = (
    "vmware",
    "microsoft",
    "msft",
    "hyper-v",
    "hyperv",
    "qemu",
    "virtualbox",
    "innotek",
    "oracle vm",
    "xen",
    "xensource",
    "parallels",
    "amazon",
    "aws",
    "virtio",
)

# Conservative list of real hardware disk vendors.  If the vendor field clearly
# identifies a physical disk vendor while the model happens to look virtual,
# metadata is contradictory; keep collecting instead of filtering.
_PHYSICAL_VENDOR_HINTS = (
    "samsung",
    "intel",
    "western digital",
    "wdc",
    "wd ",
    "seagate",
    "toshiba",
    "kioxia",
    "micron",
    "crucial",
    "sandisk",
    "kingston",
    "sk hynix",
    "hynix",
    "hitachi",
    "hgst",
    "ibm",
    "dell",
    "hpe",
    "hewlett",
    "lenovo",
    "netapp",
    "synology",
    "qnap",
    "adata",
    "corsair",
    "sabrent",
    "transcend",
    "pny",
    "lexar",
    "patriot",
    "mushkin",
    "gigabyte",
    "asustek",
    "asus",
    "lsi",
    "areca",
    "adaptec",
    "solidigm",
    "umis",
    "biwin",
    "hikvision",
    "dahua",
    "ramaxel",
    "union memory",
    "longsys",
    "fanxiang",
    "gloway",
    "aigo",
    "colorful",
)

# Explicit complete models (after normalization) verified on real devices and
# from common virtualization platforms.
_EXACT_VIRTUAL_MODELS: Dict[str, str] = {
    "vmware virtual nvme disk": "vmware",
    "vmware virtual s": "vmware",
    "vmware virtual sata hard drive": "vmware",
    "vmware virtual sata disk": "vmware",
    "vmware virtual scsi disk": "vmware",
    "vmware virtual scsi hard disk": "vmware",
    "vmware virtual ide disk": "vmware",
    "vmware virtual ide hard disk": "vmware",
    "vmware virtual disk": "vmware",
    "vmware virtual hard disk": "vmware",
    "qemu harddisk": "qemu",
    "qemu nvme ctrl": "qemu",
    "virtio block device": "virtio",
    "msft virtual disk": "hyperv",
    "microsoft virtual disk": "hyperv",
    "vbox harddisk": "virtualbox",
    "xensrc pvdisk": "xen",
    "amazon elastic block store": "aws_ebs",
    "parallels virtual disk": "parallels",
    "parallels virtual hard disk": "parallels",
}

# Restricted regular expressions for models that carry a numeric suffix.
_VIRTUAL_MODEL_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"^virtual hdd \d+$"), "parallels"),
    (re.compile(r"^parallels virtual hdd \d+$"), "parallels"),
    (re.compile(r"^vmware virtual nvme disk(?: \d+)?$"), "vmware"),
)

_VMWARE_VENDOR_MODELS = frozenset({
    "virtual disk",
    "virtual hard disk",
    "virtual s",
    "virtual sata hard drive",
})

_HYPERV_VENDOR_MODELS = frozenset({
    "virtual disk",
    "virtual hard disk",
})


def normalize_disk_vendor(value: Optional[str]) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\x00", " ")
    return " ".join(text.strip().split()).casefold()


def _normalized_raw_model(value: Optional[str]) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\x00", " ")
    return " ".join(text.strip().split()).casefold()


def _split_vendor_prefix(text: str) -> Tuple[Optional[str], str]:
    for prefix in _KNOWN_VENDOR_PREFIXES:
        if text.startswith(prefix):
            vendor = prefix.rstrip(",").strip()
            remainder = text[len(prefix):].strip()
            return vendor, remainder
    return None, text


def normalize_disk_model(value: Optional[str]) -> str:
    """Normalize a disk model for explicit rule matching.

    Handles case, leading/trailing whitespace, repeated whitespace and known
    comma-qualified vendor prefixes (for example ``VMware, VMware Virtual S``).
    """
    raw = _normalized_raw_model(value)
    if not raw:
        return ""
    _, remainder = _split_vendor_prefix(raw)
    return " ".join(remainder.split())


def _vendor_is_virtual_platform(vendor: str) -> bool:
    if not vendor:
        return False
    return any(vendor.startswith(prefix) for prefix in _VIRTUAL_PLATFORM_VENDOR_PREFIXES)


def _vendor_is_physical(vendor: str) -> bool:
    if not vendor or _vendor_is_virtual_platform(vendor):
        return False
    return any(vendor.startswith(hint) for hint in _PHYSICAL_VENDOR_HINTS)


def _model_platform(model_norm: str, vendor_norm: str, prefix_vendor: Optional[str]) -> Optional[str]:
    if not model_norm:
        return None
    platform = _EXACT_VIRTUAL_MODELS.get(model_norm)
    if platform:
        return platform
    for pattern, pattern_platform in _VIRTUAL_MODEL_PATTERNS:
        if pattern.match(model_norm):
            return pattern_platform

    vendors = [vendor_norm] if vendor_norm else []
    if prefix_vendor:
        vendors.append(prefix_vendor)
    for vendor in vendors:
        if not vendor:
            continue
        if vendor.startswith("vmware") and model_norm in _VMWARE_VENDOR_MODELS:
            return "vmware"
        if (vendor.startswith("msft") or vendor.startswith("microsoft") or vendor.startswith("hyper")) and (
            model_norm in _HYPERV_VENDOR_MODELS
        ):
            return "hyperv"
    return None


def virtual_disk_platform(model: Optional[str], vendor: Optional[str] = None) -> Optional[str]:
    """Return a platform identifier when model/vendor explicitly identifies a virtual disk."""
    raw_model = _normalized_raw_model(model)
    if not raw_model:
        return None
    vendor_norm = normalize_disk_vendor(vendor)
    prefix_vendor, _ = _split_vendor_prefix(raw_model)
    if _vendor_is_physical(vendor_norm):
        # Contradictory metadata: never filter a real passthrough disk on a
        # virtual-looking model string alone.
        return None
    model_norm = normalize_disk_model(model)
    platform = _model_platform(model_norm, vendor_norm, prefix_vendor)
    if platform is None and raw_model != model_norm:
        # Some inputs may already contain the vendor prefix without a comma;
        # only retry the explicit exact table, never generic keyword matching.
        platform = _EXACT_VIRTUAL_MODELS.get(model_norm)
    return platform


def is_virtual_disk(model: Optional[str], vendor: Optional[str] = None) -> bool:
    """True only when the model (and optional vendor) explicitly matches a known virtual disk."""
    return virtual_disk_platform(model, vendor) is not None


def is_virtual_disk_identity(
    models: Optional[Iterable[Optional[str]]] = None,
    vendor: Optional[str] = None,
) -> bool:
    """Classify a disk from one or more model observations.

    Missing/unknown models never match.  If available model observations
    disagree (one virtual-looking and another clearly not matching), the
    metadata is treated as conflicting and collection is preserved.
    """
    if models is None:
        return False
    seen: List[str] = []
    for item in models:
        norm = normalize_disk_model(item)
        if not norm or norm in seen:
            continue
        seen.append(norm)
    if not seen:
        return False
    results = [is_virtual_disk(item, vendor) for item in seen]
    return all(results)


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
        "virtual": is_virtual_disk(model, vendor),
    }


# ---------------------------------------------------------------------------
# Read-only historical disk.temp_c filtering (uses the shared rules above)
# ---------------------------------------------------------------------------

DISK_TEMP_METRIC = "disk.temp_c"
_LABEL_KEYS = ("disk", "dev", "device", "name", "id")


def parse_series_key(key: str) -> Tuple[str, Dict[str, Any]]:
    if "|" not in key:
        return key, {}
    metric, raw_labels = key.split("|", 1)
    try:
        labels = json.loads(raw_labels)
    except (TypeError, ValueError):
        labels = {}
    if not isinstance(labels, dict):
        labels = {}
    return metric, labels


def _label_values(labels: Any) -> List[str]:
    if not isinstance(labels, dict):
        return []
    values: List[str] = []
    for key in _LABEL_KEYS:
        value = labels.get(key)
        if isinstance(value, str) and value.strip():
            text = value.strip()
            if text not in values:
                values.append(text)
    if not values:
        for value in labels.values():
            if isinstance(value, str) and value.strip():
                text = value.strip()
                if text not in values:
                    values.append(text)
    return values


def _label_kind(value: str) -> Tuple[str, str]:
    if value.startswith("serial:"):
        return "stable", value
    if value.startswith("wwn:"):
        return "stable", value
    if value.startswith("dev:"):
        return "dev", value[4:]
    if value.startswith("/dev/"):
        return "dev", value[5:]
    return "dev", value


def _identity_aliases(
    *,
    name: Optional[str],
    stable_id: Optional[str],
    serial: Optional[str],
    wwn: Optional[str],
) -> Tuple[List[str], List[str]]:
    stable_aliases: List[str] = []
    dev_names: List[str] = []
    if stable_id and isinstance(stable_id, str):
        if stable_id.startswith(("serial:", "wwn:")):
            stable_aliases.append(stable_id)
        elif stable_id.startswith("dev:"):
            dev_names.append(stable_id[4:])
    if serial and isinstance(serial, str):
        stable_aliases.append(f"serial:{serial}")
    if wwn and isinstance(wwn, str):
        if wwn.startswith("wwn:"):
            stable_aliases.append(wwn)
        else:
            stable_aliases.append(f"wwn:{wwn}")
    if name and isinstance(name, str):
        dev_names.append(name)
    # Stable IDs may also carry a device-name alias (dev:...).
    return list(dict.fromkeys(stable_aliases)), list(dict.fromkeys(dev_names))


class DiskTempHistoryFilter:
    """Read-only identity context used to filter historical disk.temp_c results."""

    def __init__(
        self,
        current_snapshot: Optional[Dict[str, Any]],
        inventory_snapshots: Sequence[Dict[str, Any]],
    ):
        # alias -> list of virtual flags observed
        self._stable_observations: Dict[str, List[bool]] = {}
        # device name -> [(captured_at, virtual)]
        self._dev_snapshot_observations: Dict[str, List[Tuple[int, bool]]] = {}
        # device name -> current virtual flag / observation time
        self._dev_current_observations: Dict[str, bool] = {}
        self._dev_current_ts: Dict[str, int] = {}

        for snap in inventory_snapshots:
            if not isinstance(snap, dict):
                continue
            captured_at = snap.get("captured_at")
            if not isinstance(captured_at, int):
                continue
            inventory = snap.get("inventory")
            if not isinstance(inventory, dict):
                continue
            for disk in inventory.get("disks") or []:
                if not isinstance(disk, dict):
                    continue
                model = disk.get("model")
                vendor = disk.get("vendor")
                virtual = is_virtual_disk_identity([model], vendor)
                self._record_identity(
                    name=disk.get("name"),
                    stable_id=disk.get("id") or disk.get("stable_id"),
                    serial=disk.get("serial"),
                    wwn=disk.get("wwn"),
                    virtual=virtual,
                    ts=captured_at,
                    current=False,
                )

        current = current_snapshot if isinstance(current_snapshot, dict) else {}
        storage = current.get("storage") if isinstance(current.get("storage"), dict) else {}
        smart = storage.get("smart") if isinstance(storage.get("smart"), dict) else {}
        current_ts = storage.get("ts") if isinstance(storage.get("ts"), int) else None
        if current_ts is None:
            collected = [
                int(e.get("collected_at") or e.get("last_attempt_at"))
                for e in smart.values()
                if isinstance(e, dict) and (isinstance(e.get("collected_at"), int) or isinstance(e.get("last_attempt_at"), int))
            ]
            current_ts = max(collected) if collected else int(time.time())
        for dev_name, entry in smart.items():
            if not isinstance(entry, dict):
                continue
            model = entry.get("model")
            vendor = entry.get("vendor")
            virtual = bool(entry.get("virtual")) or is_virtual_disk_identity([model], vendor)
            name = entry.get("device") or dev_name
            self._record_identity(
                name=name,
                stable_id=entry.get("stable_id") or entry.get("id") or f"dev:{dev_name}",
                serial=entry.get("serial"),
                wwn=None,
                virtual=virtual,
                ts=None,
                current=True,
                current_ts=current_ts,
            )

    def _record_identity(
        self,
        *,
        name: Any,
        stable_id: Any,
        serial: Any,
        wwn: Any,
        virtual: bool,
        ts: Optional[int],
        current: bool,
        current_ts: Optional[int] = None,
    ) -> None:
        stable_aliases, dev_names = _identity_aliases(
            name=name if isinstance(name, str) else None,
            stable_id=stable_id if isinstance(stable_id, str) else None,
            serial=serial if isinstance(serial, str) else None,
            wwn=wwn if isinstance(wwn, str) else None,
        )
        for alias in stable_aliases:
            self._stable_observations.setdefault(alias, []).append(bool(virtual))
        for dev in dev_names:
            if current or ts is None:
                self._dev_current_observations[dev] = bool(virtual)
                if current_ts is not None:
                    self._dev_current_ts[dev] = int(current_ts)
            else:
                self._dev_snapshot_observations.setdefault(dev, []).append((int(ts), bool(virtual)))

    def _stable_virtual(self, alias: str) -> Optional[bool]:
        flags = self._stable_observations.get(alias)
        if not flags:
            return None
        if all(flags):
            return True
        if not any(flags):
            return False
        return None

    def _dev_observations(self, name: str) -> List[Tuple[int, bool]]:
        obs = self._dev_snapshot_observations.get(name)
        if obs:
            return sorted(obs, key=lambda item: item[0])
        return []

    def _classify_label_global(self, label: str) -> Optional[bool]:
        kind, value = _label_kind(label)
        if kind == "stable":
            return self._stable_virtual(value)
        flags: List[bool] = [flag for _, flag in self._dev_snapshot_observations.get(value, [])]
        if value in self._dev_current_observations:
            flags.append(self._dev_current_observations[value])
        if not flags:
            return None
        if all(flags):
            return True
        if not any(flags):
            return False
        return None

    def _classify_label_at(self, label: str, ts: int) -> Optional[bool]:
        kind, value = _label_kind(label)
        if kind == "stable":
            return self._stable_virtual(value)
        obs = self._dev_observations(value)
        if obs:
            chosen: Optional[Tuple[int, bool]] = None
            for item in obs:
                if item[0] <= ts:
                    chosen = item
                else:
                    break
            current_val = self._dev_current_observations.get(value)
            current_ts = self._dev_current_ts.get(value)
            if current_val is not None and current_ts is not None and current_ts <= ts:
                if chosen is None or current_ts >= chosen[0]:
                    return current_val
            if chosen is not None:
                return chosen[1]
            if len(obs) == 1:
                # A single inventory snapshot is the only identity evidence;
                # use it rather than dropping or guessing by temperature value.
                return obs[0][1]
            return None
        if value in self._dev_current_observations:
            return self._dev_current_observations[value]
        return None

    def _combined(self, results: Sequence[Optional[bool]]) -> Optional[bool]:
        known = [r for r in results if r is not None]
        if not known:
            return None
        if all(known):
            return True
        if not any(known):
            return False
        # Conflicting identities: never guess; preserve the data.
        return None

    def series_is_virtual(self, metric: Optional[str], labels: Any) -> bool:
        if metric != DISK_TEMP_METRIC:
            return False
        values = _label_values(labels)
        if not values:
            return False
        verdict = self._combined([self._classify_label_global(v) for v in values])
        return verdict is True

    def point_is_virtual(self, metric: Optional[str], labels: Any, ts: int) -> bool:
        if metric != DISK_TEMP_METRIC:
            return False
        values = _label_values(labels)
        if not values:
            return False
        verdict = self._combined([self._classify_label_at(v, int(ts)) for v in values])
        return verdict is True

    def filter_columnar_result(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """Filter persisted columnar query output without touching SQLite."""
        if not isinstance(result, dict):
            return result
        timestamps = list(result.get("timestamps") or [])
        series = result.get("series") if isinstance(result.get("series"), dict) else {}
        if not series:
            return result

        new_series: Dict[str, Any] = {}
        changed = False
        for key, entry in series.items():
            if not isinstance(entry, dict) or entry.get("metric") != DISK_TEMP_METRIC:
                new_series[key] = entry
                continue
            labels = entry.get("labels") if isinstance(entry.get("labels"), dict) else {}
            if self.series_is_virtual(DISK_TEMP_METRIC, labels):
                changed = True
                continue
            if not timestamps:
                new_series[key] = entry
                continue
            mask: List[bool] = []
            any_filtered = False
            for ts in timestamps:
                filtered = self.point_is_virtual(DISK_TEMP_METRIC, labels, int(ts))
                if filtered:
                    any_filtered = True
                mask.append(not filtered)
            if not any_filtered:
                new_series[key] = entry
                continue
            changed = True
            if not any(mask):
                continue
            copied = dict(entry)
            for agg in ("min", "max", "avg", "sum"):
                vals = entry.get(agg)
                if isinstance(vals, list):
                    copied[agg] = [
                        vals[i] if i < len(vals) and mask[i] else None
                        for i in range(len(timestamps))
                    ]
            new_series[key] = copied

        if not changed:
            return result
        if not timestamps:
            out = dict(result)
            out["series"] = new_series
            return out

        keep_indices: List[int] = []
        for idx in range(len(timestamps)):
            has_value = False
            for entry in new_series.values():
                if not isinstance(entry, dict):
                    continue
                for agg in ("min", "max", "avg", "sum"):
                    vals = entry.get(agg)
                    if isinstance(vals, list) and idx < len(vals) and vals[idx] is not None:
                        has_value = True
                        break
                if has_value:
                    break
            if has_value:
                keep_indices.append(idx)

        if len(keep_indices) == len(timestamps):
            out = dict(result)
            out["series"] = new_series
            return out

        final_series: Dict[str, Any] = {}
        for key, entry in new_series.items():
            if not isinstance(entry, dict):
                final_series[key] = entry
                continue
            copied = dict(entry)
            for agg in ("min", "max", "avg", "sum"):
                vals = entry.get(agg)
                if isinstance(vals, list):
                    copied[agg] = [vals[i] if i < len(vals) else None for i in keep_indices]
            final_series[key] = copied
        out = dict(result)
        out["timestamps"] = [timestamps[i] for i in keep_indices]
        out["series"] = final_series
        return out

    def filter_raw_matched(
        self,
        matched: Dict[str, List[Tuple[int, float]]],
    ) -> Dict[str, List[Tuple[int, float]]]:
        out: Dict[str, List[Tuple[int, float]]] = {}
        for key, points in matched.items():
            metric, labels = parse_series_key(key)
            if metric != DISK_TEMP_METRIC:
                out[key] = points
                continue
            if self.series_is_virtual(metric, labels):
                continue
            kept = [
                (ts, value)
                for ts, value in points
                if not self.point_is_virtual(metric, labels, int(ts))
            ]
            if kept:
                out[key] = kept
        return out


def build_disk_temp_filter(runtime: Any) -> DiskTempHistoryFilter:
    current: Dict[str, Any] = {}
    try:
        current = runtime.ctx.snapshot_current()
    except Exception:
        current = {}
    snapshots: List[Dict[str, Any]] = []
    try:
        snapshots = runtime.store.list_inventory_snapshots()
    except Exception:
        snapshots = []
    return DiskTempHistoryFilter(current, snapshots)
