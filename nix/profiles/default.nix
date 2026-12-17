# Profile 注册表与声明式合并函数：
# - 正向角色（enhance）叠加时取更短采集周期与更细持久化精度；
# - 降频角色（override，如 iot）允许放宽公共策略频率与精度；
# - 单主机 metricOverrides 优先级最高。
{ lib }:
let
  profiles = {
    common = import ./common.nix;
    gateway = import ./gateway.nix;
    storage = import ./storage.nix;
    compute = import ./compute.nix;
    proxy = import ./proxy.nix;
    desktop = import ./desktop.nix;
    iot = import ./iot.nix;
  };

  tierRank = {
    "1m" = 1;
    "5m" = 2;
    "1h" = 3;
    "1d" = 4;
  };

  finerTier =
    a: b:
    if a == null then
      b
    else if b == null then
      a
    else if tierRank.${a} <= tierRank.${b} then
      a
    else
      b;

  mergeMetricEnhance =
    base: incoming:
    {
      intervalSec = lib.min base.intervalSec incoming.intervalSec;
      persistTier = finerTier (base.persistTier or null) (incoming.persistTier or null);
    };

  applyProfile =
    acc: profile:
    let
      isOverride = (profile.mode or "enhance") == "override";
      mergedMetrics = lib.foldlAttrs (
        mAcc: metricName: metricCfg:
        let
          prev = mAcc.${metricName} or null;
          nextVal =
            if prev == null || isOverride then
              metricCfg
            else
              mergeMetricEnhance prev metricCfg;
        in
        mAcc // { ${metricName} = nextVal; }
      ) acc.metrics (profile.metrics or { });

      mergedCollectors = lib.recursiveUpdate acc.collectors (profile.collectors or { });

      # proxy / iot 若收紧预算则以更保守的预算为主，其余正向叠加取上限。
      nextMem =
        if isOverride || profile.name == "proxy" then
          lib.min acc.memoryBudgetMb (profile.memoryBudgetMb or acc.memoryBudgetMb)
        else
          lib.max acc.memoryBudgetMb (profile.memoryBudgetMb or acc.memoryBudgetMb);

      nextCache =
        if isOverride || profile.name == "proxy" then
          lib.min acc.sqliteCacheKb (profile.sqliteCacheKb or acc.sqliteCacheKb)
        else
          lib.max acc.sqliteCacheKb (profile.sqliteCacheKb or acc.sqliteCacheKb);
    in
    {
      metrics = mergedMetrics;
      collectors = mergedCollectors;
      memoryBudgetMb = nextMem;
      sqliteCacheKb = nextCache;
    };

  applyOverrides =
    acc: overrides:
    let
      mergedMetrics = lib.foldlAttrs (
        mAcc: metricName: ov:
        if (ov.enable or true) == false then
          builtins.removeAttrs mAcc [ metricName ]
        else
          let
            prev = mAcc.${metricName} or { intervalSec = 60; persistTier = "5m"; };
          in
          mAcc
          // {
            ${metricName} = {
              intervalSec = if (ov.intervalSec or null) != null then ov.intervalSec else prev.intervalSec;
              persistTier =
                if ov ? persistTier then
                  ov.persistTier
                else
                  (prev.persistTier or null);
            };
          }
      ) acc.metrics overrides;
    in
    acc // { metrics = mergedMetrics; };
in
{
  inherit profiles;

  roleNames = [
    "gateway"
    "storage"
    "compute"
    "proxy"
    "desktop"
    "iot"
  ];

  resolveProfiles =
    {
      selectedRoles ? [ ],
      metricOverrides ? { },
      memoryBudgetMb ? null,
      sqliteCacheKb ? null,
    }:
    let
      orderedProfiles =
        [ profiles.common ]
        ++ map (name: profiles.${name}) (lib.unique selectedRoles);
      initial = {
        metrics = { };
        collectors = { };
        memoryBudgetMb = profiles.common.memoryBudgetMb;
        sqliteCacheKb = profiles.common.sqliteCacheKb;
      };
      combined = lib.foldl applyProfile initial orderedProfiles;
      withOverrides = applyOverrides combined metricOverrides;
    in
    withOverrides
    // {
      profiles = [ "common" ] ++ lib.unique selectedRoles;
      memoryBudgetMb = if memoryBudgetMb != null then memoryBudgetMb else withOverrides.memoryBudgetMb;
      sqliteCacheKb = if sqliteCacheKb != null then sqliteCacheKb else withOverrides.sqliteCacheKb;
    };
}
