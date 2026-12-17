# IoT 角色专项策略：低资源节点，允许放宽公共基础策略的采集频率与持久化起始精度。
{
  name = "iot";
  mode = "override";
  memoryBudgetMb = 1.5;
  sqliteCacheKb = 1024;
  metrics = {
    "cpu.total_pct" = { intervalSec = 10; persistTier = "5m"; };
    "mem.used_bytes" = { intervalSec = 10; persistTier = "5m"; };
    "mem.used_pct" = { intervalSec = 10; persistTier = "5m"; };
    "swap.used_bytes" = { intervalSec = 10; persistTier = "5m"; };
    "disk.total_read_bps" = { intervalSec = 10; persistTier = "5m"; };
    "disk.total_write_bps" = { intervalSec = 10; persistTier = "5m"; };
    "net.total_rx_bps" = { intervalSec = 10; persistTier = "5m"; };
    "net.total_tx_bps" = { intervalSec = 10; persistTier = "5m"; };
  };
  collectors = {
    iot = { enable = true; cupsIntervalSec = 60; usbIntervalSec = 30; };
  };
}
