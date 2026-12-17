"""Compact memory-bounded ring buffer for sub-minute (last 30 minutes) metrics."""

from array import array
import json
import math
import threading
from typing import Dict, List, Optional, Tuple

RETENTION_SEC = 1800  # 30 分钟高频缓冲硬边界
BYTES_PER_SLOT = 16   # int64 timestamp (8B) + float64 value (8B)
SERIES_OVERHEAD_BYTES = 256


def series_key(metric: str, labels: Optional[Dict[str, str]] = None) -> str:
    if not labels:
        return metric
    norm = json.dumps(labels, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"{metric}|{norm}"


class _SeriesRing:
    __slots__ = ("key", "metric", "labels", "capacity", "ts", "val", "head", "count", "last_access")

    def __init__(self, key: str, metric: str, labels: Dict[str, str], capacity: int):
        self.key = key
        self.metric = metric
        self.labels = dict(labels)
        self.capacity = max(16, int(capacity))
        self.ts = array("q", [0]) * self.capacity
        self.val = array("d", [math.nan]) * self.capacity
        self.head = 0
        self.count = 0
        self.last_access = 0

    def memory_bytes(self) -> int:
        return self.capacity * BYTES_PER_SLOT + SERIES_OVERHEAD_BYTES

    def append(self, timestamp: int, value: float) -> None:
        self.ts[self.head] = timestamp
        self.val[self.head] = value
        self.head = (self.head + 1) % self.capacity
        if self.count < self.capacity:
            self.count += 1
        self.last_access = timestamp

    def query(self, start_ts: int, end_ts: int) -> List[Tuple[int, float]]:
        if self.count == 0:
            return []
        result: List[Tuple[int, float]] = []
        start_idx = (self.head - self.count) % self.capacity
        for i in range(self.count):
            idx = (start_idx + i) % self.capacity
            t = self.ts[idx]
            if t < start_ts or t > end_ts:
                continue
            v = self.val[idx]
            if math.isfinite(v):
                result.append((t, v))
        return result

    def latest(self) -> Optional[Tuple[int, float]]:
        if self.count == 0:
            return None
        idx = (self.head - 1) % self.capacity
        v = self.val[idx]
        if not math.isfinite(v):
            return None
        return (self.ts[idx], v)


class MemoryRingBuffer:
    """Thread-safe compact ring buffer enforcing an actual byte-level memory budget."""

    def __init__(self, max_bytes: int = 3 * 1024 * 1024, retention_sec: int = RETENTION_SEC):
        self._max_bytes = max(64 * 1024, int(max_bytes))
        self._retention_sec = int(retention_sec)
        self._lock = threading.Lock()
        self._rings: Dict[str, _SeriesRing] = {}
        self._used_bytes = 0
        self._evicted_series = 0

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def used_bytes(self) -> int:
        with self._lock:
            return self._used_bytes

    def stats(self) -> Dict[str, int]:
        with self._lock:
            return {
                "series_count": len(self._rings),
                "used_bytes": self._used_bytes,
                "max_bytes": self._max_bytes,
                "evicted_series": self._evicted_series,
            }

    def _capacity_for_interval(self, interval_sec: float) -> int:
        step = max(1.0, float(interval_sec))
        # 按实际采样周期分配紧凑槽位，避免低频指标浪费 1800 个槽位。
        slots = int(math.ceil(self._retention_sec / step)) + 4
        return max(16, min(self._retention_sec + 4, slots))

    def _make_room(self, needed_bytes: int) -> bool:
        while self._used_bytes + needed_bytes > self._max_bytes and self._rings:
            # 淘汰最久未更新的序列，确保总内存严格不超过预算上限。
            victim_key = min(self._rings, key=lambda k: self._rings[k].last_access)
            victim = self._rings.pop(victim_key)
            self._used_bytes -= victim.memory_bytes()
            self._evicted_series += 1
        return (self._used_bytes + needed_bytes) <= self._max_bytes

    def append(
        self,
        metric: str,
        labels: Optional[Dict[str, str]],
        timestamp: int,
        value: float,
        *,
        interval_sec: float = 5.0,
    ) -> bool:
        if not math.isfinite(value):
            return False
        norm_labels = labels or {}
        key = series_key(metric, norm_labels)
        with self._lock:
            ring = self._rings.get(key)
            if ring is None:
                cap = self._capacity_for_interval(interval_sec)
                needed = cap * BYTES_PER_SLOT + SERIES_OVERHEAD_BYTES
                if needed > self._max_bytes:
                    # 单个序列超出整体预算时按预算下调容量
                    cap = max(16, (self._max_bytes - SERIES_OVERHEAD_BYTES) // BYTES_PER_SLOT)
                    needed = cap * BYTES_PER_SLOT + SERIES_OVERHEAD_BYTES
                if not self._make_room(needed):
                    return False
                ring = _SeriesRing(key, metric, norm_labels, cap)
                self._rings[key] = ring
                self._used_bytes += ring.memory_bytes()
            ring.append(int(timestamp), float(value))
            return True

    def query(
        self,
        metric: str,
        labels: Optional[Dict[str, str]],
        start_ts: int,
        end_ts: int,
    ) -> List[Tuple[int, float]]:
        key = series_key(metric, labels)
        min_allowed = max(start_ts, end_ts - self._retention_sec)
        with self._lock:
            ring = self._rings.get(key)
            if ring is None:
                return []
            return ring.query(min_allowed, end_ts)

    def query_matching(
        self,
        metrics: List[str],
        start_ts: int,
        end_ts: int,
    ) -> Dict[str, List[Tuple[int, float]]]:
        metric_set = set(metrics)
        min_allowed = max(start_ts, end_ts - self._retention_sec)
        out: Dict[str, List[Tuple[int, float]]] = {}
        with self._lock:
            for key, ring in self._rings.items():
                if ring.metric in metric_set or key in metric_set:
                    pts = ring.query(min_allowed, end_ts)
                    if pts:
                        out[key] = pts
        return out

    def list_series(self) -> List[Dict[str, object]]:
        with self._lock:
            return [
                {
                    "key": ring.key,
                    "metric": ring.metric,
                    "labels": dict(ring.labels),
                    "points": ring.count,
                    "capacity": ring.capacity,
                }
                for ring in self._rings.values()
            ]
