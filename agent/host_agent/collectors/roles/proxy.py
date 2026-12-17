"""Proxy role collector: protocol-separated connections, Hysteria2 read-only stats, Caddy, Docker, PostgreSQL."""

import http.client
import json
from pathlib import Path
import socket
import time
from typing import Any, Dict, List, Optional, Set

from ..base import CollectorContext, TickSnapshot, read_text_safe, run_readonly_cmd
from .gateway import fetch_local_text, parse_prometheus_text


def count_established_tcp_by_local_ports(
    local_ports: Set[int],
    proc_root: Path = Path("/proc"),
) -> Optional[int]:
    if not local_ports:
        return None
    count = 0
    read_any = False
    for fname in ("net/tcp", "net/tcp6"):
        txt = read_text_safe(proc_root / fname)
        if not txt:
            continue
        read_any = True
        for line in txt.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 4 or cols[3] != "01":
                continue
            local_addr = cols[1]
            if ":" not in local_addr:
                continue
            try:
                port = int(local_addr.rsplit(":", 1)[1], 16)
            except ValueError:
                continue
            if port in local_ports:
                count += 1
    return count if read_any else None


def docker_unix_get_json(path: str, sock_path: str = "/var/run/docker.sock", timeout: float = 2.0) -> Optional[Any]:
    if not Path(sock_path).exists():
        return None

    class _UnixHTTPConnection(http.client.HTTPConnection):
        def connect(self):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(sock_path)
            self.sock = s

    conn = _UnixHTTPConnection("localhost", timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        if resp.status != 200:
            return None
        return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()


class ProxyCollector:
    """Cloud proxy, relay, Caddy, Docker, and PostgreSQL read-only collector."""

    def collect_fast(self, ctx: CollectorContext, snap: TickSnapshot) -> None:
        integ = ctx.config.monitoring.integrations
        tcp_ports = {int(p) for p in (integ.get("proxy_tcp_ports") or [])}
        tcp_conns = count_established_tcp_by_local_ports(tcp_ports, snap.proc_root)

        hy2_online = (ctx.snapshot_current().get("proxy") or {}).get("hysteria2_online_clients")
        combined_conns: Optional[int] = None
        if tcp_conns is not None or hy2_online is not None:
            combined_conns = (tcp_conns or 0) + (hy2_online or 0)
            ctx.record_metric("proxy.connections", float(combined_conns), snap.ts)

        ctx.patch_current("proxy", {
            "tcp_proxy_connections": tcp_conns,
            "proxy_connections_total": combined_conns,
            "ts": int(snap.ts),
        })

    def collect_hysteria2(self, ctx: CollectorContext) -> None:
        hy2 = ctx.config.monitoring.integrations.get("hysteria2_stats") or {}
        listen = hy2.get("listen")
        secret_file = hy2.get("secret_file")
        if not listen or not secret_file:
            return
        secret = read_text_safe(secret_file)
        if not secret:
            return
        headers = {"Authorization": secret.strip()}
        now = time.time()
        mono = time.monotonic()

        # 严格只读：绝不携带 ?clear=1，绝不调用 /kick
        traffic_txt = fetch_local_text(f"http://{listen}/traffic", timeout=2.0, headers=headers)
        online_txt = fetch_local_text(f"http://{listen}/online", timeout=2.0, headers=headers)
        if traffic_txt is None and online_txt is None:
            ctx.patch_current("proxy", {"hysteria2_available": False, "ts": int(now)})
            return

        total_tx = None
        total_rx = None
        if traffic_txt is not None:
            try:
                tdata = json.loads(traffic_txt)
                if isinstance(tdata, dict):
                    total_tx = sum(float(v.get("tx", 0)) for v in tdata.values() if isinstance(v, dict))
                    total_rx = sum(float(v.get("rx", 0)) for v in tdata.values() if isinstance(v, dict))
            except ValueError:
                pass

        online_clients = None
        if online_txt is not None:
            try:
                odata = json.loads(online_txt)
                if isinstance(odata, dict):
                    online_clients = sum(int(v) for v in odata.values() if isinstance(v, (int, float)))
            except ValueError:
                pass

        rx_bps = None
        tx_bps = None
        if total_rx is not None:
            drx, dt, _ = ctx.counters.update("hysteria2:rx", total_rx, mono)
            if drx is not None and dt and dt > 0:
                rx_bps = drx / dt
                ctx.record_metric("hysteria2.rx_bps", rx_bps, now, sum_increment=drx)
        if total_tx is not None:
            dtx, dt, _ = ctx.counters.update("hysteria2:tx", total_tx, mono)
            if dtx is not None and dt and dt > 0:
                tx_bps = dtx / dt
                ctx.record_metric("hysteria2.tx_bps", tx_bps, now, sum_increment=dtx)
        if online_clients is not None:
            ctx.record_metric("hysteria2.online_clients", float(online_clients), now)

        ctx.patch_current("proxy", {
            "hysteria2_available": True,
            "hysteria2_rx_bps": round(rx_bps, 2) if rx_bps is not None else None,
            "hysteria2_tx_bps": round(tx_bps, 2) if tx_bps is not None else None,
            "hysteria2_online_clients": online_clients,
            "ts": int(now),
        })

    def collect_http_and_docker(self, ctx: CollectorContext) -> None:
        integ = ctx.config.monitoring.integrations
        now = time.time()
        mono = time.monotonic()
        patch: Dict[str, Any] = {"ts": int(now)}

        caddy_url = integ.get("caddy_metrics_url")
        if caddy_url:
            text = fetch_local_text(caddy_url, timeout=2.0)
            if text:
                parsed = parse_prometheus_text(text)
                req_total = 0.0
                err_total = 0.0
                for labels, val in parsed.get("caddy_http_requests_total", []):
                    req_total += val
                    if str(labels.get("code", "")).startswith(("4", "5")):
                        err_total += val
                if req_total == 0.0 and "caddy_http_request_duration_seconds_count" in parsed:
                    for labels, val in parsed["caddy_http_request_duration_seconds_count"]:
                        req_total += val
                        if str(labels.get("code", "")).startswith(("4", "5")):
                            err_total += val

                d_req, _, _ = ctx.counters.update("caddy:http_requests", req_total, mono)
                d_err, _, _ = ctx.counters.update("caddy:http_errors", err_total, mono)
                if d_req is not None:
                    ctx.record_metric("http.requests", d_req, now, sum_increment=d_req)
                if d_err is not None:
                    ctx.record_metric("http.errors", d_err, now, sum_increment=d_err)
                patch["caddy"] = {"available": True, "requests_delta": d_req, "errors_delta": d_err}
            else:
                patch["caddy"] = {"available": False}

        if integ.get("docker"):
            containers = docker_unix_get_json("/containers/json?all=1")
            if isinstance(containers, list):
                summary = [
                    {
                        "name": (c.get("Names") or [""])[0].lstrip("/") or c.get("Id", "")[:12],
                        "image": c.get("Image"),
                        "state": c.get("State"),
                        "status": c.get("Status"),
                    }
                    for c in containers
                ]
                patch["docker"] = {
                    "available": True,
                    "running": sum(1 for s in summary if s["state"] == "running"),
                    "total": len(summary),
                    "containers": summary,
                }
            else:
                patch["docker"] = {"available": False}

        ctx.patch_current("proxy", patch)

    def collect_postgres_connections(self, ctx: CollectorContext) -> None:
        if not ctx.config.monitoring.integrations.get("postgresql"):
            return
        psql = ctx.tool("psql")
        if not psql:
            return
        now = time.time()
        rc, out, _ = run_readonly_cmd(
            [ctx.config.runuser_bin, "-u", "postgres", "--", psql, "-At", "-c", "SELECT count(*) FROM pg_stat_activity;"],
            timeout=4.0,
        )
        conns = int(out.strip()) if rc == 0 and out.strip().isdigit() else None
        if conns is not None:
            ctx.record_metric("postgres.connections", float(conns), now)
        ctx.patch_current("proxy", {"postgres_connections": conns, "ts": int(now)})

    def collect_postgres_size(self, ctx: CollectorContext) -> None:
        if not ctx.config.monitoring.integrations.get("postgresql"):
            return
        psql = ctx.tool("psql")
        if not psql:
            return
        now = time.time()
        rc, out, _ = run_readonly_cmd(
            [
                ctx.config.runuser_bin, "-u", "postgres", "--", psql, "-At", "-c",
                "SELECT COALESCE(SUM(pg_database_size(datname)), 0) FROM pg_database WHERE datistemplate = false;",
            ],
            timeout=5.0,
        )
        size_b = int(out.strip()) if rc == 0 and out.strip().isdigit() else None
        if size_b is not None:
            ctx.record_metric("postgres.db_bytes", float(size_b), now)
        ctx.patch_current("proxy", {"postgres_db_bytes": size_b, "ts": int(now)})


Mihomo_GROUP_TYPES = {
    "Selector", "URLTest", "Fallback", "LoadBalance", "Relay", "Direct", "Reject",
    "Pass", "Compatible", "RejectDrop", "Smart", "Failover",
}


def parse_mihomo_proxies(data: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return out
    proxies = data.get("proxies")
    if not isinstance(proxies, dict):
        return out
    for name, info in proxies.items():
        if not isinstance(info, dict):
            continue
        ptype = str(info.get("type") or "")
        if ptype in Mihomo_GROUP_TYPES:
            continue
        history = info.get("history") if isinstance(info.get("history"), list) else []
        delay_ms = None
        last_time = None
        for item in reversed(history):
            if not isinstance(item, dict):
                continue
            d = item.get("delay")
            if isinstance(d, (int, float)) and d > 0:
                delay_ms = float(d)
                last_time = item.get("time")
                break
        out.append({
            "name": str(name),
            "type": ptype,
            "alive": bool(info.get("alive", False)),
            "delay_ms": delay_ms,
            "last_tested_at": last_time,
            "source": "mihomo_api",
        })
    out.sort(key=lambda x: x["name"])
    return out


class MihomoUpstreamCollector:
    """Collect real proxy-chain delay from Mihomo's read-only controller API."""

    def collect(self, ctx: CollectorContext) -> None:
        url = ctx.config.monitoring.integrations.get("mihomo_api_url")
        if not url:
            return
        now = time.time()
        base = str(url).rstrip("/")
        text = fetch_local_text(f"{base}/proxies", timeout=2.0)
        if not text:
            ctx.patch_current("proxy", {
                "upstreams_available": False,
                "upstreams_error": "mihomo controller unreachable",
                "upstreams_source": "mihomo_api",
                "upstreams_ts": int(now),
                "ts": int(now),
            })
            return
        try:
            data = json.loads(text)
        except ValueError:
            ctx.patch_current("proxy", {
                "upstreams_available": False,
                "upstreams_error": "invalid mihomo controller JSON",
                "upstreams_source": "mihomo_api",
                "upstreams_ts": int(now),
                "ts": int(now),
            })
            return
        entries = parse_mihomo_proxies(data)
        for entry in entries:
            if entry["delay_ms"] is not None:
                ctx.record_metric(
                    "proxy.upstream_latency_ms",
                    entry["delay_ms"],
                    now,
                    labels={"proxy": entry["name"], "type": entry["type"]},
                )
        ctx.patch_current("proxy", {
            "upstreams": entries,
            "upstreams_available": True,
            "upstreams_error": None,
            "upstreams_source": "mihomo_api",
            "upstreams_ts": int(now),
            "ts": int(now),
        })
