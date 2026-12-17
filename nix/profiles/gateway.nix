# Gateway role profile: WAN/LAN traffic, PPS, conntrack, SoftIRQ, DNS, SFP DDM, DHCP, and optional Multi-WAN reuse.
{
  name = "gateway";
  mode = "enhance";
  memoryBudgetMb = 4;
  sqliteCacheKb = 2048;
  metrics = {
    "net.iface_rx_bps" = { intervalSec = 1; persistTier = "1m"; };
    "net.iface_tx_bps" = { intervalSec = 1; persistTier = "1m"; };
    "net.iface_rx_pps" = { intervalSec = 1; persistTier = "1m"; };
    "net.iface_tx_pps" = { intervalSec = 1; persistTier = "1m"; };
    "net.iface_errors" = { intervalSec = 5; persistTier = "1m"; };
    "net.iface_drops" = { intervalSec = 5; persistTier = "1m"; };
    "wan.rtt_ms" = { intervalSec = 5; persistTier = "1m"; };
    "wan.loss_pct" = { intervalSec = 5; persistTier = "1m"; };
    "net.conntrack_count" = { intervalSec = 5; persistTier = "1m"; };
    "cpu.softirq_pct" = { intervalSec = 5; persistTier = "1m"; };
    "dns.queries" = { intervalSec = 30; persistTier = "5m"; };
    "dns.errors" = { intervalSec = 30; persistTier = "5m"; };
    "dns.latency_ms" = { intervalSec = 30; persistTier = "5m"; };
    "sfp.rx_power_dbm" = { intervalSec = 300; persistTier = "1h"; };
    "sfp.tx_power_dbm" = { intervalSec = 300; persistTier = "1h"; };
    "sfp.temp_c" = { intervalSec = 300; persistTier = "1h"; };
    "dhcp.leases" = { intervalSec = 300; persistTier = "1h"; };
  };
  collectors = {
    gateway = { enable = true; };
  };
}
