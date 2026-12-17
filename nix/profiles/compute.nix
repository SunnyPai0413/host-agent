# Compute 角色专项策略：远程构建节点与 NAS 构建缓存节点共用。
{
  name = "compute";
  mode = "enhance";
  memoryBudgetMb = 3;
  sqliteCacheKb = 2048;
  metrics = {
    "cpu.total_pct" = { intervalSec = 1; persistTier = "1m"; };
    "cpu.core_pct" = { intervalSec = 5; persistTier = null; };
    "cpu.steal_pct" = { intervalSec = 5; persistTier = "1m"; };
    "mem.used_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "mem.used_pct" = { intervalSec = 5; persistTier = "1m"; };
    "psi.cpu_some_pct" = { intervalSec = 5; persistTier = "1m"; };
    "psi.mem_some_pct" = { intervalSec = 5; persistTier = "1m"; };
    "psi.io_some_pct" = { intervalSec = 5; persistTier = "1m"; };
    "nix.build_jobs" = { intervalSec = 5; persistTier = "1m"; };
    "nix.build_cpu_pct" = { intervalSec = 5; persistTier = "1m"; };
    "nix.build_mem_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "nix.store_bytes" = { intervalSec = 3600; persistTier = "1d"; };
  };
  collectors = {
    compute = { enable = true; };
    compute_vms = { enable = true; intervalSec = 60; };
  };
}
