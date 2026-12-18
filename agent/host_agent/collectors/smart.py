"""Decoupled SMART/NVMe collector with vendor-aware SATA mapping and standby-safe reads."""

import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd
from .disk_identity import (
    disk_identity,
    is_virtual_disk,
    is_virtual_disk_identity,
    normalize_disk_model,
)

HDD_ATTR_IDS = ("01", "05", "22", "187", "188", "193", "196", "197", "198", "199")
ATA_TEMPERATURE_ATTR_IDS = frozenset({"190", "194"})

# Model-series specific SATA SSD attribute semantics. Each entry is matched by an explicit
# model/series regex (smartmontools drivedb + vendor SMART documentation) and each field
# additionally checks the attribute name, so an unknown firmware layout leaves the value null.
SATA_MODEL_RULES: List[Tuple[re.Pattern, str, Dict[str, Dict[str, Any]]]] = [
    (
        re.compile(r"samsung\s+ssd\s+(?:750|840|850|860|870)\b", re.I),
        "samsung_750_840_850_860_870",
        {
            "life": {"id": 177, "names": ("wear leveling",), "source": "value"},
            "pe_cycles": {"id": 177, "names": ("wear leveling",), "source": "raw"},
            "host_writes": {"id": 241, "names": ("total lbas written", "lbas written"), "source": "raw", "unit": 512},
            "spare": {"id": 180, "names": ("unused rsvd blk", "unused reserved"), "source": "raw"},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
            "unsafe_shutdown": {"id": 174, "names": ("unexpected power loss", "unsafe shutdown"), "source": "raw"},
        },
    ),
    (
        re.compile(r"intel\s+ssdsa2", re.I),
        "intel_320_710",
        {
            "life": {"id": 233, "names": ("media wearout",), "source": "value"},
            "host_writes": {"id": 225, "names": ("host writes 32mib", "host writes"), "source": "raw", "unit": 32 * 1024 * 1024},
            "spare": {"id": 232, "names": ("available reserved space", "reserved space"), "source": "value"},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
            "unsafe_shutdown": {"id": 174, "names": ("unexpected power loss", "unsafe shutdown"), "source": "raw"},
        },
    ),
    (
        re.compile(r"(?:intel\s+ssdsc|intel\s+ssd\s+(?:330|335|520|530|535|540s|545s|730|750))", re.I),
        "intel_sata_ssdsc",
        {
            "life": {"id": 233, "names": ("media wearout",), "source": "value"},
            "host_writes": {"id": 241, "names": ("host writes 32mib", "host writes"), "source": "raw", "unit": 32 * 1024 * 1024},
            "spare": {"id": 232, "names": ("available reserved space", "reserved space"), "source": "value"},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
            "unsafe_shutdown": {"id": 174, "names": ("unexpected power loss", "unsafe shutdown"), "source": "raw"},
        },
    ),
    (
        re.compile(r"(?:crucial|micron).*(?:mx|bx|m500|m510|m550|m600|m500dc|m600dc|1100|1300|5100|5200|5300|5400|mtfd)", re.I),
        "micron_crucial_sata",
        {
            "life": {"id": 202, "names": ("percent lifetime remain", "lifetime remain"), "source": "value"},
            "pe_cycles": {"id": 173, "names": ("average block erase", "block erase count"), "source": "raw"},
            "host_writes": {"id": 241, "names": ("total lbas written", "lbas written"), "source": "raw", "unit": 512},
            "spare": {"id": 180, "names": ("unused rsvd blk", "unused reserved"), "source": "raw"},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
            "unsafe_shutdown": {"id": 174, "names": ("unexpected power loss", "unsafe shutdown"), "source": "raw"},
        },
    ),
    (
        re.compile(r"kingston\s+(?:sa400|suv400|uv400|uv500|skc600|sedc|sedc500|sedc450|sa2000|sq500|sv300|a400)", re.I),
        "kingston_sata",
        {
            "life": {"id": 231, "names": ("ssd life left", "life left"), "source": "value"},
            "host_writes": {"id": 241, "names": ("total lbas written", "lbas written"), "source": "raw", "unit": 512},
            "spare": {"id": 180, "names": ("unused rsvd blk", "unused reserved"), "source": "raw"},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
            "unsafe_shutdown": {"id": 174, "names": ("unexpected power loss", "unsafe shutdown"), "source": "raw"},
        },
    ),
    (
        re.compile(r"(?:sandisk\s+(?:sdss|ultra|plus)|wdc\s+wds|wd\s+(?:blue|green|red)\s+sa)", re.I),
        "sandisk_wd_sata",
        {
            "life": {"id": 230, "names": ("life curve status", "life curve"), "source": "value"},
            "host_writes": {"id": 241, "names": ("total lbas written", "lbas written"), "source": "raw", "unit": 512},
            "spare": {"id": 232, "names": ("available reserved space", "reserved space"), "source": "value"},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
            "unsafe_shutdown": {"id": 174, "names": ("unexpected power loss", "unsafe shutdown"), "source": "raw"},
        },
    ),
    (
        re.compile(r"(?:toshiba|kioxia)\s+(?:thns|q300|tr200|tl100|hk4|kb?g|ssd|exceria)", re.I),
        "toshiba_kioxia_sata",
        {
            "life": {"id": 169, "names": ("remaining lifetime perc", "remaining lifetime"), "source": "value"},
            "host_writes": {"id": 241, "names": ("total lbas written", "lbas written"), "source": "raw", "unit": 512},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
        },
    ),
    (
        re.compile(r"(?:sk\s*hynix|hynix)\s+.*(?:s31|sl308|sc308|sc401|sc311|se401|gold|silver|p31|p41)", re.I),
        "sk_hynix_sata",
        {
            "life": {"id": 231, "names": ("ssd life left", "life left"), "source": "value"},
            "host_writes": {"id": 241, "names": ("total lbas written", "lbas written"), "source": "raw", "unit": 512},
            "uncorrectable": {"id": 187, "names": ("reported uncorrect",), "source": "raw"},
            "crc": {"id": 199, "names": ("udma crc", "crc error"), "source": "raw"},
        },
    ),
]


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


def _norm_attr_name(attr: Dict[str, Any]) -> str:
    return str(attr.get("name") or "").lower().replace("_", " ")


def _rule_attr_value(attrs: Dict[str, Dict[str, Any]], spec: Dict[str, Any]) -> Optional[float]:
    aid = spec.get("id")
    attr = attrs.get(f"{int(aid):02d}") if aid is not None else None
    if not attr:
        return None
    names = spec.get("names") or ()
    if names and not any(name in _norm_attr_name(attr) for name in names):
        return None
    source = spec.get("source", "raw")
    if source == "value":
        value = _num(attr.get("value"))
    elif source == "raw_string":
        value = _num(_attr_raw_string(attr))
    else:
        value = _num(attr.get("raw"))
    if value is None:
        return None
    unit = spec.get("unit")
    if unit is not None:
        value *= float(unit)
    return value


def _match_sata_model_rule(model: str) -> Optional[Tuple[str, Dict[str, Dict[str, Any]]]]:
    text = (model or "").strip()
    for pattern, profile, rule in SATA_MODEL_RULES:
        if pattern.search(text):
            return profile, rule
    return None


def _bytes_from_named_attr(attrs: Dict[str, Dict[str, Any]], needles: Tuple[str, ...]) -> Optional[float]:
    for attr in attrs.values():
        name = _norm_attr_name(attr)
        if not any(n in name for n in needles):
            continue
        raw = _num(attr.get("raw"))
        if raw is None:
            continue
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
    return None


def _parse_minmax_temp(raw_string: str) -> Tuple[Optional[float], Optional[float]]:
    m = re.search(r"Min/Max\s+(-?\d+)\s*/\s*(-?\d+)", raw_string or "")
    if not m:
        return None, None
    return float(m.group(1)), float(m.group(2))


def _normalize_error_entry(row: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(row, dict):
        return None
    status = row.get("status")
    if isinstance(status, dict):
        status_val = status.get("string") or status.get("value")
    else:
        status_val = status
    return {
        "error_number": row.get("error_number"),
        "lifetime_hours": row.get("lifetime_hours"),
        "status": status_val,
        "message": row.get("message") or row.get("string") or row.get("type"),
        "type": row.get("type"),
        "completed": row.get("completed"),
    }


def _parse_error_log(data: Dict[str, Any]) -> Dict[str, Any]:
    """Parse ATA/NVMe error logs; never use the log revision as an error count."""
    ata = data.get("ata_smart_error_log")
    ata_ext = data.get("ata_smart_error_log_extended")
    if not isinstance(ata_ext, dict) and isinstance(ata, dict):
        ata_ext = ata.get("extended") if isinstance(ata.get("extended"), dict) else None
    if isinstance(ata, dict) or isinstance(ata_ext, dict):
        summary = ata.get("summary") if isinstance(ata, dict) and isinstance(ata.get("summary"), dict) else {}
        count = _int(summary.get("count"))
        if count is None and isinstance(ata_ext, dict):
            count = _int(ata_ext.get("count"))
        table = None
        for candidate in (
            ata_ext.get("table") if isinstance(ata_ext, dict) else None,
            ata.get("table") if isinstance(ata, dict) else None,
            (ata.get("extended") or {}).get("table") if isinstance(ata, dict) and isinstance(ata.get("extended"), dict) else None,
        ):
            if isinstance(candidate, list) and candidate:
                table = candidate
                break
        entries = []
        if isinstance(table, list):
            for row in table[:20]:
                norm = _normalize_error_entry(row)
                if norm is not None:
                    entries.append(norm)
        if count is None:
            count = len(entries)
        return {"supported": True, "count": int(count), "entries": entries}

    nvme_log = data.get("nvme_smart_health_information_log")
    nvme_err = data.get("nvme_error_information_log")
    if nvme_err is None:
        nvme_err = data.get("nvme_error_log")
    if nvme_err is not None or (isinstance(nvme_log, dict) and "num_err_log_entries" in nvme_log):
        raw_entries = []
        if isinstance(nvme_err, dict):
            raw_entries = nvme_err.get("entries") or nvme_err.get("table") or []
        elif isinstance(nvme_err, list):
            raw_entries = nvme_err
        entries = []
        if isinstance(raw_entries, list):
            for row in raw_entries[:20]:
                if isinstance(row, dict):
                    entries.append({
                        "error_number": row.get("error_number"),
                        "lifetime_hours": row.get("lifetime_hours"),
                        "status": row.get("status"),
                        "message": row.get("message") or row.get("string"),
                        "type": row.get("type"),
                    })
        count = _int(nvme_log.get("num_err_log_entries")) if isinstance(nvme_log, dict) else None
        if count is None and isinstance(nvme_err, dict):
            count = _int(nvme_err.get("count"))
        if count is None:
            count = len(entries)
        return {"supported": True, "count": int(count), "entries": entries}

    scsi = data.get("scsi_error_counter_log")
    if isinstance(scsi, dict):
        return {"supported": True, "count": 1 if scsi else 0, "entries": [scsi] if scsi else []}
    return {"supported": False, "count": 0, "entries": []}


def _is_ata_temperature_attribute(key: str, attr: Dict[str, Any]) -> bool:
    if str(key) in ATA_TEMPERATURE_ATTR_IDS:
        return True
    aid = attr.get("id")
    if aid is not None:
        try:
            if f"{int(aid):02d}" in ATA_TEMPERATURE_ATTR_IDS:
                return True
        except (TypeError, ValueError):
            pass
    name = str(attr.get("name") or "").lower()
    return "temperature" in name or "airflow" in name


def _mask_ata_temperature_attributes(attrs: Dict[str, Dict[str, Any]]) -> None:
    for key, attr in attrs.items():
        if not isinstance(attr, dict):
            continue
        if _is_ata_temperature_attribute(key, attr):
            # Keep the attribute identity but remove every temperature reading.
            attr["value"] = None
            attr["worst"] = None
            attr["raw"] = None
            attr["raw_string"] = None


def _apply_virtual_temperature_filter(parsed: Dict[str, Any]) -> Dict[str, Any]:
    parsed["virtual"] = True
    parsed["temp_c"] = None
    parsed["max_temp_c"] = None
    nvme = parsed.get("nvme")
    if isinstance(nvme, dict):
        nvme["temperature_sensors"] = []
    attrs = parsed.get("ata_attributes")
    if isinstance(attrs, dict):
        _mask_ata_temperature_attributes(attrs)
    return parsed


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
        "vendor": None,
        "virtual": False,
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
    matched = _match_sata_model_rule(model)
    profile = matched[0] if matched else None
    rule = matched[1] if matched else {}
    def value(field: str) -> Optional[float]:
        spec = rule.get(field)
        return _rule_attr_value(attrs, spec) if spec else None

    nand = None
    if matched:
        nand = _bytes_from_named_attr(attrs, ("nand writes", "nand_writes", "total nand"))
    return {
        "vendor_profile": profile,
        "vendor_supported": matched is not None,
        "life_remaining_pct": value("life"),
        "host_writes_bytes": value("host_writes"),
        "nand_writes_bytes": nand,
        "available_spare": value("spare"),
        "pe_cycles": value("pe_cycles"),
        "uncorrectable_errors": value("uncorrectable"),
        "crc_errors": value("crc"),
        "unsafe_shutdowns": value("unsafe_shutdown"),
    }


def _smart_messages(data: Dict[str, Any]) -> Tuple[str, str]:
    msgs = (data.get("smartctl") or {}).get("messages") or []
    parts: List[str] = []
    if isinstance(msgs, list):
        for item in msgs:
            if isinstance(item, dict):
                text = item.get("string")
            else:
                text = item
            if text:
                parts.append(str(text))
    joined = " | ".join(parts)
    return joined, joined.lower()


def _classify_smart_state(data: Dict[str, Any], rc: int, msg_text: str, msg_lower: str) -> Tuple[str, Optional[str]]:
    if rc == -1:
        return "error", "smartctl invocation failed or timed out"
    power_mode = str(data.get("power_mode") or "").lower()
    if (
        any(k in msg_lower for k in ("standby", "sleep mode", "sleeping", "device is in sleep"))
        or power_mode in ("standby", "sleeping", "sleep")
    ):
        return "sleeping", None
    open_failed = (
        ("open device" in msg_lower and ("failed" in msg_lower or "error" in msg_lower))
        or any(k in msg_lower for k in (
            "no such device", "permission denied", "operation not permitted",
            "input/output error", "cannot open", "failed to open", "device open failed",
            "open failed",
        ))
    )
    if open_failed:
        return "open_failed", msg_text or "device open failed"
    if any(k in msg_lower for k in (
        "unknown usb bridge", "unsupported device", "device is not supported",
        "not supported", "unsupported", "no support",
    )):
        return "unsupported", msg_text or "unsupported device"
    if any(k in msg_lower for k in (
        "smart command failed", "some smart or other ata command to the disk failed",
        "checksum error", "smart data could not be read", "read smart data failed",
        "command line did not parse",
    )):
        return "error", msg_text or f"smartctl error (exit status {rc})"
    if rc & 1:
        return "error", msg_text or f"smartctl command line error (exit status {rc})"
    meaningful = bool(
        data.get("smart_status")
        or (data.get("ata_smart_attributes") or {}).get("table")
        or isinstance(data.get("nvme_smart_health_information_log"), dict)
        or data.get("model_name")
    )
    if meaningful:
        return "active", None
    if rc != 0:
        return "error", msg_text or f"smartctl failed (exit status {rc})"
    return "error", msg_text or "empty smartctl output"


def parse_smartctl_json(
    raw_json: str,
    rc: int,
    *,
    model: Optional[str] = None,
    vendor: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse `smartctl -n standby -j -a` output using JSON messages, not rc bits alone."""
    try:
        data = json.loads(raw_json) if raw_json and raw_json.strip() else {}
    except ValueError:
        return _empty_parsed("error", "invalid smartctl JSON")
    if not isinstance(data, dict):
        return _empty_parsed("error", "invalid smartctl payload")

    msg_text, msg_lower = _smart_messages(data)
    state, error = _classify_smart_state(data, rc, msg_text, msg_lower)
    if state != "active":
        out = _empty_parsed(state, error)
        model_name = model or data.get("model_name")
        virtual = is_virtual_disk_identity([data.get("model_name"), model], vendor)
        out["model"] = model_name
        out["vendor"] = vendor
        out["virtual"] = virtual
        out["serial"] = data.get("serial_number")
        out["firmware"] = data.get("firmware_version")
        if virtual:
            _apply_virtual_temperature_filter(out)
        return out

    model_name = data.get("model_name") or model
    virtual = is_virtual_disk_identity([data.get("model_name"), model], vendor)
    serial = data.get("serial_number")
    firmware = data.get("firmware_version")
    device_info = data.get("device") or {}
    protocol = device_info.get("protocol") or device_info.get("type")
    attrs = parse_ata_attributes(data)
    nvme_log = data.get("nvme_smart_health_information_log")
    if not isinstance(nvme_log, dict):
        nvme_log = None
    rotation_rate = _int(data.get("rotation_rate"))

    if nvme_log is not None or (protocol and "nvme" in str(protocol).lower()) or (device_info.get("type") and "nvme" in str(device_info.get("type")).lower()):
        disk_type = "nvme"
    elif rotation_rate is not None and rotation_rate > 0:
        disk_type = "hdd"
    elif attrs:
        model_l = str(model_name or "").lower()
        if "ssd" in model_l or any(k in model_l for k in ("samsung", "intel", "crucial", "micron", "kingston", "sandisk", "toshiba", "kioxia", "hynix", "wdc")):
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
    temp_c = None if virtual else _num(temp_obj.get("current"))
    max_temp_c = None
    if not virtual:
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
        hdd = {**hdd_attrs, "rpm": rotation_rate}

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
        if not virtual and temp_c is None:
            temp_c = _num(nvme_log.get("temperature"))
        if power_on_hours is None:
            power_on_hours = _num(nvme_log.get("power_on_hours"))
        if power_cycle_count is None:
            power_cycle_count = _int(nvme_log.get("power_cycles"))
        sensors = nvme_log.get("temperature_sensors")
        if virtual:
            sensors = []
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

    result = {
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
        "vendor": vendor,
        "virtual": virtual,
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
    if virtual:
        _apply_virtual_temperature_filter(result)
    return result


class SmartCollector:
    """Collect SMART for every physical disk, independent of the Storage role."""

    def __init__(self):
        self._last_valid: Dict[str, Dict[str, Any]] = {}
        self._last_state: Dict[str, str] = {}
        self._last_error_count: Dict[str, int] = {}

    @staticmethod
    def _same_device(prev: Dict[str, Any], ident: Dict[str, Any], parsed: Dict[str, Any]) -> bool:
        """Detect device replacement at a reused kernel block-device name."""
        prev_sid = prev.get("stable_id")
        cur_sid = ident.get("id")
        if prev_sid and cur_sid and prev_sid != cur_sid:
            return False
        prev_serial = prev.get("serial")
        cur_serial = parsed.get("serial") or ident.get("serial")
        if prev_serial and cur_serial and prev_serial != cur_serial:
            return False
        prev_wwn = prev.get("wwn") or (prev_sid[4:] if isinstance(prev_sid, str) and prev_sid.startswith("wwn:") else None)
        cur_wwn = ident.get("wwn")
        if prev_wwn and cur_wwn and prev_wwn != cur_wwn:
            return False
        prev_model = normalize_disk_model(prev.get("model"))
        cur_model = normalize_disk_model(parsed.get("model") or ident.get("model"))
        # If the device has no stable serial/WWN, a model change is the only
        # reliable replacement signal and must not reuse the old cache.
        if isinstance(cur_sid, str) and cur_sid.startswith("dev:") and prev_model and cur_model and prev_model != cur_model:
            return False
        return True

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
            parsed["vendor"] = parsed.get("vendor") or ident.get("vendor")
            virtual = bool(parsed.get("virtual")) or is_virtual_disk_identity(
                [parsed.get("model"), ident.get("model")],
                ident.get("vendor") or parsed.get("vendor"),
            )
            parsed["virtual"] = virtual
            prev = self._last_valid.get(dev)
            prev_state = self._last_state.get(dev)
            if prev is not None and not self._same_device(prev, ident, parsed):
                prev_sid = prev.get("stable_id")
                if prev_sid:
                    self._last_error_count.pop(prev_sid, None)
                self._last_error_count.pop(stable_id, None)
                self._last_valid.pop(dev, None)
                self._last_state.pop(dev, None)
                prev = None
                prev_state = None

            if parsed.get("state") == "active":
                if prev:
                    for key in (
                        "temp_c", "max_temp_c", "power_on_hours", "power_cycle_count",
                        "ssd_life_remaining_pct", "total_written_bytes", "smart_errors_raw",
                        "model", "serial", "firmware", "protocol", "rotation_rate",
                        "ata_attributes", "hdd", "sata", "nvme",
                    ):
                        if virtual and key in ("temp_c", "max_temp_c"):
                            continue
                        if parsed.get(key) in (None, {}, []):
                            parsed[key] = prev.get(key)
                    if not parsed.get("error_log", {}).get("supported") and prev.get("error_log"):
                        parsed["error_log"] = prev["error_log"]
                if virtual:
                    _apply_virtual_temperature_filter(parsed)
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
                entry["vendor"] = entry.get("vendor") or ident.get("vendor")
                if virtual or entry.get("virtual"):
                    _apply_virtual_temperature_filter(entry)
            else:
                entry = parsed
                entry["collected_at"] = None
                if virtual:
                    _apply_virtual_temperature_filter(entry)

            smart_map[dev] = entry
            state = entry.get("state")
            if state == "active":
                if not entry.get("virtual") and entry.get("temp_c") is not None:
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
        virtual = bool(entry.get("virtual")) or is_virtual_disk_identity(
            [entry.get("model"), ident.get("model")],
            ident.get("vendor") or entry.get("vendor"),
        )
        if not virtual and entry.get("temp_c") is not None:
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
