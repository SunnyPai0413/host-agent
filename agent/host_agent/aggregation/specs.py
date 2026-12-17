"""Declarative metric specification registry aligned with Section 9 aggregation rules."""

from dataclasses import dataclass
from typing import Dict, Optional

AGG_MIN = 1
AGG_MAX = 2
AGG_AVG = 4
AGG_SUM = 8

ALL_AGGS = AGG_MIN | AGG_MAX | AGG_AVG | AGG_SUM


@dataclass(frozen=True)
class MetricSpec:
    name: str
    unit: str
    aggs_mask: int
    # sum_semantics: "none" | "delta" | "rate_x_dt" | "watts_to_wh" | "duration_sec"
    sum_semantics: str = "none"
    # weight_semantics: "duration_sec" | "count" | "custom"
    weight_semantics: str = "duration_sec"
    default_persist_tier: Optional[str] = "1m"

    def has_min(self) -> bool:
        return bool(self.aggs_mask & AGG_MIN)

    def has_max(self) -> bool:
        return bool(self.aggs_mask & AGG_MAX)

    def has_avg(self) -> bool:
        return bool(self.aggs_mask & AGG_AVG)

    def has_sum(self) -> bool:
        return bool(self.aggs_mask & AGG_SUM)

    def agg_names(self) -> list[str]:
        names = []
        if self.has_min():
            names.append("min")
        if self.has_max():
            names.append("max")
        if self.has_avg():
            names.append("avg")
        if self.has_sum():
            names.append("sum")
        return names


def _spec(
    name: str,
    unit: str,
    mask: int,
    *,
    sum_semantics: str = "none",
    weight_semantics: str = "duration_sec",
    tier: Optional[str] = "1m",
) -> MetricSpec:
    return MetricSpec(
        name=name,
        unit=unit,
        aggs_mask=mask,
        sum_semantics=sum_semantics,
        weight_semantics=weight_semantics,
        default_persist_tier=tier,
    )


_SPECS_LIST = [
    # CPU / GPU 利用率: MAX, AVG
    _spec("cpu.total_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("cpu.core_pct", "pct", AGG_MAX | AGG_AVG, tier=None),
    _spec("cpu.steal_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("cpu.softirq_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("gpu.util_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("nix.build_cpu_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    # 频率 / 风扇（不落盘）: MAX, AVG
    _spec("cpu.freq_mhz", "mhz", AGG_MAX | AGG_AVG, tier=None),
    _spec("gpu.freq_mhz", "mhz", AGG_MAX | AGG_AVG, tier=None),
    _spec("fan.rpm", "rpm", AGG_MIN | AGG_MAX | AGG_AVG, tier=None),
    # 内存 / 显存 / Swap / ARC: MAX, AVG
    _spec("mem.used_bytes", "bytes", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("mem.used_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("swap.used_bytes", "bytes", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("gpu.vram_used_bytes", "bytes", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("nix.build_mem_bytes", "bytes", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("zfs.arc_bytes", "bytes", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("zfs.arc_hit_pct", "pct", AGG_MIN | AGG_MAX | AGG_AVG, tier="5m"),
    # 系统负载 / PSI: MAX, AVG
    _spec("system.load1", "load", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("system.load5", "load", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("system.load15", "load", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("psi.cpu_some_pct", "pct", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("psi.mem_some_pct", "pct", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("psi.io_some_pct", "pct", AGG_MAX | AGG_AVG, tier="5m"),
    # 温度: MIN, MAX, AVG
    _spec("temp.cpu_c", "c", AGG_MIN | AGG_MAX | AGG_AVG, tier="5m"),
    _spec("temp.gpu_c", "c", AGG_MIN | AGG_MAX | AGG_AVG, tier="5m"),
    _spec("disk.temp_c", "c", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    _spec("sfp.temp_c", "c", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    # 网络吞吐 (B/s -> SUM 为实际传输字节数): MAX, AVG, SUM
    _spec("net.total_rx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.total_tx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.iface_rx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.iface_tx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.public_rx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.public_tx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("hysteria2.rx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("hysteria2.tx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("derp.rx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="5m"),
    _spec("derp.tx_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="5m"),
    # 累计流量增量 (bytes): SUM
    _spec("net.public_rx_bytes", "bytes", AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.public_tx_bytes", "bytes", AGG_SUM, sum_semantics="delta", tier="1m"),
    # 磁盘吞吐 (B/s -> SUM 为实际读写字节数): MAX, AVG, SUM
    _spec("disk.total_read_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("disk.total_write_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("disk.dev_read_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("disk.dev_write_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("zfs.pool_read_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("zfs.pool_write_bps", "bytes/s", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    # PPS / IOPS (ops/s -> SUM 为实际包数/IO 次数): MAX, AVG, SUM
    _spec("net.iface_rx_pps", "pps", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.iface_tx_pps", "pps", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("disk.dev_read_iops", "iops", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("disk.dev_write_iops", "iops", AGG_MAX | AGG_AVG | AGG_SUM, sum_semantics="delta", tier="1m"),
    # 磁盘 I/O 延迟 (以操作数为权重), 繁忙度, 平均队列深度: MAX, AVG
    _spec("disk.dev_await_ms", "ms", AGG_MAX | AGG_AVG, weight_semantics="custom", tier="1m"),
    _spec("disk.dev_read_await_ms", "ms", AGG_MAX | AGG_AVG, weight_semantics="custom", tier="1m"),
    _spec("disk.dev_write_await_ms", "ms", AGG_MAX | AGG_AVG, weight_semantics="custom", tier="1m"),
    _spec("disk.dev_util_pct", "pct", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("disk.dev_queue_depth", "count", AGG_MAX | AGG_AVG, tier="1m"),
    # 网络 RTT: MIN, MAX, AVG (按有效成功探针数加权)
    _spec("wan.rtt_ms", "ms", AGG_MIN | AGG_MAX | AGG_AVG, weight_semantics="custom", tier="1m"),
    # 丢包率: MAX, AVG (按实际探测发包数加权，跨精度精确等价于 sum(lost)/sum(sent)*100)
    _spec("wan.loss_pct", "pct", AGG_MAX | AGG_AVG, weight_semantics="custom", tier="1m"),
    # DNS 响应延迟: MAX, AVG (按查询数加权)
    _spec("dns.latency_ms", "ms", AGG_MAX | AGG_AVG, weight_semantics="custom", tier="5m"),
    # 存储容量: MIN, MAX, AVG
    _spec("fs.used_bytes", "bytes", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    _spec("fs.used_pct", "pct", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    _spec("zfs.pool_used_bytes", "bytes", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    _spec("zfs.pool_used_pct", "pct", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    _spec("nix.store_bytes", "bytes", AGG_MIN | AGG_MAX | AGG_AVG, tier="1d"),
    _spec("postgres.db_bytes", "bytes", AGG_MIN | AGG_MAX | AGG_AVG, tier="1d"),
    # 光模块光功率: MIN, MAX, AVG
    _spec("sfp.rx_power_dbm", "dbm", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    _spec("sfp.tx_power_dbm", "dbm", AGG_MIN | AGG_MAX | AGG_AVG, tier="1h"),
    # 瞬时功耗 (W -> SUM 为实际消耗电能 Wh): MIN, MAX, AVG, SUM
    _spec("power.cpu_w", "w", ALL_AGGS, sum_semantics="watts_to_wh", tier="5m"),
    _spec("power.gpu_w", "w", ALL_AGGS, sum_semantics="watts_to_wh", tier="5m"),
    _spec("battery.power_w", "w", ALL_AGGS, sum_semantics="watts_to_wh", tier="5m"),
    # 电池剩余电量 / 健康度: MIN, MAX, AVG
    _spec("battery.pct", "pct", AGG_MIN | AGG_MAX | AGG_AVG, tier="5m"),
    _spec("battery.health_pct", "pct", AGG_MIN, tier="1d"),
    # SSD 剩余寿命: MIN
    _spec("disk.ssd_life_remaining_pct", "pct", AGG_MIN, tier="1d"),
    # 磁盘累计写入、通电小时与通电次数: MAX (单调增长的长期状态)
    _spec("disk.total_written_bytes", "bytes", AGG_MAX, tier="1d"),
    _spec("disk.power_on_hours", "hours", AGG_MAX, tier="1d"),
    _spec("disk.power_cycle_count", "count", AGG_MAX, tier="1d"),
    # 磁盘健康趋势（HDD 重映射/待处理/不可纠正，NVMe 介质错误）: MAX
    _spec("disk.hdd_reallocated_sectors", "count", AGG_MAX, tier="1d"),
    _spec("disk.hdd_pending_sectors", "count", AGG_MAX, tier="1d"),
    _spec("disk.hdd_uncorrectable_sectors", "count", AGG_MAX, tier="1d"),
    _spec("disk.nvme_media_errors", "count", AGG_MAX, tier="1d"),
    # 硬件健康状态 (1=ok, 0=degraded): MIN
    _spec("hw.health_ok", "bool", AGG_MIN, tier="1d"),
    # 活跃连接与任务数量: MAX, AVG
    _spec("net.conntrack_count", "count", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("dhcp.leases", "count", AGG_MAX | AGG_AVG, tier="1h"),
    _spec("nix.build_jobs", "count", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("proxy.connections", "count", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("hysteria2.online_clients", "count", AGG_MAX | AGG_AVG, tier="1m"),
    _spec("derp.connections", "count", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("headscale.online_nodes", "count", AGG_MAX | AGG_AVG, tier="5m"),
    _spec("postgres.connections", "count", AGG_MAX | AGG_AVG, tier="5m"),
    # 请求与错误增量: SUM
    _spec("dns.queries", "count", AGG_SUM, sum_semantics="delta", tier="5m"),
    _spec("dns.errors", "count", AGG_SUM, sum_semantics="delta", tier="5m"),
    _spec("http.requests", "count", AGG_SUM, sum_semantics="delta", tier="5m"),
    _spec("http.errors", "count", AGG_SUM, sum_semantics="delta", tier="5m"),
    _spec("net.iface_errors", "count", AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("net.iface_drops", "count", AGG_SUM, sum_semantics="delta", tier="1m"),
    _spec("disk.smart_errors", "count", AGG_SUM, sum_semantics="delta", tier="1d"),
    # 服务可用性时长与重启次数: SUM
    _spec("proxy.upstream_latency_ms", "ms", AGG_MIN | AGG_MAX | AGG_AVG, weight_semantics="custom", tier="5m"),
    _spec("service.up_sec", "sec", AGG_SUM, sum_semantics="duration_sec", tier="5m"),
    _spec("service.down_sec", "sec", AGG_SUM, sum_semantics="duration_sec", tier="5m"),
    _spec("service.restarts", "count", AGG_SUM, sum_semantics="delta", tier="5m"),
]

METRIC_SPECS: Dict[str, MetricSpec] = {spec.name: spec for spec in _SPECS_LIST}

_FALLBACK_SPEC = MetricSpec(
    name="_unknown",
    unit="raw",
    aggs_mask=AGG_MAX | AGG_AVG,
    sum_semantics="none",
    weight_semantics="duration_sec",
    default_persist_tier="5m",
)


def get_metric_spec(name: str) -> MetricSpec:
    return METRIC_SPECS.get(name, _FALLBACK_SPEC)
