"""Decoupled SMART/NVMe collector with vendor-aware SATA mapping and standby-safe reads."""

import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd
from .disk_identity import disk_identity

HDD_ATTR_IDS = ("01", "05", "22", "187", "188", "193", "196", "197", "198", "199")

SATA_VENDOR_RULES: Dict[str, Dict[str, Any]] = {
    "samsung": {
        "life": (177, "value"),
        "host_writes": (241, 512),
        "pe_cycles": (177, "raw"),
        "spare": (180, "raw"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
    "intel": {
        "life": (233, "value"),
        "host_writes": (241, 32 * 1024 * 1024),
        "spare": (232, "value"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
    "micron": {
        "life": (202, "value"),
        "host_writes": (241, 512),
        "pe_cycles": (173, "raw"),
        "spare": (180, "raw"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
    "kingston": {
        "life": (231, "value"),
        "host_writes": (241, 512),
        "spare": (180, "raw"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
    "sandisk": {
        "life": (230, "value"),
        "host_writes": (241, 512),
        "spare": (232, "value"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
    "toshiba": {
        "life": (169, "value"),
        "host_writes": (241, 512),
        "spare": (180, "raw"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
    "hynix": {
        "life": (231, "value"),
        "host_writes": (241, 512),
        "spare": (180, "raw"),
        "uncorrectable": (187, "raw"),
        "crc": (199, "raw"),
        "unsafe_shutdown": (174, "raw"),
    },
}


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        m = re.match(r"^(\d+)", text)
        return int(m.group(1)) if m else None


def _attr_raw(attr: Dict[str, Any]) -> Optional[int]:
    raw = attr.get("raw")
    if isinstance(raw, dict):
        val = raw.get("value")
        if isinstance(val, int):
            return val
        sval = raw.get("string")
        if isinstance(sval, str):
            m = re.match(r"^(\d+)", sval.strip())
            if m:
                return int(m.group(1))
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        m = re.match(r"^(\d+)", raw.strip())
        if m:
            return int(m.group(1))
    return None


def _attr_raw_string(attr: Dict[str, Any]) -> str:
    if attr.get("raw_string"):
        return str(attr.get("raw_string"))
    raw = attr.get("raw")
    if isinstance(raw, dict):
        return str(raw.get("string") or "")
    if isinstance(raw, str):
        return raw
    return ""


def parse_ata_attributes(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    table = (data.get("ata_smart_attributes") or {}).get("table") or []
    out: Dict[str, Dict[str, Any]] = {}
    for item in table:
        if not isinstance(item, dict):
            continue
        aid = item.get("id")
        if aid is None:
            continue
        key = f"{int(aid):02d}" if isinstance(aid, int) else str(aid)
        out[key] = {
            "id": aid,
            "name": item.get("name") or "",
            "value": item.get("value"),
            "worst": item.get("worst"),
            "thresh": item.get("thresh"),
            "raw": _attr_raw(item),
            "raw_string": _attr_raw_string(item),
        }
    return out


def _find_attr_by_name(attrs: Dict[str, Dict[str, Any]], needles: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
    for attr in attrs.values():
        name = str(attr.get("name") or "").lower()
        if any(n in name for n in needles):
            return attr
    return None


def _attr_source(attrs: Dict[str, Dict[str, Any]], aid: int, source: str) -> Optional[float]:
    attr = attrs.get(f"{aid:02d}")
    if not attr:
        return None
    if source == "value":
        return _num(attr.get("value"))
    return _num(attr.get("raw"))


def _vendor_profile(model: str) -> Optional[str]:
    m = (model or "").lower()
    if "samsung" in m:
        return "samsung"
    if "intel" in m:
        return "intel"
    if "crucial" in m or "micron" in m:
        return "micron"
    if "kingston" in m:
        return "kingston"
    if "sandisk" in m or "western digital" in m or m.startswith("wds") or re.search(r"\bwd\b", m):
        return "sandisk"
    if "toshiba" in m or "kioxia" in m:
        return "toshiba"
    if "hynix" in m:
        return "hynix"
    return None


def _bytes_from_named_attr(attrs: Dict[str, Dict[str, Any]], needles: Tuple[str, ...]) -> Optional[float]:
    attr = _find_attr_by_name(attrs, needles)
    if not attr:
        return None
    raw = _num(attr.get("raw"))
    if raw is None:
        return None
    name = str(attr.get("name") or "").lower()
    raw_str = str(attr.get("raw_string") or "").lower()
    text = name + " " + raw_str
    if "gib" in text:
        return raw * (1024 ** 3)
    if "32mib" in text or "32 mib" in text:
        return raw * (32 * 1024 * 1024)
    if "mib" in text:
        return raw * (1024 ** 2)
    if "lba" in text or "sector" in text:
        return raw * 512.0
    return None


def _parse_minmax_temp(raw_string: str) -> Tuple[Optional[float], Optional[float]]:
    m = re.search(r"Min/Max\s+(-?\d+)\s*/\s*(-?\d+)", raw_string or "")
    if not m:
        return None, None
    return float(m.group(1)), float(m.group(2))


def _parse_error_log(data: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"supported": False, "count": 0, "entries": []}
    ata = data.get("ata_smart_error_log")
    if isinstance(ata, dict):
        summary = ata.get("summary") or {}
        count = _int(summary.get("count"))
        table = ((ata.get("extended") or {}).get("table")) or ata.get("table") or []
        entries = []
        if isinstance(table, list):
            for row in table[:20]:
                if isinstance(row, dict):
                    entries.append({
                        "error_number": row.get("error_number"),
                        "lifetime_hours": row.get("lifetime_hours"),
                        "status": row.get("status"),
                        "message": row.get("message") or row.get("string"),
                        "type": row.get("type"),
                    })
        if count is None:
            count = len(entries) if entries else (_int(summary.get("revision")) or 0)
        out = {"supported": True, "count": int(count), "entries": entries}
        return out
    nvme = data.get("nvme_error_information_log")
    if isinstance(nvme, dict):
        entries = nvme.get("entries") if isinstance(nvme.get("entries"), list) else []
        out = {"supported": True, "count": len(entries), "entries": entries[:20]}
        return out
    scsi = data.get("scsi_error_counter_log")
    if isinstance(scsi, dict):
        out = {"supported": True, "count": 1 if scsi else 0, "entries": [scsi] if scsi else []}
        return out
    return out


def _empty_parsed(state: str, error: Optional[str] = None) -> Dict[str, Any]:
    return {
        "state": state,
        "woken": False,
        "error": error,
        "passed": None,
        "temp_c": None,
        "max_temp_c": None,
        "power_on_hours": None,
        "power_cycle_count": None,
        "ssd_life_remaining_pct": None,
        "total_written_bytes": None,
        "smart_errors_raw": None,
        "type": "unknown",
        "model": None,
        "serial": None,
        "firmware": None,
        "protocol": None,
        "rotation_rate": None,
        "collected_at": None,
        "ata_attributes": {},
        "hdd": None,
        "sata": None,
        "nvme": None,
        "error_log": {"supported": False, "count": 0, "entries": []},
    }


def _parse_sata_vendor(attrs: Dict[str, Dict[str, Any]], model: str) -> Dict[str, Any]:
    profile = _vendor_profile(model)
    rule = SATA_VENDOR_RULES.get(profile or "", {})
    life = host_writes = pe_cycles = spare = uncorrectable = crc = unsafe = None
    if rule:
        if "life" in rule:
            aid, src = rule["life"]
            life = _attr_source(attrs, aid, src)
        if "host_writes" in rule:
            aid, unit = rule["host_writes"]
            raw = _attr_source(attrs, aid, "raw")
            if raw is not None:
                host_writes = raw * unit
        if "pe_cycles" in rule:
            aid, src = rule["pe_cycles"]
            pe_cycles = _attr_source(attrs, aid, src)
        if "spare" in rule:
            aid, src = rule["spare"]
            spare = _attr_source(attrs, aid, src)
        if "uncorrectable" in rule:
            aid, src = rule["uncorrectable"]
            uncorrectable = _attr_source(attrs, aid, src)
        if "crc" in rule:
            aid, src = rule["crc"]
            crc = _attr_source(attrs, aid, src)
        if "unsafe_shutdown" in rule:
            aid, src = rule["unsafe_shutdown"]
            unsafe = _attr_source(attrs, aid, src)
    nand = _bytes_from_named_attr(attrs, ("nand_writes", "total_nand_writes", "nand writes"))
    # Fall back to explicit named attributes for the generic error counters only.
    if crc is None:
        a = _find_attr_by_name(attrs, ("crc_error", "udma_crc"))
        crc = _num(a.get("raw")) if a else None
    if uncorrectable is None:
        a = _find_attr_by_name(attrs, ("reported_uncorrect", "uncorrectable_error"))
        uncorrectable = _num(a.get("raw")) if a else None
    if unsafe is None:
        a = _find_attr_by_name(attrs, ("unexpected_power_loss", "power_loss", "unsafe_shutdown"))
        unsafe = _num(a.get("raw")) if a else None
    return {
        "vendor_profile": profile,
        "vendor_supported": profile is not None,
        "life_remaining_pct": life,
        "host_writes_bytes": host_writes,
        "nand_writes_bytes": nand,
        "available_spare": spare,
        "pe_cycles": pe_cycles,
        "uncorrectable_errors": uncorrectable,
        "crc_errors": crc,
        "unsafe_shutdowns": unsafe,
    }


def parse_smartctl_json(
    raw_json: str,
    rc: int,
    *,
    model: Optional[str] = None,
    vendor: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse `smartctl -n standby -j -a` output while preserving device state."""
    if rc != -1 and (rc & 2) != 0:
        out = _empty_parsed("sleeping")
        out["woken"] = False
        out["model"] = model
        return out
    try:
        data = json.loads(raw_json) if raw_json and raw_json.strip() else {}
    except ValueError:
        return _empty_parsed("unavailable", "invalid smartctl JSON")
    if not isinstance(data, dict):
        return _empty_parsed("unavailable", "invalid smartctl payload")

    messages = " ".join(
        str(m.get("string", "")) for m in (data.get("smartctl", {}).get("messages") or []) if isinstance(m, dict)
    ).lower()
    if "unsupported" in messages or "unknown usb bridge" in messages or "device type: scsi" in messages and not data:
        out = _empty_parsed("unsupported", messages or "unsupported device")
        out["model"] = model or data.get("model_name")
        return out
    if rc == -1:
        return _empty_parsed("unavailable", "smartctl invocation failed")
    if not data:
        return _empty_parsed("unavailable", "empty smartctl output")

    model_name = data.get("model_name") or model
    serial = data.get("serial_number")
    firmware = data.get("firmware_version")
    device_info = data.get("device") or {}
    protocol = device_info.get("protocol") or device_info.get("type")
    attrs = parse_ata_attributes(data)
    nvme_log = data.get("nvme_smart_health_information_log")
    if not isinstance(nvme_log, dict):
        nvme_log = None
    rotation_rate = _int(data.get("rotation_rate"))
    if rotation_rate is None and attrs.get("09"):
        rotation_rate = None

    if nvme_log is not None or (protocol and "nvme" in str(protocol).lower()) or (device_info.get("type") and "nvme" in str(device_info.get("type")).lower()):
        disk_type = "nvme"
    elif rotation_rate is not None and rotation_rate > 0:
        disk_type = "hdd"
    elif attrs:
        model_l = str(model_name or "").lower()
        if "ssd" in model_l or any(k in model_l for k in ("samsung", "intel", "crucial", "kingston", "sandisk", "toshiba", "kioxia", "hynix")):
            disk_type = "sata_ssd"
        elif rotation_rate == 0:
            disk_type = "sata_ssd"
        else:
            disk_type = "hdd" if rotation_rate else "unknown"
    else:
        disk_type = "unknown"

    smart_status = data.get("smart_status") or {}
    passed = smart_status.get("passed")
    if not isinstance(passed, bool):
        passed = None

    temp_obj = data.get("temperature") or {}
    temp_c = _num(temp_obj.get("current"))
    max_temp_c = None
    for key in ("maximum", "max"):
        if key in temp_obj:
            max_temp_c = _num(temp_obj.get(key))
            if max_temp_c is not None:
                break
    if attrs.get("194"):
        _, mmax = _parse_minmax_temp(_attr_raw_string(attrs["194"]))
        if mmax is not None:
            max_temp_c = mmax

    power_on_hours = _num((data.get("power_on_time") or {}).get("hours"))
    power_cycle_count = _int(data.get("power_cycle_count"))
    if attrs.get("09") and power_on_hours is None:
        power_on_hours = _num(attrs["09"].get("raw"))
    if attrs.get("12") and power_cycle_count is None:
        power_cycle_count = _int(attrs["12"].get("raw"))

    hdd = None
    if disk_type == "hdd" or attrs:
        hdd_attrs = {aid: _num(attrs[aid].get("raw")) if aid in attrs else None for aid in HDD_ATTR_IDS}
        hdd = {
            **hdd_attrs,
            "rpm": rotation_rate,
        }

    sata = None
    ssd_life = None
    total_written = None
    if disk_type == "sata_ssd" or (attrs and disk_type != "hdd"):
        sata = _parse_sata_vendor(attrs, str(model_name or ""))
        ssd_life = sata.get("life_remaining_pct")
        total_written = sata.get("host_writes_bytes")

    nvme = None
    if nvme_log is not None:
        percentage_used = _int(nvme_log.get("percentage_used"))
        data_units_written = _num(nvme_log.get("data_units_written"))
        if ssd_life is None and percentage_used is not None:
            ssd_life = max(0.0, min(100.0, 100.0 - float(percentage_used)))
        if total_written is None and data_units_written is not None:
            total_written = data_units_written * 512000.0
        if temp_c is None:
            temp_c = _num(nvme_log.get("temperature"))
        if power_on_hours is None:
            power_on_hours = _num(nvme_log.get("power_on_hours"))
        if power_cycle_count is None:
            power_cycle_count = _int(nvme_log.get("power_cycles"))
        sensors = nvme_log.get("temperature_sensors")
        nvme = {
            "percentage_used": percentage_used,
            "critical_warning": _int(nvme_log.get("critical_warning")),
            "available_spare": _int(nvme_log.get("available_spare")),
            "available_spare_threshold": _int(nvme_log.get("available_spare_threshold")),
            "media_errors": _int(nvme_log.get("media_errors")),
            "num_err_log_entries": _int(nvme_log.get("num_err_log_entries")),
            "temperature_sensors": sensors if isinstance(sensors, list) else [],
            "warning_temp_time": _int(nvme_log.get("warning_temp_time")),
            "critical_comp_time": _int(nvme_log.get("critical_comp_time")),
            "thm_temp1_trans_count": _int(nvme_log.get("thm_temp1_trans_count")),
            "thm_temp2_trans_count": _int(nvme_log.get("thm_temp2_trans_count")),
            "thm_temp1_total_time": _int(nvme_log.get("thm_temp1_total_time")),
            "thm_temp2_total_time": _int(nvme_log.get("thm_temp2_total_time")),
            "data_units_written": data_units_written,
        }

    error_log = _parse_error_log(data)
    smart_errors = 0
    any_err = False
    for aid in ("05", "187", "197", "198"):
        if aid in attrs:
            val = _attr_raw(attrs[aid])
            if val is not None:
                smart_errors += val
                any_err = True
    if nvme_log is not None:
        me = _int(nvme_log.get("media_errors"))
        le = _int(nvme_log.get("num_err_log_entries"))
        if me is not None:
            smart_errors += me
            any_err = True
        if le is not None:
            smart_errors += le
            any_err = True
    if error_log["count"]:
        smart_errors += int(error_log["count"])
        any_err = True

    return {
        "state": "active",
        "woken": False,
        "error": None,
        "passed": passed,
        "temp_c": temp_c,
        "max_temp_c": max_temp_c,
        "power_on_hours": power_on_hours,
        "power_cycle_count": power_cycle_count,
        "ssd_life_remaining_pct": ssd_life,
        "total_written_bytes": total_written,
        "smart_errors_raw": smart_errors if any_err else None,
        "type": disk_type,
        "model": model_name,
        "serial": serial,
        "firmware": firmware,
        "protocol": protocol,
        "rotation_rate": rotation_rate,
        "collected_at": None,
        "ata_attributes": attrs,
        "hdd": hdd,
        "sata": sata,
        "nvme": nvme,
        "error_log": error_log,
    }


class SmartCollector:
    """Collect SMART for every physical disk, independent of the Storage role."""

    def __init__(self):
        self._last_valid: Dict[str, Dict[str, Any]] = {}
        self._last_state: Dict[str, str] = {}
        self._last_error_count: Dict[str, int] = {}

    def collect(self, ctx: CollectorContext) -> None:
        smartctl = ctx.tool("smartctl")
        if not smartctl:
            return
        now = time.time()
        mono = time.monotonic()
        snap = TickSnapshot(now, mono)
        devs = [d for d in snap.physical_block_devices() if not d.startswith("vd")]
        smart_map: Dict[str, Any] = {}
        max_disk_temp: Optional[float] = None
        min_ssd_life: Optional[float] = None
        for dev in devs:
            ident = disk_identity(dev, snap.sys_root)
            stable_id = ident["id"]
            rc, out, _ = run_readonly_cmd(
                [smartctl, "-n", "standby", "-j", "-a", f"/dev/{dev}"],
                timeout=10.0,
            )
            parsed = parse_smartctl_json(out, rc, model=ident.get("model"), vendor=ident.get("vendor"))
            parsed["stable_id"] = stable_id
            parsed["device"] = dev
            parsed["last_attempt_at"] = int(now)
            prev = self._last_valid.get(dev)
            prev_state = self._last_state.get(dev)

            if parsed.get("state") == "active":
                if prev:
                    for key in (
                        "passed", "temp_c", "max_temp_c", "power_on_hours", "power_cycle_count",
                        "ssd_life_remaining_pct", "total_written_bytes", "smart_errors_raw",
                        "model", "serial", "firmware", "protocol", "rotation_rate",
                        "ata_attributes", "hdd", "sata", "nvme",
                    ):
                        if parsed.get(key) in (None, {}, []):
                            parsed[key] = prev.get(key)
                    if not parsed.get("error_log", {}).get("supported") and prev.get("error_log"):
                        parsed["error_log"] = prev["error_log"]
                parsed["collected_at"] = int(now)
                self._last_valid[dev] = dict(parsed)
                entry = parsed
            elif prev:
                entry = dict(prev)
                entry["state"] = parsed.get("state")
                entry["woken"] = bool(parsed.get("woken", False))
                entry["error"] = parsed.get("error")
                entry["last_attempt_at"] = int(now)
                entry["stable_id"] = stable_id
                entry["device"] = dev
            else:
                entry = parsed
                entry["collected_at"] = None

            smart_map[dev] = entry
            state = entry.get("state")
            if state == "active":
                if entry.get("temp_c") is not None:
                    max_disk_temp = entry["temp_c"] if max_disk_temp is None else max(max_disk_temp, entry["temp_c"])
                if entry.get("ssd_life_remaining_pct") is not None:
                    min_ssd_life = (
                        entry["ssd_life_remaining_pct"] if min_ssd_life is None
                        else min(min_ssd_life, entry["ssd_life_remaining_pct"])
                    )
                self._record_active_metrics(ctx, dev, stable_id, entry, now, snap, ident)
            self._record_transition_events(ctx, dev, stable_id, prev, prev_state, entry)
            self._last_state[dev] = state or "unavailable"

        ctx.patch_current("storage", {
            "smart": smart_map,
            "max_disk_temp_c": round(max_disk_temp, 2) if max_disk_temp is not None else None,
            "min_ssd_life_pct": round(min_ssd_life, 2) if min_ssd_life is not None else None,
            "ts": int(now),
        })

    def _record_active_metrics(
        self,
        ctx: CollectorContext,
        dev: str,
        stable_id: str,
        entry: Dict[str, Any],
        now: float,
        snap: TickSnapshot,
        ident: Dict[str, Any],
    ) -> None:
        labels = {"disk": stable_id}
        if entry.get("temp_c") is not None:
            ctx.record_metric("disk.temp_c", entry["temp_c"], now, labels=labels)
        if entry.get("ssd_life_remaining_pct") is not None:
            ctx.record_metric("disk.ssd_life_remaining_pct", entry["ssd_life_remaining_pct"], now, labels=labels)
        if entry.get("total_written_bytes") is not None:
            ctx.record_metric("disk.total_written_bytes", entry["total_written_bytes"], now, labels=labels)
        if entry.get("power_on_hours") is not None:
            ctx.record_metric("disk.power_on_hours", entry["power_on_hours"], now, labels=labels)
        if entry.get("power_cycle_count") is not None:
            ctx.record_metric("disk.power_cycle_count", entry["power_cycle_count"], now, labels=labels)
        hdd = entry.get("hdd") or {}
        for key, metric in (
            ("05", "disk.hdd_reallocated_sectors"),
            ("197", "disk.hdd_pending_sectors"),
            ("198", "disk.hdd_uncorrectable_sectors"),
        ):
            if hdd.get(key) is not None:
                ctx.record_metric(metric, hdd[key], now, labels=labels)
        nvme = entry.get("nvme") or {}
        if nvme.get("media_errors") is not None:
            ctx.record_metric("disk.nvme_media_errors", float(nvme["media_errors"]), now, labels=labels)
        raw_errors = entry.get("smart_errors_raw")
        if raw_errors is not None:
            d_err, _, _ = ctx.counters.update(
                f"smart:{stable_id}:errors",
                float(raw_errors),
                snap.mono,
                boot_id=snap.boot_id(),
            )
            if d_err is not None:
                ctx.record_metric("disk.smart_errors", d_err, now, labels=labels, sum_increment=d_err)

    def _record_transition_events(
        self,
        ctx: CollectorContext,
        dev: str,
        stable_id: str,
        prev: Optional[Dict[str, Any]],
        prev_state: Optional[str],
        entry: Dict[str, Any],
    ) -> None:
        state = entry.get("state")
        if prev is not None:
            prev_passed = prev.get("passed")
            cur_passed = entry.get("passed")
            if prev_passed is True and cur_passed is False:
                ctx.store.record_event(
                    category="storage",
                    severity="error",
                    source=f"smart:{stable_id}",
                    event_type="smart_health_failed",
                    message=f"SMART health failed on {dev} ({stable_id})",
                    details={"device": dev, "stable_id": stable_id, "model": entry.get("model")},
                )
            elif prev_passed is False and cur_passed is True:
                ctx.store.record_event(
                    category="storage",
                    severity="info",
                    source=f"smart:{stable_id}",
                    event_type="smart_health_recovered",
                    message=f"SMART health recovered on {dev} ({stable_id})",
                    details={"device": dev, "stable_id": stable_id, "model": entry.get("model")},
                )
            if prev_state == "active" and state != "active":
                ctx.store.record_event(
                    category="storage",
                    severity="warn",
                    source=f"smart:{stable_id}",
                    event_type="smart_state_change",
                    message=f"SMART state changed on {dev}: {prev_state} -> {state}",
                    details={"device": dev, "stable_id": stable_id, "state": state, "error": entry.get("error")},
                )
        if state == "active":
            err_count = int((entry.get("error_log") or {}).get("count") or 0)
            prev_count = self._last_error_count.get(stable_id)
            if prev_count is not None and err_count > prev_count:
                ctx.store.record_event(
                    category="storage",
                    severity="error",
                    source=f"smart:{stable_id}",
                    event_type="smart_error_log_increase",
                    message=f"SMART error log entries increased on {dev}: {prev_count} -> {err_count}",
                    details={"device": dev, "stable_id": stable_id, "previous": prev_count, "current": err_count},
                )
            self._last_error_count[stable_id] = err_count
