# Proxy 角色专项策略：云端代理及网络控制中继节点，严格控制内存预算并仅采集已启用服务。
{
  name = "proxy";
  mode = "enhance";
  memoryBudgetMb = 2;
  sqliteCacheKb = 1024;
  metrics = {
    "net.public_rx_bps" = { intervalSec = 1; persistTier = "1m"; };
    "net.public_tx_bps" = { intervalSec = 1; persistTier = "1m"; };
    "net.public_rx_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "net.public_tx_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "mem.used_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "mem.used_pct" = { intervalSec = 5; persistTier = "1m"; };
    "swap.used_bytes" = { intervalSec = 5; persistTier = "1m"; };
    "proxy.connections" = { intervalSec = 10; persistTier = "1m"; };
    "hysteria2.rx_bps" = { intervalSec = 10; persistTier = "1m"; };
    "hysteria2.tx_bps" = { intervalSec = 10; persistTier = "1m"; };
    "hysteria2.online_clients" = { intervalSec = 10; persistTier = "1m"; };
    "http.requests" = { intervalSec = 30; persistTier = "5m"; };
    "http.errors" = { intervalSec = 30; persistTier = "5m"; };
    "derp.connections" = { intervalSec = 30; persistTier = "5m"; };
    "derp.rx_bps" = { intervalSec = 30; persistTier = "5m"; };
    "derp.tx_bps" = { intervalSec = 30; persistTier = "5m"; };
    "headscale.online_nodes" = { intervalSec = 60; persistTier = "5m"; };
    "postgres.connections" = { intervalSec = 60; persistTier = "5m"; };
    "postgres.db_bytes" = { intervalSec = 3600; persistTier = "1d"; };
  };
  collectors = {
    proxy = { enable = true; };
  };
}
