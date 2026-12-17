"""Read-only iproute2 / tunnel inventory: addresses, routes, policy rules and tunnels."""

import ipaddress
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import CollectorContext, read_text_safe, run_readonly_cmd

PRIVATE_V4 = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8", "100.64.0.0/10",
))
PRIVATE_V6 = tuple(ipaddress.ip_network(n) for n in (
    "fc00::/7", "fe80::/10", "::1/128",
))


def _classify_address(ifname: str, local: str, family: str) -> str:
    if ifname.startswith("tailscale") or ifname.startswith("wg"):
        return "tailscale" if ifname.startswith("tailscale") else "tunnel"
    try:
        addr = ipaddress.ip_address(local)
    except ValueError:
        return "lan"
    if addr.is_loopback or addr.is_link_local:
        return "lan"
    if family == "inet":
        if any(addr in net for net in PRIVATE_V4):
            return "lan"
        return "public"
    if any(addr in net for net in PRIVATE_V6):
        return "lan"
    if addr.is_global:
        return "public"
    return "lan"


def parse_ip_addr_json(data: Any) -> Dict[str, Any]:
    interfaces: Dict[str, Any] = {}
    public_v4: List[str] = []
    public_v6: List[str] = []
    lan_ips: List[str] = []
    tailscale_ips: List[str] = []
    if not isinstance(data, list):
        return {
            "interfaces": interfaces, "public_ipv4": public_v4, "public_ipv6": public_v6,
            "lan_ips": lan_ips, "tailscale_ips": tailscale_ips,
        }
    for iface in data:
        if not isinstance(iface, dict):
            continue
        ifname = iface.get("ifname")
        if not ifname:
            continue
        addrs: List[Dict[str, Any]] = []
        for item in iface.get("addr_info") or []:
            if not isinstance(item, dict):
                continue
            local = item.get("local")
            family = item.get("family")
            if not local or family not in ("inet", "inet6"):
                continue
            kind = _classify_address(ifname, local, family)
            rec = {
                "family": family,
                "local": local,
                "prefixlen": item.get("prefixlen"),
                "scope": item.get("scope"),
                "dynamic": bool(item.get("dynamic", False)),
                "deprecated": bool(item.get("deprecated", False)),
                "temporary": bool(item.get("temporary", False)),
                "label": item.get("label"),
                "kind": kind,
            }
            addrs.append(rec)
            if kind == "public":
                if family == "inet" and local not in public_v4:
                    public_v4.append(local)
                elif family == "inet6" and local not in public_v6:
                    public_v6.append(local)
            elif kind == "lan":
                if local not in lan_ips:
                    lan_ips.append(local)
            elif kind == "tailscale":
                if local not in tailscale_ips:
                    tailscale_ips.append(local)
        interfaces[ifname] = {
            "addresses": addrs,
            "mac": iface.get("address"),
            "operstate": iface.get("operstate"),
        }
    return {
        "interfaces": interfaces,
        "public_ipv4": public_v4,
        "public_ipv6": public_v6,
        "lan_ips": lan_ips,
        "tailscale_ips": tailscale_ips,
    }


def _select_primary(
    addr_data: Dict[str, Any],
    default_routes: List[Dict[str, Any]],
    family: str,
) -> Optional[str]:
    key = "public_ipv4" if family == "inet" else "public_ipv6"
    candidates = addr_data.get(key) or []
    if not candidates:
        return None
    preferred_ifaces = {r.get("dev") for r in default_routes if r.get("dev")}
    preferred_src = {
        r.get("prefsrc") for r in default_routes
        if r.get("prefsrc") in candidates
    }
    if preferred_src:
        return sorted(preferred_src)[0]
    for ifname, info in (addr_data.get("interfaces") or {}).items():
        if ifname not in preferred_ifaces:
            continue
        for a in info.get("addresses") or []:
            if a.get("family") == family and a.get("kind") == "public" and not a.get("deprecated"):
                return a.get("local")
    # Prefer stable (non-temporary) IPv6 addresses.
    if family == "inet6":
        for ifname, info in (addr_data.get("interfaces") or {}).items():
            for a in info.get("addresses") or []:
                if a.get("family") == family and a.get("kind") == "public" and not a.get("temporary") and not a.get("deprecated"):
                    return a.get("local")
    return candidates[0]


def parse_ip_route_json(data: Any, family: str) -> Dict[str, Any]:
    routes: List[Dict[str, Any]] = []
    if not isinstance(data, list):
        return {"family": family, "default": [], "routes": []}
    for item in data:
        if not isinstance(item, dict):
            continue
        dst = item.get("dst") or "default"
        rec = {
            "family": family,
            "dst": dst,
            "gateway": item.get("gateway"),
            "dev": item.get("dev"),
            "table": item.get("table"),
            "protocol": item.get("protocol"),
            "metric": item.get("metric"),
            "prefsrc": item.get("prefsrc"),
            "scope": item.get("scope"),
            "type": item.get("type") or "unicast",
        }
        routes.append(rec)
    defaults = [r for r in routes if r["dst"] == "default"]
    return {"family": family, "default": defaults, "routes": routes[:100]}


def parse_ip_rule_json(data: Any, family: str) -> List[Dict[str, Any]]:
    rules: List[Dict[str, Any]] = []
    if not isinstance(data, list):
        return rules
    for item in data:
        if not isinstance(item, dict):
            continue
        rules.append({
            "family": family,
            "priority": item.get("priority"),
            "src": item.get("src"),
            "dst": item.get("dst"),
            "dev": item.get("dev"),
            "table": item.get("table"),
            "fwmark": item.get("fwmark"),
            "action": item.get("action") or item.get("type"),
            "iif": item.get("iif"),
            "oif": item.get("oif"),
        })
    return rules


def parse_wg_dump(text: str) -> List[Dict[str, Any]]:
    tunnels: List[Dict[str, Any]] = []
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 5:
            iface, _priv, _pub, listen_port, fwmark = parts
            tunnels.append({
                "type": "wireguard",
                "name": iface,
                "interface": iface,
                "peer": None,
                "endpoint": None,
                "allowed_ips": [],
                "state": "listening",
                "last_handshake": None,
                "rx_bytes": None,
                "tx_bytes": None,
                "listen_port": int(listen_port) if listen_port.isdigit() else None,
                "fwmark": fwmark,
            })
        elif len(parts) == 9:
            iface, peer_pub, _preshared, endpoint, allowed, handshake, rx, tx, keepalive = parts
            hs = int(handshake) if handshake.isdigit() else 0
            now = int(time.time())
            state = "connected" if hs > 0 and now - hs <= 180 else ("idle" if hs > 0 else "down")
            tunnels.append({
                "type": "wireguard",
                "name": f"{iface}:{peer_pub[:8]}",
                "interface": iface,
                "peer": peer_pub,
                "endpoint": endpoint if endpoint != "(none)" else None,
                "allowed_ips": [x.strip() for x in allowed.split(",") if x.strip()],
                "state": state,
                "last_handshake": hs if hs > 0 else None,
                "rx_bytes": int(rx) if rx.isdigit() else None,
                "tx_bytes": int(tx) if tx.isdigit() else None,
                "persistent_keepalive": int(keepalive) if keepalive.isdigit() else None,
            })
    return tunnels


def parse_tailscale_status(data: Any) -> List[Dict[str, Any]]:
    tunnels: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return tunnels
    self_info = data.get("Self") or {}
    if isinstance(self_info, dict) and (self_info.get("TailscaleIPs") or self_info.get("BackendState")):
        tunnels.append({
            "type": "tailscale",
            "name": self_info.get("HostName") or "self",
            "interface": data.get("TailscaleInterfaceName") or "tailscale0",
            "peer": (self_info.get("DNSName") or "").rstrip(".") or None,
            "endpoint": None,
            "allowed_ips": self_info.get("TailscaleIPs") or [],
            "state": "online" if self_info.get("Online") else str(self_info.get("BackendState") or "unknown").lower(),
            "last_handshake": self_info.get("LastHandshake"),
            "rx_bytes": None,
            "tx_bytes": None,
            "relay": self_info.get("Relay"),
            "self": True,
        })
    peers = data.get("Peer")
    if isinstance(peers, dict):
        for peer in peers.values():
            if not isinstance(peer, dict):
                continue
            ips = peer.get("TailscaleIPs") or []
            online = bool(peer.get("Online"))
            tunnels.append({
                "type": "tailscale",
                "name": peer.get("HostName") or (peer.get("DNSName") or "").rstrip(".") or (ips[0] if ips else "peer"),
                "interface": data.get("TailscaleInterfaceName") or "tailscale0",
                "peer": (peer.get("DNSName") or "").rstrip(".") or (ips[0] if ips else None),
                "endpoint": peer.get("CurAddr") or peer.get("Relay"),
                "allowed_ips": ips,
                "state": "online" if online else "offline",
                "last_handshake": peer.get("LastHandshake"),
                "rx_bytes": peer.get("RxBytes"),
                "tx_bytes": peer.get("TxBytes"),
                "relay": peer.get("Relay"),
                "direct": bool(peer.get("CurAddr")),
                "exit_node": bool(peer.get("ExitNode")),
                "self": False,
            })
    return tunnels


def parse_link_kinds(data: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(data, list):
        return out
    kinds = {"tun", "tap", "wireguard", "gre", "gretap", "ip6gre", "ip6gretap", "ip6tnl", "sit", "ipip", "vxlan", "geneve"}
    for item in data:
        if not isinstance(item, dict):
            continue
        linkinfo = item.get("linkinfo") or {}
        kind = linkinfo.get("info_kind")
        if kind not in kinds:
            continue
        ifname = item.get("ifname")
        if not ifname:
            continue
        out.append({
            "type": kind,
            "name": ifname,
            "interface": ifname,
            "peer": None,
            "endpoint": None,
            "allowed_ips": [],
            "state": item.get("operstate") or "unknown",
            "last_handshake": None,
            "rx_bytes": None,
            "tx_bytes": None,
            "link_kind": kind,
        })
    return out


class NetworkInfoCollector:
    """Collect addresses, routes, rules and tunnels via iproute2 and native tunnel tools."""

    def _run_json(self, ip_bin: str, args: List[str]) -> Any:
        rc, out, _ = run_readonly_cmd([ip_bin] + args, timeout=4.0)
        if rc != 0 or not out.strip():
            return None
        try:
            return json.loads(out)
        except ValueError:
            return None

    def collect(self, ctx: CollectorContext) -> None:
        ip_bin = ctx.tool("ip") or "ip"
        now = time.time()
        addr_raw = self._run_json(ip_bin, ["-j", "addr", "show"])
        addr_data = parse_ip_addr_json(addr_raw)
        routes4_raw = self._run_json(ip_bin, ["-j", "-4", "route", "show", "table", "all"])
        routes6_raw = self._run_json(ip_bin, ["-j", "-6", "route", "show", "table", "all"])
        rules4_raw = self._run_json(ip_bin, ["-j", "-4", "rule", "show"])
        rules6_raw = self._run_json(ip_bin, ["-j", "-6", "rule", "show"])
        r4 = parse_ip_route_json(routes4_raw, "ipv4")
        r6 = parse_ip_route_json(routes6_raw, "ipv6")
        rules4 = parse_ip_rule_json(rules4_raw, "ipv4")
        rules6 = parse_ip_rule_json(rules6_raw, "ipv6")

        tunnels: List[Dict[str, Any]] = []
        wg_bin = ctx.tool("wg")
        if wg_bin:
            rc, out, _ = run_readonly_cmd([wg_bin, "show", "all", "dump"], timeout=3.0)
            if rc == 0 and out.strip():
                tunnels.extend(parse_wg_dump(out))
        tailscale_bin = ctx.tool("tailscale")
        if tailscale_bin:
            rc, out, _ = run_readonly_cmd([tailscale_bin, "status", "--json"], timeout=4.0)
            if rc == 0 and out.strip():
                try:
                    tunnels.extend(parse_tailscale_status(json.loads(out)))
                except ValueError:
                    pass
        link_raw = self._run_json(ip_bin, ["-j", "link", "show"])
        existing_ifaces = {t.get("interface") for t in tunnels if t.get("interface")}
        for item in parse_link_kinds(link_raw):
            if item["interface"] in existing_ifaces:
                continue
            if item["interface"].startswith("tailscale") and any(t.get("type") == "tailscale" for t in tunnels):
                continue
            tunnels.append(item)

        patch: Dict[str, Any] = {
            "addresses": addr_data.get("interfaces") or {},
            "public_ipv4": _select_primary(addr_data, r4["default"], "inet"),
            "public_ipv6": _select_primary(addr_data, r6["default"], "inet6"),
            "public_ipv4_all": addr_data.get("public_ipv4") or [],
            "public_ipv6_all": addr_data.get("public_ipv6") or [],
            "lan_ips": addr_data.get("lan_ips") or [],
            "tailscale_ips": addr_data.get("tailscale_ips") or [],
            "routes": {
                "default4": r4["default"],
                "default6": r6["default"],
                "routes4": r4["routes"],
                "routes6": r6["routes"],
                "rules4": rules4,
                "rules6": rules6,
            },
            "tunnels": tunnels,
            "network_info_ts": int(now),
        }
        ctx.patch_current("network", patch)
        if "gateway" in getattr(ctx.config.monitoring, "profiles", ()):
            ctx.patch_current("gateway", {
                "routes": patch["routes"],
                "tunnels": tunnels,
                "addresses": patch["addresses"],
                "ts": int(now),
            })
