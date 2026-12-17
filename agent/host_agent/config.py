"""Generic declarative configuration loader for Host Agent."""

from dataclasses import dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import tomllib
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, Union

IPAddr = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def normalize_ip(raw: str) -> IPAddr:
    """Parse an IPv4/IPv6 string and unwrap IPv4-mapped IPv6 addresses."""
    addr = ipaddress.ip_address(raw)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _optional_str(value: Any) -> Optional[str]:
    """Treat empty strings (used instead of null in TOML) as None."""
    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


@dataclass(frozen=True)
class AccessControlConfig:
    allowed_ips: FrozenSet[IPAddr]
    allowed_origins: FrozenSet[str]
    mutation_header: str = "X-Host-Agent-Request"
    mutation_value: str = "1"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AccessControlConfig":
        allowed_ips = frozenset(normalize_ip(ip) for ip in data["allowed_ips"])
        allowed_origins = frozenset(data["allowed_origins"])
        if not allowed_ips:
            raise ValueError("allowed_ips must not be empty")
        if not allowed_origins:
            raise ValueError("allowed_origins must not be empty")
        if "*" in allowed_origins:
            raise ValueError("allowed_origins must not contain wildcard '*'")
        if "null" in allowed_origins:
            raise ValueError("allowed_origins must not contain 'null'")
        header = str(data.get("mutation_header", "X-Host-Agent-Request")).strip()
        if not header:
            raise ValueError("mutation_header must not be empty")
        return cls(
            allowed_ips=allowed_ips,
            allowed_origins=allowed_origins,
            mutation_header=header,
            mutation_value=str(data.get("mutation_value", "1")),
        )


@dataclass(frozen=True)
class DcgConfig:
    enable: bool = False
    bin: str = "dcg"
    config_file: str = "/etc/dcg/config.toml"
    state_dir: str = "/var/lib/dcg"
    user: Optional[str] = "dcg-gate"
    runuser_bin: str = "runuser"
    env_bin: str = "env"
    coreutils_path: str = "/usr/bin:/bin"

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "DcgConfig":
        if not data:
            return cls(enable=False)
        return cls(
            enable=bool(data.get("enable", False)),
            bin=str(data.get("bin") or "dcg"),
            config_file=str(data.get("config_file", "/etc/dcg/config.toml")),
            state_dir=str(data.get("state_dir", "/var/lib/dcg")),
            user=_optional_str(data.get("user", "dcg-gate")),
            runuser_bin=str(data.get("runuser_bin", "runuser")),
            env_bin=str(data.get("env_bin", "env")),
            coreutils_path=str(data.get("coreutils_path", "/usr/bin:/bin")),
        )


@dataclass(frozen=True)
class MonitoringConfig:
    enable: bool = True
    profiles: Tuple[str, ...] = ("common",)
    host_class: str = "bare-metal"
    parent_host: Optional[str] = None
    location: Optional[str] = None
    zone: Optional[str] = None
    public_egress_interfaces: Tuple[str, ...] = ()
    ignored_total_net_prefixes: Tuple[str, ...] = ("tailscale", "wg")
    storage_dir: str = "/var/lib/host-agent"
    memory_budget_mb: float = 3.0
    sqlite_cache_kb: int = 2048
    metrics: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    collectors: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    integrations: Dict[str, Any] = field(default_factory=dict)
    tool_paths: Dict[str, str] = field(default_factory=dict)
    watched_units: Tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "MonitoringConfig":
        if not data:
            return cls(enable=False)
        raw_metrics = data.get("metrics") or {}
        norm_metrics: Dict[str, Dict[str, Any]] = {}
        for name, cfg in raw_metrics.items():
            if not isinstance(cfg, dict):
                continue
            norm_metrics[str(name)] = {
                "interval_sec": float(cfg.get("interval_sec", cfg.get("intervalSec", 5))),
                "persist_tier": cfg.get("persist_tier", cfg.get("persistTier")),
            }
        raw_collectors = data.get("collectors") or {}
        norm_collectors: Dict[str, Dict[str, Any]] = {}
        for name, cfg in raw_collectors.items():
            if not isinstance(cfg, dict):
                continue
            norm_collectors[str(name)] = {
                "enable": bool(cfg.get("enable", True)),
                "interval_sec": float(cfg.get("interval_sec", cfg.get("intervalSec", 30))),
                **{k: v for k, v in cfg.items() if k not in ("enable", "interval_sec", "intervalSec")},
            }
        return cls(
            enable=bool(data.get("enable", True)),
            profiles=tuple(str(p) for p in data.get("profiles", ("common",))),
            host_class=str(data.get("host_class", "bare-metal")),
            parent_host=_optional_str(data.get("parent_host")),
            location=_optional_str(data.get("location")),
            zone=_optional_str(data.get("zone")),
            public_egress_interfaces=tuple(str(i) for i in data.get("public_egress_interfaces", ())),
            ignored_total_net_prefixes=tuple(
                str(i) for i in data.get("ignored_total_net_prefixes", ("tailscale", "wg"))
            ),
            storage_dir=str(data.get("storage_dir", "/var/lib/host-agent")),
            memory_budget_mb=float(data.get("memory_budget_mb", 3.0)),
            sqlite_cache_kb=int(data.get("sqlite_cache_kb", 2048)),
            metrics=norm_metrics,
            collectors=norm_collectors,
            integrations=dict(data.get("integrations") or {}),
            tool_paths={str(k): str(v) for k, v in (data.get("tool_paths") or {}).items()},
            watched_units=tuple(str(u) for u in data.get("watched_units", ())),
        )


@dataclass(frozen=True)
class HostAgentConfig:
    hostname: str
    port: int
    bind_address: str
    tls_certfile: str
    tls_keyfile: str
    access_control: AccessControlConfig
    dcg: DcgConfig = field(default_factory=lambda: DcgConfig(enable=False))
    monitoring: MonitoringConfig = field(default_factory=lambda: MonitoringConfig(enable=False))
    runuser_bin: str = "runuser"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HostAgentConfig":
        ac = AccessControlConfig.from_dict(data["access_control"])
        dcg = DcgConfig.from_dict(data.get("dcg"))
        mon = MonitoringConfig.from_dict(data.get("monitoring"))
        tls = data.get("tls") or {}
        return cls(
            hostname=str(data["hostname"]),
            port=int(data.get("port", 8449)),
            bind_address=str(data.get("bind_address", "::")),
            tls_certfile=str(tls.get("cert_file", "")),
            tls_keyfile=str(tls.get("key_file", "")),
            access_control=ac,
            dcg=dcg,
            monitoring=mon,
            runuser_bin=str(data.get("runuser_bin", dcg.runuser_bin)),
        )

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "HostAgentConfig":
        config_path = Path(path)
        text = config_path.read_text(encoding="utf-8")
        if config_path.suffix.lower() == ".toml":
            raw = tomllib.loads(text)
            if isinstance(raw, dict) and isinstance(raw.get("agent"), dict) and "hostname" not in raw:
                raw = raw["agent"]
        else:
            raw = json.loads(text)
        return cls.from_dict(raw)

    @classmethod
    def from_env(cls) -> "HostAgentConfig":
        cfg_path = os.environ.get("HOST_AGENT_CONFIG")
        if not cfg_path:
            local_config = Path.cwd() / "config.toml"
            if not local_config.is_file():
                raise RuntimeError(
                    "HOST_AGENT_CONFIG is not set and ./config.toml was not found; "
                    "set HOST_AGENT_CONFIG or create config.toml from config.example.toml"
                )
            cfg_path = str(local_config)
        return cls.from_file(cfg_path)
