"""Generic systemd service/timer status, optional NixOS deployment state, and optional ACME certificates."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional

from .base import CollectorContext, read_text_safe, run_readonly_cmd

DEFAULT_WATCHED_UNITS = ("host-agent.service",)


def _parse_systemctl_show_blocks(stdout: str) -> List[Dict[str, str]]:
    blocks: List[Dict[str, str]] = []
    current: Dict[str, str] = {}
    for line in stdout.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            current[k] = v
    if current:
        blocks.append(current)
    return blocks


def read_unit_cgroup_resources(cgroup_rel: str) -> Dict[str, Optional[int]]:
    """On-demand read of cgroup v2 CPU/memory/IO usage for a systemd unit."""
    if not cgroup_rel or not cgroup_rel.startswith("/"):
        return {"memory_bytes": None, "cpu_usage_usec": None, "io_rbytes": None, "io_wbytes": None}
    base = Path("/sys/fs/cgroup") / cgroup_rel.lstrip("/")
    mem = None
    mem_txt = read_text_safe(base / "memory.current")
    if mem_txt and mem_txt.strip().isdigit():
        mem = int(mem_txt.strip())

    cpu_usec = None
    cpu_txt = read_text_safe(base / "cpu.stat")
    if cpu_txt:
        for line in cpu_txt.splitlines():
            if line.startswith("usage_usec "):
                try:
                    cpu_usec = int(line.split()[1])
                except ValueError:
                    pass
                break

    rbytes = None
    wbytes = None
    io_txt = read_text_safe(base / "io.stat")
    if io_txt:
        rtot = 0
        wtot = 0
        any_io = False
        for line in io_txt.splitlines():
            for token in line.split()[1:]:
                if token.startswith("rbytes="):
                    try:
                        rtot += int(token.split("=", 1)[1])
                        any_io = True
                    except ValueError:
                        pass
                elif token.startswith("wbytes="):
                    try:
                        wtot += int(token.split("=", 1)[1])
                        any_io = True
                    except ValueError:
                        pass
        if any_io:
            rbytes, wbytes = rtot, wtot

    return {
        "memory_bytes": mem,
        "cpu_usage_usec": cpu_usec,
        "io_rbytes": rbytes,
        "io_wbytes": wbytes,
    }


def collect_deployment_state(
    state_dir: Path,
    profile_link: Path = Path("/nix/var/nix/profiles/system"),
    current_system: Path = Path("/run/current-system"),
    booted_system: Path = Path("/run/booted-system"),
) -> Dict[str, Any]:
    """Read optional NixOS generation and deployment transaction state without modifying anything."""
    generation: Optional[int] = None
    if profile_link.is_symlink():
        target = str(profile_link.readlink())
        m = re.search(r"system-(\d+)-link", target)
        if m:
            generation = int(m.group(1))

    cur_path = str(current_system.resolve()) if current_system.exists() else None
    boot_path = str(booted_system.resolve()) if booted_system.exists() else None

    pending: Optional[Dict[str, Any]] = None
    pending_file = state_dir / "pending.json"
    if pending_file.is_file():
        try:
            pending = json.loads(pending_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pending = {"phase": "unreadable"}

    latest_tx: Optional[Dict[str, Any]] = None
    blocked_count = 0
    tx_dir = state_dir / "transactions"
    if tx_dir.is_dir():
        results = []
        try:
            for item in tx_dir.iterdir():
                if not item.is_dir():
                    continue
                if (item / "blocked").exists():
                    blocked_count += 1
                res_file = item / "result.json"
                if res_file.is_file():
                    try:
                        results.append((res_file.stat().st_mtime, res_file))
                    except OSError:
                        pass
            if results:
                results.sort(key=lambda x: x[0], reverse=True)
                latest_tx = json.loads(results[0][1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    status = "idle"
    if pending and pending.get("phase"):
        phase = str(pending["phase"])
        if phase == "rollback-failed":
            status = "error"
        elif phase in ("rolling-back", "boot-rolling-back", "boot-verifying", "boot-persisting"):
            status = "in_progress"
        elif phase in ("armed", "persisting", "boot-staging", "boot-armed"):
            status = "error"
        elif phase == "committed":
            status = "ok"
    elif latest_tx:
        lphase = str(latest_tx.get("phase", ""))
        if lphase == "rollback-failed":
            status = "error"
        elif lphase == "rolled-back" or blocked_count > 0:
            status = "warn"
        elif lphase == "committed":
            status = "ok"

    return {
        "generation": generation,
        "current_system": cur_path,
        "booted_system": boot_path,
        "reboot_pending": bool(cur_path and boot_path and cur_path != boot_path),
        "status": status,
        "pending_phase": pending.get("phase") if pending else None,
        "pending_target": pending.get("target") if pending else None,
        "latest_phase": latest_tx.get("phase") if latest_tx else None,
        "latest_target": latest_tx.get("target") if latest_tx else None,
        "blocked_count": blocked_count,
    }


def collect_acme_certs(
    acme_dir: Path,
    openssl_bin: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Inspect local ACME certificates for expiry and SHA-256 fingerprint."""
    if not acme_dir.is_dir():
        return []
    openssl = openssl_bin or "openssl"
    certs: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for entry in sorted(acme_dir.iterdir()):
        cert_file = entry / "fullchain.pem"
        if not entry.is_dir() or not cert_file.is_file():
            continue
        rc, out, _ = run_readonly_cmd(
            [openssl, "x509", "-in", str(cert_file), "-noout", "-enddate", "-fingerprint", "-sha256", "-subject"],
            timeout=3.0,
        )
        if rc != 0:
            certs.append({"domain": entry.name, "status": "unreadable"})
            continue
        not_after_iso = None
        days_remaining = None
        fingerprint = None
        for line in out.splitlines():
            if line.startswith("notAfter="):
                raw_dt = line.split("=", 1)[1].strip()
                try:
                    dt = datetime.strptime(raw_dt, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                    not_after_iso = dt.isoformat()
                    days_remaining = round((dt - now).total_seconds() / 86400.0, 2)
                except ValueError:
                    not_after_iso = raw_dt
            elif "Fingerprint=" in line:
                fingerprint = line.split("=", 1)[1].strip()
        certs.append({
            "domain": entry.name,
            "status": "ok" if (days_remaining is None or days_remaining > 14) else "expiring",
            "not_after": not_after_iso,
            "days_remaining": days_remaining,
            "fingerprint": fingerprint,
        })
    return certs


class ServiceStatusCollector:
    """Monitors systemd units, timers, optional deployment state, and optional ACME certs."""

    def __init__(self):
        self._last_units: Dict[str, Tuple[str, str, str, int]] = {}
        self._last_deploy_sig: Optional[Tuple[Any, ...]] = None
        self._last_acme_fps: Dict[str, Optional[str]] = {}

    def collect_systemd(self, ctx: CollectorContext, *, interval_sec: float = 30.0) -> Dict[str, Any]:
        systemctl = ctx.tool("systemctl") or "systemctl"
        units_to_watch = list(DEFAULT_WATCHED_UNITS)
        for extra in ctx.config.monitoring.watched_units:
            if extra not in units_to_watch:
                units_to_watch.append(extra)

        rc_fail, out_fail, _ = run_readonly_cmd(
            [systemctl, "list-units", "--state=failed", "--no-legend", "--plain", "--no-pager"],
            timeout=4.0,
        )
        failed_dynamic: List[str] = []
        if rc_fail == 0:
            for line in out_fail.splitlines():
                parts = line.split()
                if parts:
                    u = parts[0]
                    failed_dynamic.append(u)
                    if u not in units_to_watch:
                        units_to_watch.append(u)

        props = [
            "Id", "LoadState", "ActiveState", "SubState", "Result",
            "NRestarts", "ExecMainStatus", "ExecMainStartTimestamp", "ControlGroup",
        ]
        cmd = [systemctl, "show", "--no-pager", "--timestamp=unix"]
        for p in props:
            cmd.extend(["-p", p])
        cmd.extend(units_to_watch)

        rc, out, err = run_readonly_cmd(cmd, timeout=5.0)
        if rc != 0:
            ctx.logger.error("systemd_show", "systemctl show failed: %s", err.strip()[:160])
            return {"available": False, "units": [], "timers": [], "ok_count": 0, "failed_count": 0}

        now = time.time()
        units: List[Dict[str, Any]] = []
        ok_count = 0
        failed_count = 0

        for blk in _parse_systemctl_show_blocks(out):
            if blk.get("LoadState") != "loaded":
                continue
            uid = blk.get("Id", "")
            active = blk.get("ActiveState", "")
            sub = blk.get("SubState", "")
            result = blk.get("Result", "")
            try:
                restarts = int(blk.get("NRestarts", "0"))
            except ValueError:
                restarts = 0
            try:
                exit_code = int(blk.get("ExecMainStatus", "0"))
            except ValueError:
                exit_code = 0

            is_failed = active == "failed" or (result not in ("", "success") and active != "active")
            if is_failed:
                failed_count += 1
            else:
                ok_count += 1

            lbl = {"unit": uid}
            if is_failed:
                ctx.record_metric("service.down_sec", interval_sec, now, labels=lbl, sum_increment=interval_sec)
            else:
                ctx.record_metric("service.up_sec", interval_sec, now, labels=lbl, sum_increment=interval_sec)

            sig = (active, sub, result, restarts)
            prev = self._last_units.get(uid)
            if prev is not None and prev != sig:
                prev_restarts = prev[3]
                if restarts > prev_restarts:
                    delta_r = float(restarts - prev_restarts)
                    ctx.record_metric("service.restarts", delta_r, now, labels=lbl, sum_increment=delta_r)
                sev = "error" if is_failed else ("warn" if restarts > prev_restarts else "info")
                ctx.store.record_event(
                    category="systemd",
                    severity=sev,
                    source=uid,
                    event_type="state_change",
                    message=f"{uid}: {prev[0]}/{prev[1]} -> {active}/{sub} (result={result}, restarts={restarts})",
                    details={
                        "prev_active": prev[0],
                        "prev_sub": prev[1],
                        "active": active,
                        "sub": sub,
                        "result": result,
                        "restarts": restarts,
                        "exit_code": exit_code,
                    },
                    ts=int(now),
                )
            self._last_units[uid] = sig

            units.append({
                "unit": uid,
                "active_state": active,
                "sub_state": sub,
                "result": result,
                "restarts": restarts,
                "exit_code": exit_code,
                "start_ts": blk.get("ExecMainStartTimestamp"),
                "cgroup": blk.get("ControlGroup", ""),
                "healthy": not is_failed,
            })

        timers: List[Dict[str, Any]] = []
        rc_t, out_t, _ = run_readonly_cmd(
            [systemctl, "list-timers", "--all", "--output=json", "--no-pager"],
            timeout=4.0,
        )
        if rc_t == 0 and out_t.strip():
            try:
                for t in json.loads(out_t):
                    if isinstance(t, dict):
                        timers.append({
                            "unit": t.get("unit"),
                            "activates": t.get("activates"),
                            "next_usec": t.get("next"),
                            "last_usec": t.get("last"),
                        })
            except ValueError:
                pass

        payload = {
            "available": True,
            "units": units,
            "timers": timers,
            "ok_count": ok_count,
            "failed_count": failed_count,
            "failed_units": sorted(set(failed_dynamic)),
            "ts": int(now),
        }
        ctx.update_current("systemd", payload)
        return payload

    def collect_deployment(self, ctx: CollectorContext) -> Optional[Dict[str, Any]]:
        dep_cfg = ctx.config.monitoring.integrations.get("nixos_deploy") or {}
        if not dep_cfg.get("enable"):
            return None
        state_dir = Path(dep_cfg.get("state_dir", "/var/lib/nixos-deploy"))
        profile_link = Path(dep_cfg.get("profile_link", "/nix/var/nix/profiles/system"))
        data = collect_deployment_state(state_dir=state_dir, profile_link=profile_link)
        sig = (
            data.get("generation"),
            data.get("status"),
            data.get("pending_phase"),
            data.get("latest_phase"),
            data.get("latest_target"),
            data.get("blocked_count"),
        )
        if self._last_deploy_sig is not None and self._last_deploy_sig != sig:
            sev = "error" if data["status"] == "error" else ("warn" if data["status"] == "warn" else "info")
            ctx.store.record_event(
                category="deployment",
                severity=sev,
                source="nixos-deploy",
                event_type="deployment_change",
                message=f"Deployment gen={data.get('generation')} status={data.get('status')} latest={data.get('latest_phase')}",
                details=data,
            )
        self._last_deploy_sig = sig
        data["ts"] = int(time.time())
        ctx.update_current("deployment", data)
        return data

    def collect_acme(self, ctx: CollectorContext) -> Optional[List[Dict[str, Any]]]:
        acme_dir_raw = ctx.config.monitoring.integrations.get("acme_dir")
        if not acme_dir_raw:
            return None
        certs = collect_acme_certs(Path(acme_dir_raw), openssl_bin=ctx.tool("openssl"))
        for c in certs:
            dom = c["domain"]
            fp = c.get("fingerprint")
            prev = self._last_acme_fps.get(dom)
            if prev is not None and fp and prev != fp:
                ctx.store.record_event(
                    category="acme",
                    severity="info",
                    source=dom,
                    event_type="cert_renewed",
                    message=f"ACME certificate renewed: {dom} ({c.get('days_remaining')} days remaining)",
                    details=c,
                )
            elif c.get("days_remaining") is not None and c["days_remaining"] <= 14:
                ctx.store.record_event(
                    category="acme",
                    severity="warn",
                    source=dom,
                    event_type="cert_expiring",
                    message=f"ACME certificate expiring soon: {dom} ({c.get('days_remaining')} days remaining)",
                    details=c,
                )
            self._last_acme_fps[dom] = fp
        ctx.update_current("acme", {"certs": certs, "ts": int(time.time())})
        return certs
