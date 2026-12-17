# Desktop / workstation role profile: CPU frequency, CPU power, battery, fans, and USB events (GPU is hardware-driven).
{
  name = "desktop";
  mode = "enhance";
  memoryBudgetMb = 3;
  sqliteCacheKb = 2048;
  metrics = {
    "cpu.total_pct" = { intervalSec = 1; persistTier = "1m"; };
    "cpu.freq_mhz" = { intervalSec = 5; persistTier = null; };
    "temp.cpu_c" = { intervalSec = 30; persistTier = "5m"; };
    "power.cpu_w" = { intervalSec = 30; persistTier = "5m"; };
    "battery.pct" = { intervalSec = 30; persistTier = "5m"; };
    "battery.power_w" = { intervalSec = 30; persistTier = "5m"; };
    "fan.rpm" = { intervalSec = 30; persistTier = null; };
    "battery.health_pct" = { intervalSec = 86400; persistTier = "1d"; };
  };
  collectors = {
    desktop = { enable = true; };
  };
}
