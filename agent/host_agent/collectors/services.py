"""Generic systemd service/timer status, optional NixOS deployment state, and optional ACME certificates."""

from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional

from .base import CollectorContext, read_text_safe, run_readonly_cmd

DEFAULT_WATCHED_UNITS = ("host-agent.service",)


def _decode_proc_addr(hex_addr: str, family: str) -> Optional[str]:
    try:
        addr_hex, port_hex = hex_addr.split(":")
        port = int(port_hex, 16)
    except (ValueError, AttributeError):
        return None
    try:
        raw = bytes.fromhex(addr_hex)
        if family == "inet" and len(raw) == 4:
            ip = ipaddress.IPv4Address(raw[::-1])
        elif family == "inet6" and len(raw) == 16:
            ip = ipaddress.IPv6Address(b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4)))
        else:
            return None
    except ValueError:
        return None
    return f"{ip}:{port}"


def _unit_from_cgroup(pid: str, proc_root: Path) -> Optional[str]:
    txt = read_text_safe(proc_root / pid / "cgroup") or ""
    for line in txt.splitlines():
        if ":" not in line:
            continue
        path = line.split(":", 2)[-1]
        parts = [p for p in path.split("/") if p]
        for part in reversed(parts):
            if part.endswith(".service"):
                return part
    return None


def _process_socket_owners(proc_root: Path = Path("/proc")) -> Dict[str, Dict[str, Any]]:
    owners: Dict[str, Dict[str, Any]] = {}
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return owners
    for p in entries:
        if not p.name.isdigit():
            continue
        fd_dir = p / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        comm = (read_text_safe(p / "comm") or "").strip() or None
        cmdline_raw = read_text_safe(p / "cmdline") or ""
        cmdline = " ".join(part for part in cmdline_raw.split("\x00") if part).strip() or comm
        unit = None
        unit_loaded = False
        for fd in fds:
            try:
                target = str(fd.readlink())
            except OSError:
                continue
            if not target.startswith("socket:[") or not target.endswith("]"):
                continue
            inode = target[len("socket:["):-1]
            if inode in owners:
                continue
            if not unit_loaded:
                unit = _unit_from_cgroup(p.name, proc_root)
                unit_loaded = True
            owners[inode] = {
                "pid": int(p.name),
                "process": comm,
                "cmdline": cmdline,
                "unit": unit,
            }
    return owners


def collect_listening_sockets(proc_root: Path = Path("/proc")) -> List[Dict[str, Any]]:
    """Read listening TCP/UDP sockets from procfs and associate them with systemd units."""
    sockets: List[Dict[str, Any]] = []
    owners = _process_socket_owners(proc_root)
    files = [
        ("tcp", "inet", {"0A"}),
        ("tcp6", "inet6", {"0A"}),
        ("udp", "inet", {"07", "0A"}),
        ("udp6", "inet6", {"07", "0A"}),
    ]
    for fname, family, states in files:
        txt = read_text_safe(proc_root / "net" / fname)
        if not txt:
            continue
        for line in txt.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 10:
                continue
            local = cols[1]
            state = cols[3]
            if state not in states:
                continue
            try:
                port = int(local.rsplit(":", 1)[1], 16)
            except (ValueError, IndexError):
                continue
            addr = _decode_proc_addr(local, family)
            if addr is None:
                continue
            inode = cols[9]
            owner = owners.get(inode) or {}
            sockets.append({
                "protocol": fname,
                "address": addr.rsplit(":", 1)[0],
                "port": port,
                "inode": inode,
                "pid": owner.get("pid"),
                "process": owner.get("process"),
                "cmdline": owner.get("cmdline"),
                "unit": owner.get("unit"),
            })
    sockets.sort(key=lambda s: (s.get("port") or 0, s.get("protocol") or "", s.get("address") or ""))
    return sockets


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


def _read_json_dict(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_git_ref(repo_dir: Optional[Path], ref_name: str) -> Optional[str]:
    if repo_dir is None:
        return None
    git_dir = repo_dir / ".git"
    if not git_dir.is_dir():
        return None
    loose = git_dir / "refs" / ref_name
    try:
        if loose.is_file():
            val = loose.read_text(encoding="utf-8").strip()
            if val:
                return val
    except OSError:
        pass
    try:
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.split()
                if len(parts) == 2 and parts[1] == f"refs/{ref_name}":
                    return parts[0]
    except OSError:
        pass
    return None


def collect_deployment_state(
    state_dir: Path,
    profile_link: Path = Path("/nix/var/nix/profiles/system"),
    current_system: Path = Path("/run/current-system"),
    booted_system: Path = Path("/run/booted-system"),
    repo_dir: Optional[Path] = None,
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
    latest_tx_file: Optional[Path] = None
    blocked_count = 0
    tx_records: List[Tuple[float, Path, Dict[str, Any]]] = []
    tx_dir = state_dir / "transactions"
    if tx_dir.is_dir():
        try:
            for item in tx_dir.iterdir():
                if not item.is_dir():
                    continue
                if (item / "blocked").exists():
                    blocked_count += 1
                res_file = item / "result.json"
                if res_file.is_file():
                    doc = _read_json_dict(res_file)
                    if doc is not None:
                        try:
                            mtime = res_file.stat().st_mtime
                        except OSError:
                            mtime = 0.0
                        tx_records.append((mtime, res_file, doc))
            tx_records.sort(key=lambda x: x[0], reverse=True)
            if tx_records:
                latest_tx_file = tx_records[0][1]
                latest_tx = tx_records[0][2]
        except OSError:
            pass
    last_good_raw = _read_json_dict(state_dir / "last-good.json")
    last_good: Dict[str, Any] = last_good_raw or {}
    pending_doc = _read_json_dict(state_dir / "pending.json") or {}
    git_ref = _read_git_ref(repo_dir, "nixos-deploy/last-successful")

    def valid_sha(value: Any) -> Optional[str]:
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value):
            return value
        return None

    default_path = str(profile_link.resolve()) if profile_link.exists() else None
    # Map store paths from actual deployment metadata to the commit that produced them.
    path_commit: Dict[str, Tuple[str, str]] = {}

    def source_priority(source: str) -> int:
        if "committed" in source:
            return 3
        if source.startswith(("transaction", "pending")):
            return 2
        return 1

    def add_mapping(store_path: Any, commit_sha: Any, source: str) -> None:
        sha = valid_sha(commit_sha)
        if not isinstance(store_path, str) or not store_path or not sha:
            return
        norm = str(Path(store_path))
        prev = path_commit.get(norm)
        priority = source_priority(source)
        if prev is None or priority > source_priority(prev[1]):
            path_commit[norm] = (sha, source)

    all_records = [(doc, f"transaction-{doc.get('phase') or 'unknown'}") for _, _, doc in tx_records]
    if pending_doc:
        all_records.append((pending_doc, f"pending-{pending_doc.get('phase') or 'unknown'}"))
    for doc, label in all_records:
        target = valid_sha(doc.get("target"))
        candidate = doc.get("candidate")
        if candidate and target:
            add_mapping(candidate, target, label if doc.get("phase") == "committed" else f"{label}-candidate")
        last_success = valid_sha(doc.get("lastSuccessful"))
        if last_success:
            for key in ("previous", "previousDefault", "previousBooted"):
                if doc.get(key):
                    add_mapping(doc.get(key), last_success, "transaction-previous")
    last_good_revision = valid_sha(last_good.get("revision"))
    if last_good.get("storePath") and last_good_revision:
        add_mapping(last_good.get("storePath"), last_good_revision, "last-good")

    commit = None
    commit_source = None
    commit_verified = False
    if cur_path and cur_path in path_commit:
        commit, commit_source = path_commit[cur_path]
        commit_verified = True

    latest_committed_target = None
    for _, _, doc in tx_records:
        if doc.get("phase") == "committed" and valid_sha(doc.get("target")):
            latest_committed_target = valid_sha(doc.get("target"))
            break
    if pending_doc.get("phase") == "committed" and valid_sha(pending_doc.get("target")):
        latest_committed_target = valid_sha(pending_doc.get("target"))
    git_ref_commit = valid_sha(git_ref)
    last_successful_commit = git_ref_commit or latest_committed_target or last_good_revision
    last_good_commit = last_good_revision
    sync_phase = pending_doc.get("phase") if pending_doc else (latest_tx.get("phase") if isinstance(latest_tx, dict) else None)
    sync_mode = pending_doc.get("mode") if pending_doc else (latest_tx.get("mode") if isinstance(latest_tx, dict) else None)
    rollback_attempt = pending_doc.get("rollbackAttempt")
    if rollback_attempt is None and isinstance(latest_tx, dict):
        rollback_attempt = latest_tx.get("rollbackAttempt")
    result_mtime = None
    if latest_tx_file is not None:
        try:
            result_mtime = int(latest_tx_file.stat().st_mtime)
        except OSError:
            result_mtime = None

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
        "default_system": default_path,
        "reboot_pending": bool(cur_path and boot_path and cur_path != boot_path),
        "status": status,
        "pending_phase": pending.get("phase") if pending else None,
        "pending_target": pending.get("target") if pending else None,
        "latest_phase": latest_tx.get("phase") if latest_tx else None,
        "latest_target": latest_tx.get("target") if latest_tx else None,
        "blocked_count": blocked_count,
        "commit": commit,
        "commit_source": commit_source,
        "commit_verified": commit_verified,
        "git_ref_commit": git_ref_commit,
        "last_successful_commit": last_successful_commit,
        "last_good_commit": last_good_commit,
        "sync_phase": sync_phase,
        "sync_mode": sync_mode,
        "rollback_attempt": rollback_attempt,
        "last_good": last_good or None,
        "result_updated_at": result_mtime,
        "pending_mode": pending_doc.get("mode") if pending_doc else None,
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
        self._last_failed: Dict[str, bool] = {}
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
            prev_failed = self._last_failed.get(uid)
            self._last_failed[uid] = is_failed
            if prev is not None and prev != sig:
                prev_restarts = prev[3]
                if restarts > prev_restarts:
                    delta_r = float(restarts - prev_restarts)
                    ctx.record_metric("service.restarts", delta_r, now, labels=lbl, sum_increment=delta_r)
                if prev_failed is not None and prev_failed != is_failed:
                    ev_type = "service_failed" if is_failed else "service_recovered"
                    sev = "error" if is_failed else "info"
                elif is_failed:
                    ev_type = "service_state_change"
                    sev = "error"
                elif restarts > prev_restarts:
                    ev_type = "service_restarted"
                    sev = "warn"
                else:
                    ev_type = "service_state_change"
                    sev = "info"
                ctx.store.record_event(
                    category="systemd",
                    severity=sev,
                    source=uid,
                    event_type=ev_type,
                    message=f"{uid}: {prev[0]}/{prev[1]} -> {active}/{sub} (result={result}, restarts={restarts})",
                    details={
                        "prev_active": prev[0],
                        "prev_sub": prev[1],
                        "active": active,
                        "sub": sub,
                        "result": result,
                        "restarts": restarts,
                        "exit_code": exit_code,
                        "healthy": not is_failed,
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

        sockets = collect_listening_sockets()
        sockets_by_unit: Dict[str, List[int]] = {}
        for sock in sockets:
            unit = sock.get("unit")
            if unit and sock.get("port") is not None:
                ports = sockets_by_unit.setdefault(unit, [])
                if sock["port"] not in ports:
                    ports.append(sock["port"])
        for unit in units:
            unit["listen_ports"] = sorted(sockets_by_unit.get(unit["unit"], []))

        payload = {
            "available": True,
            "units": units,
            "timers": timers,
            "ok_count": ok_count,
            "failed_count": failed_count,
            "failed_units": sorted(set(failed_dynamic)),
            "listening_sockets": sockets,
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
        repo_dir_raw = dep_cfg.get("repo_dir") or "/root/homelab-infra"
        data = collect_deployment_state(
            state_dir=state_dir,
            profile_link=profile_link,
            repo_dir=Path(repo_dir_raw),
        )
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
