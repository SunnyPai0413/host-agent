"""Role-specific collector registry."""

from .compute import ComputeCollector, ComputeVmCollector
from .desktop import DesktopCollector
from .gateway import GatewayCollector
from .iot import IotCollector
from .proxy import MihomoUpstreamCollector, ProxyCollector
from .storage import StorageCollector
from ..gpu import GpuCollector
from ..network_info import NetworkInfoCollector
from ..smart import SmartCollector


def _collector_interval(mcfg, name: str, default: float) -> float:
    cfg = (mcfg.collectors or {}).get(name) or {}
    try:
        return max(1.0, float(cfg.get("interval_sec", default)))
    except (TypeError, ValueError):
        return default


def _collector_enabled(mcfg, name: str) -> bool:
    cfg = (mcfg.collectors or {}).get(name) or {}
    return bool(cfg.get("enable", True))


def register_role_collectors(runtime) -> None:
    profiles = set(runtime.mcfg.profiles)
    mcfg = runtime.mcfg

    # Hardware-driven collectors: independent of Desktop/Storage role selection.
    if _collector_enabled(mcfg, "gpu"):
        gpu = GpuCollector()
        runtime.register_fast_hook("gpu", _collector_interval(mcfg, "gpu", 5.0), gpu.collect_fast)
    if _collector_enabled(mcfg, "smart"):
        smart = SmartCollector()
        runtime.register_slow_hook("smart", _collector_interval(mcfg, "smart", 1800.0), smart.collect)
    if _collector_enabled(mcfg, "network_info"):
        ninfo = NetworkInfoCollector()
        runtime.register_slow_hook("network_info", _collector_interval(mcfg, "network_info", 30.0), ninfo.collect)
    if mcfg.integrations.get("mihomo_api_url"):
        mihomo = MihomoUpstreamCollector()
        runtime.register_slow_hook("proxy_mihomo", _collector_interval(mcfg, "proxy_upstream", 30.0), mihomo.collect)

    if "gateway" in profiles:
        gw = GatewayCollector()
        runtime.register_fast_hook("gateway_fast", 5.0, gw.collect_fast)
        runtime.register_slow_hook("gateway_dns", 30.0, gw.collect_dns_and_mirrors)
        runtime.register_slow_hook("gateway_sfp_dhcp", 300.0, gw.collect_sfp_and_dhcp)

    if "storage" in profiles:
        st = StorageCollector()
        runtime.register_fast_hook("storage_zfs_io", 5.0, st.collect_zfs_fast)
        runtime.register_slow_hook("storage_zfs_pool", 300.0, st.collect_zfs_pools)
        runtime.register_slow_hook("storage_raid", 60.0, st.collect_raid)
        runtime.register_slow_hook("storage_mirrors", 60.0, st.collect_mirrors)

    if "compute" in profiles:
        cp = ComputeCollector()
        runtime.register_fast_hook("compute_builds", 5.0, cp.collect_builds)
        runtime.register_slow_hook("compute_nix_store", 3600.0, cp.collect_nix_store)
        vms = ComputeVmCollector()
        runtime.register_slow_hook("compute_vms", _collector_interval(mcfg, "compute_vms", 60.0), vms.collect)

    if "proxy" in profiles:
        px = ProxyCollector()
        runtime.register_fast_hook("proxy_tcp_conns", 10.0, px.collect_fast)
        runtime.register_slow_hook("proxy_hysteria2", 10.0, px.collect_hysteria2)
        runtime.register_slow_hook("proxy_http_derp", 30.0, px.collect_http_and_docker)
        runtime.register_slow_hook("proxy_pg_conns", 60.0, px.collect_postgres_connections)
        runtime.register_slow_hook("proxy_pg_size", 3600.0, px.collect_postgres_size)

    if "desktop" in profiles:
        dk = DesktopCollector()
        runtime.register_fast_hook("desktop_fast", 5.0, dk.collect_fast)
        runtime.register_slow_hook("desktop_sensors", 30.0, dk.collect_sensors_and_battery)

    if "iot" in profiles:
        iot = IotCollector()
        runtime.register_slow_hook("iot_usb", 30.0, iot.collect_usb)
        runtime.register_slow_hook("iot_cups", 60.0, iot.collect_cups)
