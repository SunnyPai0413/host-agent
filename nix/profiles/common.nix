# 公共基础采集策略：所有主机默认继承，由各角色按需增强或（仅 IoT）降频覆盖。
{
  name = "common";
  mode = "base";
  memoryBudgetMb = 3;
  sqliteCacheKb = 2048;
  metrics = {
    "cpu.total_pct" = { intervalSec = 5; persistTier = "1m"; };
    "mem.used_bytes" = { intervalSec = 10; persistTier = "1m"; };
    "mem.used_pct" = { intervalSec = 10; persistTier = "1m"; };
    "swap.used_bytes" = { intervalSec = 10; persistTier = "1m"; };
    "disk.total_read_bps" = { intervalSec = 5; persistTier = "1m"; };
    "disk.total_write_bps" = { intervalSec = 5; persistTier = "1m"; };
    "disk.dev_read_await_ms" = { intervalSec = 5; persistTier = "1m"; };
    "disk.dev_write_await_ms" = { intervalSec = 5; persistTier = "1m"; };
    "gpu.util_pct" = { intervalSec = 5; persistTier = "1m"; };
    "gpu.vram_used_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "gpu.freq_mhz" = { intervalSec = 5; persistTier = null; };
    "temp.gpu_c" = { intervalSec = 30; persistTier = "5m"; };
    "power.gpu_w" = { intervalSec = 30; persistTier = "5m"; };
    "disk.temp_c" = { intervalSec = 1800; persistTier = "1h"; };
    "disk.smart_errors" = { intervalSec = 1800; persistTier = "1d"; };
    "disk.ssd_life_remaining_pct" = { intervalSec = 86400; persistTier = "1d"; };
    "disk.total_written_bytes" = { intervalSec = 86400; persistTier = "1d"; };
    "disk.power_on_hours" = { intervalSec = 86400; persistTier = "1d"; };
    "disk.power_cycle_count" = { intervalSec = 86400; persistTier = "1d"; };
    "disk.hdd_reallocated_sectors" = { intervalSec = 1800; persistTier = "1d"; };
    "disk.hdd_pending_sectors" = { intervalSec = 1800; persistTier = "1d"; };
    "disk.hdd_uncorrectable_sectors" = { intervalSec = 1800; persistTier = "1d"; };
    "disk.nvme_media_errors" = { intervalSec = 1800; persistTier = "1d"; };
    "service.up_sec" = { intervalSec = 30; persistTier = "5m"; };
    "service.down_sec" = { intervalSec = 30; persistTier = "5m"; };
    "service.restarts" = { intervalSec = 30; persistTier = "5m"; };
    "proxy.upstream_latency_ms" = { intervalSec = 30; persistTier = "5m"; };
    "net.total_rx_bps" = { intervalSec = 5; persistTier = "1m"; };
    "net.total_tx_bps" = { intervalSec = 5; persistTier = "1m"; };
    "system.load1" = { intervalSec = 30; persistTier = "5m"; };
    "system.load5" = { intervalSec = 30; persistTier = "5m"; };
    "system.load15" = { intervalSec = 30; persistTier = "5m"; };
    "psi.cpu_some_pct" = { intervalSec = 30; persistTier = "5m"; };
    "psi.mem_some_pct" = { intervalSec = 30; persistTier = "5m"; };
    "psi.io_some_pct" = { intervalSec = 30; persistTier = "5m"; };
    "temp.cpu_c" = { intervalSec = 30; persistTier = "5m"; };
    "fs.used_bytes" = { intervalSec = 300; persistTier = "1h"; };
    "fs.used_pct" = { intervalSec = 300; persistTier = "1h"; };
    "hw.health_ok" = { intervalSec = 1800; persistTier = "1d"; };
  };
  collectors = {
    system = { enable = true; };
    services = { enable = true; intervalSec = 30; };
    gitops = { enable = true; intervalSec = 60; };
    acme = { enable = true; intervalSec = 86400; };
    inventory = { enable = true; intervalSec = 86400; };
    gpu = { enable = true; intervalSec = 5; };
    smart = { enable = true; intervalSec = 1800; };
    network_info = { enable = true; intervalSec = 30; };
  };
}
