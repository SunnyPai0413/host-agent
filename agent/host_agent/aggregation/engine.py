"""UTC-aligned time-bucket aggregation, counter reset tracking, and single-path rollups."""

from dataclasses import dataclass
import math
import threading
from typing import Dict, Iterable, List, Optional, Tuple

from .specs import MetricSpec, get_metric_spec

TIER_SECONDS: Dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "1h": 3600,
    "1d": 86400,
}

# 严格单路径向上归档映射：每项指标仅沿其 persist_tier 唯一链路向上汇总，绝不重复聚合。
NEXT_ROLLUP_TIER: Dict[str, Optional[str]] = {
    "1m": "1h",
    "5m": "1h",
    "1h": "1d",
    "1d": None,
}

# 各精度滚动保留时长（秒）；1d 长期保留。
RETENTION_SECONDS: Dict[str, Optional[int]] = {
    "1m": 86400,          # 24 小时
    "5m": 86400,          # 24 小时
    "1h": 30 * 86400,     # 30 天
    "1d": None,           # 长期保留
}


def align_bucket(ts: float, tier: str) -> int:
    step = TIER_SECONDS[tier]
    return int(ts // step) * step


@dataclass
class BucketSample:
    series_id: int
    tier: str
    bucket_ts: int
    min_val: Optional[float]
    max_val: Optional[float]
    avg_val: Optional[float]
    sum_val: Optional[float]
    weight: float


@dataclass
class _Accumulator:
    series_id: int
    metric: str
    tier: str
    bucket_ts: int
    aggs_mask: int
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    weighted_sum: float = 0.0
    total_weight: float = 0.0
    sum_val: float = 0.0
    has_sum: bool = False
    sample_count: int = 0

    def add(
        self,
        value: Optional[float],
        *,
        weight: float,
        sum_increment: Optional[float],
        spec: MetricSpec,
    ) -> None:
        if value is not None and math.isfinite(value):
            self.sample_count += 1
            if spec.has_min():
                if self.min_val is None or value < self.min_val:
                    self.min_val = value
            if spec.has_max():
                if self.max_val is None or value > self.max_val:
                    self.max_val = value
            if spec.has_avg() and weight > 0.0 and math.isfinite(weight):
                self.weighted_sum += value * weight
                self.total_weight += weight

        if spec.has_sum() and sum_increment is not None and math.isfinite(sum_increment):
            self.sum_val += sum_increment
            self.has_sum = True
            if self.sample_count == 0 and weight > 0.0:
                self.total_weight += weight

    def finalize(self, spec: MetricSpec) -> Optional[BucketSample]:
        # 缺失数据的空桶绝不落盘补零。
        if self.sample_count == 0 and not self.has_sum:
            return None
        avg_val = None
        if spec.has_avg() and self.total_weight > 0.0:
            avg_val = self.weighted_sum / self.total_weight
        return BucketSample(
            series_id=self.series_id,
            tier=self.tier,
            bucket_ts=self.bucket_ts,
            min_val=self.min_val if spec.has_min() else None,
            max_val=self.max_val if spec.has_max() else None,
            avg_val=avg_val,
            sum_val=self.sum_val if (spec.has_sum() and self.has_sum) else None,
            weight=self.total_weight if self.total_weight > 0.0 else float(self.sample_count),
        )


def merge_buckets(
    series_id: int,
    target_tier: str,
    target_bucket_ts: int,
    sub_buckets: Iterable[BucketSample],
    spec: MetricSpec,
) -> Optional[BucketSample]:
    """Cross-resolution rollup: MIN=min, MAX=max, SUM=sum, AVG=weighted average."""
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    weighted_sum = 0.0
    total_weight = 0.0
    sum_val = 0.0
    has_sum = False
    has_any = False

    for b in sub_buckets:
        has_any = True
        if spec.has_min() and b.min_val is not None:
            if min_val is None or b.min_val < min_val:
                min_val = b.min_val
        if spec.has_max() and b.max_val is not None:
            if max_val is None or b.max_val > max_val:
                max_val = b.max_val
        if spec.has_avg() and b.avg_val is not None and b.weight > 0.0:
            weighted_sum += b.avg_val * b.weight
            total_weight += b.weight
        elif b.weight > 0.0 and not spec.has_avg():
            total_weight += b.weight
        if spec.has_sum() and b.sum_val is not None:
            sum_val += b.sum_val
            has_sum = True

    if not has_any:
        return None

    avg_val = (weighted_sum / total_weight) if (spec.has_avg() and total_weight > 0.0) else None
    return BucketSample(
        series_id=series_id,
        tier=target_tier,
        bucket_ts=target_bucket_ts,
        min_val=min_val,
        max_val=max_val,
        avg_val=avg_val,
        sum_val=sum_val if has_sum else None,
        weight=total_weight,
    )


class CounterTracker:
    """Tracks monotonic counters and detects counter resets or host reboots."""

    def __init__(self, boot_id: str = ""):
        self._lock = threading.Lock()
        self._boot_id = boot_id
        self._prev: Dict[str, Tuple[float, float]] = {}  # key -> (raw_value, mono_ts)

    def update(
        self,
        key: str,
        raw_value: float,
        mono_ts: float,
        *,
        boot_id: Optional[str] = None,
    ) -> Tuple[Optional[float], Optional[float], bool]:
        """Return (delta, dt, was_reset). On first sample or reset, delta is None."""
        with self._lock:
            reset = False
            if boot_id is not None and self._boot_id and boot_id != self._boot_id:
                self._prev.clear()
                self._boot_id = boot_id
                reset = True
            elif boot_id is not None and not self._boot_id:
                self._boot_id = boot_id

            prev = self._prev.get(key)
            self._prev[key] = (raw_value, mono_ts)
            if prev is None:
                return None, None, reset

            prev_val, prev_ts = prev
            dt = mono_ts - prev_ts
            if dt <= 0.0:
                return None, None, False
            if raw_value < prev_val:
                # 计数器回绕或服务重启重置：不产出负值也不把当前绝对值误当增量。
                return None, dt, True
            return raw_value - prev_val, dt, False


class AggregationEngine:
    """In-memory active UTC buckets with atomic flush and restart-safe rollup catchup."""

    def __init__(self, store, ring_buffer):
        self._store = store
        self._ring = ring_buffer
        self._lock = threading.Lock()
        # (series_id, tier) -> _Accumulator
        self._active: Dict[Tuple[int, str], _Accumulator] = {}

    def record(
        self,
        metric: str,
        labels: Optional[Dict[str, str]],
        ts: float,
        value: Optional[float],
        *,
        persist_tier: Optional[str],
        interval_sec: float,
        weight: Optional[float] = None,
        sum_increment: Optional[float] = None,
    ) -> None:
        """Record a single observation into RAM ring buffer and active persistence bucket."""
        spec = get_metric_spec(metric)
        norm_labels = labels or {}

        # 1. 内存环形缓冲（所有有效指标均写入最近 30 分钟高频缓冲，供实时详情与 30m 趋势查询）
        if value is not None and math.isfinite(value):
            self._ring.append(metric, norm_labels, int(ts), float(value), interval_sec=interval_sec)

        # 2. 不落盘指标（如每核 CPU、频率、风扇转速）仅留内存，绝不写 SQLite
        if persist_tier is None:
            return
        if persist_tier not in TIER_SECONDS:
            raise ValueError(f"Unsupported persist_tier: {persist_tier}")

        eff_weight = weight
        if eff_weight is None:
            eff_weight = float(interval_sec) if spec.weight_semantics == "duration_sec" else 1.0

        eff_sum = sum_increment
        if eff_sum is None and spec.has_sum() and value is not None and math.isfinite(value):
            if spec.sum_semantics == "watts_to_wh":
                eff_sum = float(value) * (float(interval_sec) / 3600.0)
            elif spec.sum_semantics == "rate_x_dt":
                eff_sum = float(value) * float(interval_sec)
            elif spec.sum_semantics in ("delta", "duration_sec"):
                eff_sum = float(value)

        series_id = self._store.ensure_series(
            metric=metric,
            labels=norm_labels,
            unit=spec.unit,
            aggs_mask=spec.aggs_mask,
            persist_tier=persist_tier,
        )
        bucket_ts = align_bucket(ts, persist_tier)
        ready_to_flush: List[BucketSample] = []

        with self._lock:
            key = (series_id, persist_tier)
            acc = self._active.get(key)
            if acc is not None and acc.bucket_ts != bucket_ts:
                if bucket_ts > acc.bucket_ts:
                    finalized = acc.finalize(spec)
                    if finalized is not None:
                        ready_to_flush.append(finalized)
                    acc = _Accumulator(
                        series_id=series_id,
                        metric=metric,
                        tier=persist_tier,
                        bucket_ts=bucket_ts,
                        aggs_mask=spec.aggs_mask,
                    )
                    self._active[key] = acc
                else:
                    # 忽略乱序迟到样本，避免破坏时间桶单调性。
                    return
            elif acc is None:
                acc = _Accumulator(
                    series_id=series_id,
                    metric=metric,
                    tier=persist_tier,
                    bucket_ts=bucket_ts,
                    aggs_mask=spec.aggs_mask,
                )
                self._active[key] = acc

            acc.add(value, weight=eff_weight, sum_increment=eff_sum, spec=spec)

        if ready_to_flush:
            self._store.enqueue_samples(ready_to_flush)

    def flush_completed(self, now_ts: float, *, force_all: bool = False) -> int:
        """Finalize completed buckets (or all active buckets on graceful shutdown) and write in batch."""
        ready: List[BucketSample] = []
        with self._lock:
            done_keys = []
            for key, acc in self._active.items():
                step = TIER_SECONDS[acc.tier]
                if force_all or (now_ts >= acc.bucket_ts + step):
                    spec = get_metric_spec(acc.metric)
                    finalized = acc.finalize(spec)
                    if finalized is not None:
                        ready.append(finalized)
                    done_keys.append(key)
            for key in done_keys:
                del self._active[key]

        if ready:
            self._store.write_samples_batch(ready)
        self._store.flush_queued_samples()
        return len(ready)

    def run_rollups_and_retention(self, now_ts: float) -> Dict[str, int]:
        """Run restart-safe single-path rollups (1m->1h, 5m->1h, 1h->1d) and prune expired rows."""
        stats = {"1m_to_1h": 0, "5m_to_1h": 0, "1h_to_1d": 0, "pruned": 0}
        current_hour = align_bucket(now_ts, "1h")
        current_day = align_bucket(now_ts, "1d")

        # 1. 仅将 persist_tier == '1m' 的序列从 1m 汇总到 1h（严格单路径，不碰 5m 序列）
        stats["1m_to_1h"] = self._rollup_range(
            src_tier="1m",
            dst_tier="1h",
            allowed_origin_tiers=("1m",),
            up_to_bucket=current_hour,
            watermark_key="rollup_1m_to_1h_ts",
        )

        # 2. 仅将 persist_tier == '5m' 的序列从 5m 汇总到 1h
        stats["5m_to_1h"] = self._rollup_range(
            src_tier="5m",
            dst_tier="1h",
            allowed_origin_tiers=("5m",),
            up_to_bucket=current_hour,
            watermark_key="rollup_5m_to_1h_ts",
        )

        # 3. 将 persist_tier in ('1m', '5m', '1h') 的序列从 1h 汇总到 1d（persist_tier=='1d' 直接落 1d，不重复归档）
        stats["1h_to_1d"] = self._rollup_range(
            src_tier="1h",
            dst_tier="1d",
            allowed_origin_tiers=("1m", "5m", "1h"),
            up_to_bucket=current_day,
            watermark_key="rollup_1h_to_1d_ts",
        )

        # 4. 仅在完成对应降采样后再清理过期高精度数据，防止重启停机导致数据未归档即被删
        pruned = 0
        for tier, retention in RETENTION_SECONDS.items():
            if retention is None:
                continue
            cutoff = int(now_ts) - retention
            # 不清理尚未归档的最新边界之内的数据
            if tier in ("1m", "5m"):
                safe_cutoff = min(cutoff, current_hour)
            elif tier == "1h":
                safe_cutoff = min(cutoff, current_day)
            else:
                safe_cutoff = cutoff
            if safe_cutoff > 0:
                pruned += self._store.prune_tier(tier, safe_cutoff)

        stats["pruned"] = pruned
        if pruned > 0:
            self._store.incremental_vacuum(64)
        return stats

    def _rollup_range(
        self,
        *,
        src_tier: str,
        dst_tier: str,
        allowed_origin_tiers: Tuple[str, ...],
        up_to_bucket: int,
        watermark_key: str,
    ) -> int:
        dst_step = TIER_SECONDS[dst_tier]
        wm_raw = self._store.get_meta(watermark_key)
        min_src_ts = self._store.min_bucket_ts(src_tier, allowed_origin_tiers)
        if min_src_ts is None:
            return 0

        if wm_raw is not None:
            start_bucket = max(int(wm_raw), align_bucket(min_src_ts, dst_tier))
        else:
            start_bucket = align_bucket(min_src_ts, dst_tier)

        if start_bucket >= up_to_bucket:
            return 0

        series_map = self._store.list_series_by_origin_tiers(allowed_origin_tiers)
        if not series_map:
            self._store.set_meta(watermark_key, str(up_to_bucket))
            return 0

        written = 0
        cursor = start_bucket
        while cursor < up_to_bucket:
            window_end = cursor + dst_step
            rows_by_series = self._store.read_tier_window(
                src_tier,
                start_ts=cursor,
                end_ts=window_end,
                series_ids=list(series_map.keys()),
            )
            batch: List[BucketSample] = []
            for sid, sub_samples in rows_by_series.items():
                metric_name = series_map[sid]["metric"]
                spec = get_metric_spec(metric_name)
                merged = merge_buckets(sid, dst_tier, cursor, sub_samples, spec)
                if merged is not None:
                    batch.append(merged)
            if batch:
                self._store.write_samples_batch(batch)
                written += len(batch)
            cursor = window_end
            self._store.set_meta(watermark_key, str(cursor))

        return written
