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
  };
}
