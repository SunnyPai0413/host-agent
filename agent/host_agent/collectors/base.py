"""Shared per-tick procfs/sysfs snapshot, rate-limited error logger, and safe read-only CLI runner."""

from dataclasses import dataclass, field
import logging
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

LOG = logging.getLogger("host_agent.monitor")


class RateLimitedLogger:
    """Suppresses repetitive collector errors to prevent journald spam."""

    def __init__(self, logger: logging.Logger = LOG, interval_sec: float = 600.0):
        self._logger = logger
        self._interval = float(interval_sec)
        self._lock = threading.Lock()
        # key -> (last_logged_mono, suppressed_count)
        self._state: Dict[str, Tuple[float, int]] = {}

    def error(self, key: str, message: str, *args: Any, now_mono: Optional[float] = None) -> bool:
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            prev = self._state.get(key)
            if prev is None:
                self._state[key] = (now, 0)
                self._logger.warning("[%s] " + message, key, *args)
                return True
            last_ts, suppressed = prev
            if now - last_ts >= self._interval:
                self._state[key] = (now, 0)
                if suppressed > 0:
                    self._logger.warning(
                        "[%s] " + message + " (suppressed %d similar errors)",
                        key,
                        *args,
                        suppressed,
                    )
                else:
                    self._logger.warning("[%s] " + message, key, *args)
                return True
            self._state[key] = (last_ts, suppressed + 1)
            return False

    def clear(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)


def read_text_safe(path: Path | str) -> Optional[str]:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def run_readonly_cmd(
    argv: Sequence[str],
    *,
    timeout: float = 5.0,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    """Execute a fixed read-only binary with strict timeout; never invokes a shell."""
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", str(exc)


class TickSnapshot:
    """Lazy per-tick cache so multiple collectors share a single read of procfs/sysfs files."""

    def __init__(
        self,
        ts: float,
        mono: float,
        *,
        proc_root: Path = Path("/proc"),
        sys_root: Path = Path("/sys"),
    ):
        self.ts = ts
        self.mono = mono
        self.proc_root = proc_root
        self.sys_root = sys_root
        self._cache: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def _cached(self, key: str, loader):
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        val = loader()
        with self._lock:
            self._cache[key] = val
        return val

    def boot_id(self) -> str:
        def _load() -> str:
            txt = read_text_safe(self.proc_root / "sys/kernel/random/boot_id")
            return txt.strip() if txt else ""
        return self._cached("boot_id", _load)

    def uptime_sec(self) -> Optional[float]:
        def _load() -> Optional[float]:
            txt = read_text_safe(self.proc_root / "uptime")
            if not txt:
                return None
            try:
                return float(txt.split()[0])
            except (ValueError, IndexError):
                return None
        return self._cached("uptime", _load)

    def proc_stat(self) -> Dict[str, List[int]]:
        def _load() -> Dict[str, List[int]]:
            txt = read_text_safe(self.proc_root / "stat")
            if not txt:
                return {}
            out: Dict[str, List[int]] = {}
            for line in txt.splitlines():
                parts = line.split()
                if not parts:
                    continue
                if parts[0].startswith("cpu"):
                    try:
                        out[parts[0]] = [int(x) for x in parts[1:]]
                    except ValueError:
                        continue
            return out
        return self._cached("proc_stat", _load)

    def proc_meminfo(self) -> Dict[str, int]:
        def _load() -> Dict[str, int]:
            txt = read_text_safe(self.proc_root / "meminfo")
            if not txt:
                return {}
            out: Dict[str, int] = {}
            for line in txt.splitlines():
                if ":" not in line:
                    continue
                k, rest = line.split(":", 1)
                parts = rest.split()
                if not parts:
                    continue
                try:
                    val = int(parts[0])
                    if len(parts) > 1 and parts[1].lower() == "kb":
                        val *= 1024
                    out[k.strip()] = val
                except ValueError:
                    continue
            return out
        return self._cached("proc_meminfo", _load)

    def proc_loadavg(self) -> Optional[Tuple[float, float, float]]:
        def _load() -> Optional[Tuple[float, float, float]]:
            txt = read_text_safe(self.proc_root / "loadavg")
            if not txt:
                return None
            parts = txt.split()
            if len(parts) < 3:
                return None
            try:
                return float(parts[0]), float(parts[1]), float(parts[2])
            except ValueError:
                return None
        return self._cached("proc_loadavg", _load)

    def proc_psi(self) -> Dict[str, Optional[float]]:
        def _load() -> Dict[str, Optional[float]]:
            out: Dict[str, Optional[float]] = {}
            for res in ("cpu", "memory", "io"):
                txt = read_text_safe(self.proc_root / "pressure" / res)
                val = None
                if txt:
                    for line in txt.splitlines():
                        if line.startswith("some "):
                            for token in line.split():
                                if token.startswith("avg10="):
                                    try:
                                        val = float(token.split("=", 1)[1])
                                    except ValueError:
                                        pass
                                    break
                out[res] = val
            return out
        return self._cached("proc_psi", _load)

    def proc_net_dev(self) -> Dict[str, Dict[str, int]]:
        def _load() -> Dict[str, Dict[str, int]]:
            txt = read_text_safe(self.proc_root / "net/dev")
            if not txt:
                return {}
            out: Dict[str, Dict[str, int]] = {}
            for line in txt.splitlines()[2:]:
                if ":" not in line:
                    continue
                iface, rest = line.split(":", 1)
                iface = iface.strip()
                cols = rest.split()
                if len(cols) < 16:
                    continue
                try:
                    out[iface] = {
                        "rx_bytes": int(cols[0]),
                        "rx_packets": int(cols[1]),
                        "rx_errs": int(cols[2]),
                        "rx_drop": int(cols[3]),
                        "tx_bytes": int(cols[8]),
                        "tx_packets": int(cols[9]),
                        "tx_errs": int(cols[10]),
                        "tx_drop": int(cols[11]),
                    }
                except ValueError:
                    continue
            return out
        return self._cached("proc_net_dev", _load)

    def proc_diskstats(self) -> Dict[str, Dict[str, int]]:
        """Parse /proc/diskstats with exact kernel field semantics."""
        def _load() -> Dict[str, Dict[str, int]]:
            txt = read_text_safe(self.proc_root / "diskstats")
            if not txt:
                return {}
            out: Dict[str, Dict[str, int]] = {}
            for line in txt.splitlines():
                cols = line.split()
                if len(cols) < 14:
                    continue
                dev = cols[2]
                try:
                    entry = {
                        "major": int(cols[0]),
                        "minor": int(cols[1]),
                        "rd_ios": int(cols[3]),
                        "rd_merges": int(cols[4]),
                        "rd_sectors": int(cols[5]),
                        "rd_ticks": int(cols[6]),
                        "wr_ios": int(cols[7]),
                        "wr_merges": int(cols[8]),
                        "wr_sectors": int(cols[9]),
                        "wr_ticks": int(cols[10]),
                        "ios_pgr": int(cols[11]),
                        "tot_ticks": int(cols[12]),
                        "rq_ticks": int(cols[13]),
                        "dc_ios": int(cols[14]) if len(cols) >= 18 else 0,
                        "dc_ticks": int(cols[17]) if len(cols) >= 18 else 0,
                        "fl_ios": int(cols[18]) if len(cols) >= 20 else 0,
                        "fl_ticks": int(cols[19]) if len(cols) >= 20 else 0,
                    }
                    out[dev] = entry
                except ValueError:
                    continue
            return out
        return self._cached("proc_diskstats", _load)

    def physical_block_devices(self) -> List[str]:
        """Identify whole physical block devices (exclude partitions, loop, ram, zram, dm, sr)."""
        def _load() -> List[str]:
            block_dir = self.sys_root / "block"
            if not block_dir.is_dir():
                return []
            devs: List[str] = []
            for p in sorted(block_dir.iterdir()):
                name = p.name
                if name.startswith(("loop", "ram", "zram", "dm-", "md", "sr", "fd", "zd")):
                    continue
                # 排除无介质块设备
                size_txt = read_text_safe(p / "size")
                if size_txt is not None:
                    try:
                        if int(size_txt.strip()) == 0:
                            continue
                    except ValueError:
                        pass
                devs.append(name)
            return devs
        return self._cached("physical_block_devices", _load)

    def default_route_interfaces(self) -> List[str]:
        """Detect non-tailscale/non-loopback default route egress interfaces via /proc/net/route."""
        def _load() -> List[str]:
            ifaces: List[str] = []
            txt = read_text_safe(self.proc_root / "net/route")
            if txt:
                for line in txt.splitlines()[1:]:
                    cols = line.split()
                    if len(cols) >= 3 and cols[1] == "00000000":
                        iface = cols[0]
                        if iface != "lo" and not iface.startswith(("tailscale", "docker", "br-", "veth", "virbr")):
                            if iface not in ifaces:
                                ifaces.append(iface)
            txt6 = read_text_safe(self.proc_root / "net/ipv6_route")
            if txt6:
                for line in txt6.splitlines():
                    cols = line.split()
                    if len(cols) >= 10 and cols[0] == "0" * 32 and cols[1] == "00":
                        iface = cols[9]
                        if iface != "lo" and not iface.startswith(("tailscale", "docker", "br-", "veth", "virbr")):
                            if iface not in ifaces:
                                ifaces.append(iface)
            return ifaces
        return self._cached("default_route_interfaces", _load)


@dataclass
class CollectorContext:
    config: Any
    counters: Any
    aggregator: Any
    store: Any
    logger: RateLimitedLogger
    current_lock: threading.Lock = field(default_factory=threading.Lock)
    current: Dict[str, Any] = field(default_factory=dict)

    def metric_cfg(self, metric_name: str) -> Optional[Dict[str, Any]]:
        metrics = self.config.monitoring.metrics
        return metrics.get(metric_name)

    def is_metric_enabled(self, metric_name: str) -> bool:
        return metric_name in self.config.monitoring.metrics

    def record_metric(
        self,
        metric: str,
        value: Optional[float],
        ts: float,
        *,
        labels: Optional[Dict[str, str]] = None,
        weight: Optional[float] = None,
        sum_increment: Optional[float] = None,
    ) -> None:
        mcfg = self.metric_cfg(metric)
        if mcfg is None:
            return
        self.aggregator.record(
            metric,
            labels,
            ts,
            value,
            persist_tier=mcfg.get("persist_tier"),
            interval_sec=float(mcfg.get("interval_sec", 5)),
            weight=weight,
            sum_increment=sum_increment,
        )

    def update_current(self, section: str, data: Dict[str, Any]) -> None:
        with self.current_lock:
            self.current[section] = data

    def patch_current(self, section: str, patch: Dict[str, Any]) -> None:
        with self.current_lock:
            cur = self.current.setdefault(section, {})
            cur.update(patch)

    def snapshot_current(self) -> Dict[str, Any]:
        with self.current_lock:
            return {k: v for k, v in self.current.items()}

    def tool(self, name: str) -> Optional[str]:
        return self.config.monitoring.tool_paths.get(name)
