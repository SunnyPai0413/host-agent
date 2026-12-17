# Storage 角色专项策略：NAS 及具备存储池的网关共用，SMART 绝不主动唤醒休眠机械硬盘。
{
  name = "storage";
  mode = "enhance";
  memoryBudgetMb = 4;
  sqliteCacheKb = 2048;
  metrics = {
    "disk.dev_read_bps" = { intervalSec = 1; persistTier = "1m"; };
    "disk.dev_write_bps" = { intervalSec = 1; persistTier = "1m"; };
    "disk.dev_read_iops" = { intervalSec = 5; persistTier = "1m"; };
    "disk.dev_write_iops" = { intervalSec = 5; persistTier = "1m"; };
    "disk.dev_await_ms" = { intervalSec = 5; persistTier = "1m"; };
    "disk.dev_util_pct" = { intervalSec = 5; persistTier = "1m"; };
    "disk.dev_queue_depth" = { intervalSec = 5; persistTier = "1m"; };
    "zfs.pool_read_bps" = { intervalSec = 5; persistTier = "1m"; };
    "zfs.pool_write_bps" = { intervalSec = 5; persistTier = "1m"; };
    "zfs.arc_bytes" = { intervalSec = 30; persistTier = "5m"; };
    "zfs.arc_hit_pct" = { intervalSec = 30; persistTier = "5m"; };
    "zfs.pool_used_bytes" = { intervalSec = 300; persistTier = "1h"; };
    "zfs.pool_used_pct" = { intervalSec = 300; persistTier = "1h"; };
    "disk.temp_c" = { intervalSec = 1800; persistTier = "1h"; };
    "disk.smart_errors" = { intervalSec = 1800; persistTier = "1d"; };
    "disk.ssd_life_remaining_pct" = { intervalSec = 86400; persistTier = "1d"; };
    "disk.total_written_bytes" = { intervalSec = 86400; persistTier = "1d"; };
    "disk.power_on_hours" = { intervalSec = 86400; persistTier = "1d"; };
  };
  collectors = {
    storage = { enable = true; };
  };
}
