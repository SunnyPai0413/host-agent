"""Gateway role collector: optional Multi-WAN status reuse, Conntrack, MosDNS, SFP DDM, Kea DHCP, rsync mirrors."""

import csv
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

from ..base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd


def parse_prometheus_text(text: str) -> Dict[str, List[Tuple[Dict[str, str], float]]]:
    """Minimal zero-dependency Prometheus exposition text parser."""
    out: Dict[str, List[Tuple[Dict[str, str], float]]] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) < 2:
            continue
        metric_part, val_str = parts[0], parts[1]
        try:
            val = float(val_str)
        except ValueError:
            continue
        labels: Dict[str, str] = {}
        if "{" in metric_part and metric_part.endswith("}"):
            name, lbl_str = metric_part.split("{", 1)
            lbl_str = lbl_str[:-1]
            for m in re.finditer(r'([a-zA-Z_][a-zA-Z0-9_]*)="([^"]*)"', lbl_str):
                labels[m.group(1)] = m.group(2)
        else:
            name = metric_part
        out.setdefault(name, []).append((labels, val))
    return out


def fetch_local_text(url: str, *, timeout: float = 2.0, headers: Optional[Dict[str, str]] = None) -> Optional[str]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
    return None


def parse_sfp_ddm(stdout: str) -> Dict[str, Optional[float]]:
    temp_c = None
    rx_dbm = None
    tx_dbm = None
    bias_ma = None
    for line in stdout.splitlines():
        if ":" not in line:
            continue
        k, v = [p.strip() for p in line.split(":", 1)]
        lk = k.lower()
        if lk == "module temperature":
            m = re.search(r"(-?\d+(?:\.\d+)?)\s*degrees\s*C", v, re.I)
            if m:
                temp_c = float(m.group(1))
        elif lk == "receiver signal average optical power":
            m = re.search(r"(-?\d+(?:\.\d+)?)\s*dBm", v, re.I)
            if m:
                rx_dbm = float(m.group(1))
        elif lk == "laser output power":
            m = re.search(r"(-?\d+(?:\.\d+)?)\s*dBm", v, re.I)
            if m:
                tx_dbm = float(m.group(1))
        elif lk == "laser bias current":
            m = re.search(r"(-?\d+(?:\.\d+)?)\s*mA", v, re.I)
            if m:
                bias_ma = float(m.group(1))
    return {"temp_c": temp_c, "rx_power_dbm": rx_dbm, "tx_power_dbm": tx_dbm, "bias_ma": bias_ma}


def parse_kea_leases_count(lease_dir: Path = Path("/var/lib/kea")) -> Optional[int]:
    if not lease_dir.is_dir():
        return None
    now = int(time.time())
    latest_by_addr: Dict[str, int] = {}
    found_any = False
    for csv_file in sorted(lease_dir.glob("*.csv")):
        if csv_file.name.endswith(".completed"):
            continue
        found_any = True
        try:
            with csv_file.open("r", encoding="utf-8", errors="replace") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    addr = row.get("address")
                    exp = row.get("expire")
                    state = row.get("state", "0")
                    if not addr or not exp:
                        continue
                    try:
                        exp_ts = int(exp)
                        st = int(state)
                    except ValueError:
                        continue
                    latest_by_addr[addr] = exp_ts if st == 0 else 0
        except OSError:
            continue
    if not found_any:
        return None
    return sum(1 for exp_ts in latest_by_addr.values() if exp_ts > now)


def parse_mirror_log_tail(log_path: Path) -> Dict[str, Any]:
    if not log_path.is_file():
        return {"exists": False}
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            if size > 8192:
                fh.seek(size - 8192)
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {"exists": False}

    progress_pct = None
    speed = None
    transferred_bytes = None
    exit_code = None

    for line in reversed(tail.splitlines()):
        if exit_code is None:
            m_exit = re.search(r"退出码：(\d+)|status=(\d+)", line)
            if m_exit:
                exit_code = int(m_exit.group(1) or m_exit.group(2))
        if transferred_bytes is None:
            m_tx = re.search(r"Total transferred file size:\s*([\d,]+)\s*bytes", line)
            if m_tx:
                transferred_bytes = int(m_tx.group(1).replace(",", ""))
        if progress_pct is None:
            m_prog = re.search(r"(\d+)%\s+([\d.]+\S+/s)", line)
            if m_prog:
                progress_pct = int(m_prog.group(1))
                speed = m_prog.group(2)

    return {
        "exists": True,
        "progress_pct": progress_pct,
        "speed": speed,
        "transferred_bytes": transferred_bytes,
        "last_exit_code": exit_code,
    }


class GatewayCollector:
    """Gateway collector driven exclusively by declarative integrations config."""

    def __init__(self, multiwan_status_path: Optional[Path] = None):
        self._override_multiwan_path = multiwan_status_path
        self._last_active: Optional[Dict[str, Any]] = None
        self._last_line_states: Dict[Tuple[str, str], Tuple[bool, str, Tuple[str, ...]]] = {}
        self._last_wan_probe_ts: Optional[float] = None
        self._last_mirror_active: Dict[str, bool] = {}

    def collect_fast(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        ct_raw = read_text_safe(snap.proc_root / "sys/net/netfilter/nf_conntrack_count")
        ct_max_raw = read_text_safe(snap.proc_root / "sys/net/netfilter/nf_conntrack_max")
        ct_count = int(ct_raw.strip()) if ct_raw and ct_raw.strip().isdigit() else None
        ct_max = int(ct_max_raw.strip()) if ct_max_raw and ct_max_raw.strip().isdigit() else None
        if ct_count is not None:
            ctx.record_metric("net.conntrack_count", float(ct_count), snap.ts)

        wan_summary = self._collect_multiwan(ctx, snap)

        ctx.patch_current("gateway", {
            "conntrack_count": ct_count,
            "conntrack_max": ct_max,
            "multiwan": wan_summary,
            "ts": int(snap.ts),
        })

    def _collect_multiwan(self, ctx: CollectorContext, snap: TickSnapshot) -> Optional[Dict[str, Any]]:
        status_path = self._override_multiwan_path
        if status_path is None:
            raw_path = ctx.config.monitoring.integrations.get("multi_wan_status_file")
            if not raw_path:
                return None
            status_path = Path(raw_path)

        raw = read_text_safe(status_path)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None

        updated_at = data.get("updatedAt")
        is_new_round = updated_at is not None and updated_at != self._last_wan_probe_ts
        self._last_wan_probe_ts = updated_at

        active = data.get("active") or {}
        if self._last_active is not None and active != self._last_active:
            ctx.store.record_event(
                category="wan",
                severity="warn",
                source="multiwan",
                event_type="wan_failover",
                message=f"WAN failover: IPv4 {self._last_active.get('ipv4')}->{active.get('ipv4')}, IPv6 {self._last_active.get('ipv6')}->{active.get('ipv6')}",
                details={"prev": self._last_active, "curr": active},
                ts=int(snap.ts),
            )
        self._last_active = dict(active)

        lines_out: Dict[str, Any] = {}
        for line_name, line in (data.get("lines") or {}).items():
            carrier = bool(line.get("carrier"))
            pd_prefixes = tuple(sorted(p.get("prefix", "") for p in (line.get("pd") or []) if isinstance(p, dict)))
            fam_out: Dict[str, Any] = {}
            for family in ("ipv4", "ipv6"):
                finfo = line.get(family) or {}
                health = finfo.get("health") or {}
                state = str(health.get("state", "unknown"))
                metrics = health.get("metrics") or {}

                key = (line_name, family)
                sig = (carrier, state, pd_prefixes if family == "ipv6" else ())
                prev_sig = self._last_line_states.get(key)
                if prev_sig is not None and prev_sig != sig:
                    if prev_sig[0] != carrier or prev_sig[1] != state:
                        sev = "error" if (not carrier or state == "down") else "info"
                        ctx.store.record_event(
                            category="wan",
                            severity=sev,
                            source=f"{line_name}/{family}",
                            event_type="link_state_change",
                            message=f"{line_name} {family}: carrier={carrier} state={prev_sig[1]}->{state}",
                            details={"line": line_name, "family": family, "carrier": carrier, "state": state},
                            ts=int(snap.ts),
                        )
                    elif family == "ipv6" and prev_sig[2] != sig[2]:
                        ctx.store.record_event(
                            category="wan",
                            severity="info",
                            source=f"{line_name}/ipv6",
                            event_type="pd_change",
                            message=f"{line_name} IPv6 PD changed: {list(prev_sig[2])} -> {list(sig[2])}",
                            details={"prev_pd": list(prev_sig[2]), "curr_pd": list(sig[2])},
                            ts=int(snap.ts),
                        )
                self._last_line_states[key] = sig

                rtt_ms = metrics.get("rttMs")
                total_sent = metrics.get("totalSent")
                total_recv = metrics.get("totalReceived")
                loss_pct = None

                if is_new_round and total_sent is not None and total_recv is not None:
                    d_sent, _, _ = ctx.counters.update(
                        f"wan:{line_name}:{family}:sent", float(total_sent), snap.mono, boot_id=snap.boot_id()
                    )
                    d_recv, _, _ = ctx.counters.update(
                        f"wan:{line_name}:{family}:recv", float(total_recv), snap.mono, boot_id=snap.boot_id()
                    )
                    if d_sent is None or d_recv is None:
                        d_sent = float(metrics.get("roundSent", 0))
                        d_recv = float(metrics.get("roundReceived", 0))
                    lbl = {"line": line_name, "family": family}
                    if d_sent > 0:
                        d_lost = max(0.0, d_sent - d_recv)
                        loss_pct = (d_lost / d_sent) * 100.0
                        ctx.record_metric("wan.loss_pct", loss_pct, snap.ts, labels=lbl, weight=d_sent)
                    if rtt_ms is not None and d_recv > 0:
                        ctx.record_metric("wan.rtt_ms", float(rtt_ms), snap.ts, labels=lbl, weight=d_recv)
                elif metrics.get("roundSent"):
                    rs = float(metrics["roundSent"])
                    rr = float(metrics.get("roundReceived", 0))
                    loss_pct = max(0.0, (rs - rr) / rs * 100.0) if rs > 0 else None

                fam_out[family] = {
                    "state": state,
                    "rtt_ms": rtt_ms,
                    "loss_pct": round(loss_pct, 2) if loss_pct is not None else None,
                    "total_sent": total_sent,
                    "total_received": total_recv,
                }
            lines_out[line_name] = {
                "interface": line.get("interface"),
                "provider": line.get("provider"),
                "carrier": carrier,
                "pd": list(pd_prefixes),
                **fam_out,
            }
        return {"active": active, "updated_at": updated_at, "lines": lines_out}

    def collect_dns_and_mirrors(self, ctx: CollectorContext) -> None:
        now = time.time()
        mono = time.monotonic()
        dns_info = self._collect_mosdns(ctx, now, mono)
        # Mirror sync is collected by the Storage role (StorageCollector.collect_mirrors).
        ctx.patch_current("gateway", {
            "dns": dns_info,
            "ts": int(now),
        })

    def _collect_mosdns(self, ctx: CollectorContext, now: float, mono: float) -> Optional[Dict[str, Any]]:
        ep = ctx.config.monitoring.integrations.get("mosdns_metrics_url")
        if not ep:
            return None
        text = fetch_local_text(ep, timeout=2.0)
        if not text:
            return {"available": False, "endpoint": ep}
        parsed = parse_prometheus_text(text)

        q_total = sum(v for _, v in parsed.get("mosdns_metrics_collector_query_total", []))
        err_total = sum(v for _, v in parsed.get("mosdns_metrics_collector_err_total", []))
        lat_sum = sum(v for _, v in parsed.get("mosdns_metrics_collector_response_latency_millisecond_sum", []))
        lat_cnt = sum(v for _, v in parsed.get("mosdns_metrics_collector_response_latency_millisecond_count", []))

        dq, _, _ = ctx.counters.update("mosdns:query_total", q_total, mono)
        de, _, _ = ctx.counters.update("mosdns:err_total", err_total, mono)
        dl_sum, _, _ = ctx.counters.update("mosdns:lat_sum", lat_sum, mono)
        dl_cnt, _, _ = ctx.counters.update("mosdns:lat_cnt", lat_cnt, mono)

        if dq is not None:
            ctx.record_metric("dns.queries", dq, now, sum_increment=dq)
        if de is not None:
            ctx.record_metric("dns.errors", de, now, sum_increment=de)
        avg_lat = None
        if dl_sum is not None and dl_cnt is not None and dl_cnt > 0:
            avg_lat = dl_sum / dl_cnt
            ctx.record_metric("dns.latency_ms", avg_lat, now, weight=dl_cnt)

        cache_hits = sum(v for _, v in parsed.get("mosdns_cache_hit_total", []))
        cache_queries = sum(v for _, v in parsed.get("mosdns_cache_query_total", []))
        cache_hit_pct = round(cache_hits / cache_queries * 100.0, 2) if cache_queries > 0 else None

        return {
            "available": True,
            "queries_delta": dq,
            "errors_delta": de,
            "latency_ms": round(avg_lat, 2) if avg_lat is not None else None,
            "cache_hit_pct": cache_hit_pct,
        }

    def _collect_mirrors(self, ctx: CollectorContext, now: float) -> Optional[Dict[str, Any]]:
        mirrors = ctx.config.monitoring.integrations.get("rsync_mirrors") or []
        if not mirrors:
            return None
        systemctl = ctx.tool("systemctl") or "systemctl"
        out: Dict[str, Any] = {}
        for item in mirrors:
            name = item.get("name")
            unit = item.get("unit")
            log_file = item.get("log_file")
            if not name or not unit:
                continue
            rc, active_out, _ = run_readonly_cmd(
                [systemctl, "show", "--no-pager", "-p", "ActiveState", "-p", "Result", "-p", "ExecMainStatus", unit],
                timeout=3.0,
            )
            props = {}
            if rc == 0:
                for line in active_out.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        props[k] = v
            is_running = props.get("ActiveState") in ("activating", "active")
            tail_info = parse_mirror_log_tail(Path(log_file)) if log_file else {"exists": False}

            prev_running = self._last_mirror_active.get(name)
            if prev_running is True and not is_running:
                res = props.get("Result", "unknown")
                sev = "info" if res == "success" else "error"
                ctx.store.record_event(
                    category="mirror",
                    severity=sev,
                    source=unit,
                    event_type="sync_finished",
                    message=f"Mirror sync {name} finished: result={res}, transferred={tail_info.get('transferred_bytes')}",
                    details={"mirror": name, "result": res, **tail_info},
                    ts=int(now),
                )
            self._last_mirror_active[name] = is_running
            out[name] = {
                "running": is_running,
                "active_state": props.get("ActiveState"),
                "result": props.get("Result"),
                **tail_info,
            }
        return out

    def collect_sfp_and_dhcp(self, ctx: CollectorContext) -> None:
        now = time.time()
        sfp_out: Dict[str, Any] = {}
        ethtool = ctx.tool("ethtool")
        if ethtool:
            net_dir = Path("/sys/class/net")
            if net_dir.is_dir():
                for p in sorted(net_dir.iterdir()):
                    name = p.name
                    if name == "lo" or name.startswith(("veth", "docker", "br-", "tailscale", "ppp", "wg")):
                        continue
                    if not (p / "device").exists():
                        continue
                    rc, out, _ = run_readonly_cmd([ethtool, "-m", name], timeout=2.0)
                    if rc != 0 or not out.strip():
                        continue
                    ddm = parse_sfp_ddm(out)
                    if any(v is not None for v in ddm.values()):
                        lbl = {"iface": name}
                        if ddm["rx_power_dbm"] is not None:
                            ctx.record_metric("sfp.rx_power_dbm", ddm["rx_power_dbm"], now, labels=lbl)
                        if ddm["tx_power_dbm"] is not None:
                            ctx.record_metric("sfp.tx_power_dbm", ddm["tx_power_dbm"], now, labels=lbl)
                        if ddm["temp_c"] is not None:
                            ctx.record_metric("sfp.temp_c", ddm["temp_c"], now, labels=lbl)
                        sfp_out[name] = ddm

        lease_dir_raw = ctx.config.monitoring.integrations.get("kea_lease_dir")
        leases = parse_kea_leases_count(Path(lease_dir_raw)) if lease_dir_raw else None
        if leases is not None:
            ctx.record_metric("dhcp.leases", float(leases), now)

        ctx.patch_current("gateway", {
            "sfp": sfp_out or None,
            "dhcp_leases": leases,
            "ts": int(now),
        })
