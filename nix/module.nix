{
  config,
  lib,
  pkgs,
  ...
}:
let
  profileLib = import ./profiles { inherit lib; };
  cfg = config.services.host-agent;
  mcfg = cfg.monitoring;
  integ = mcfg.integrations;

  resolved = profileLib.resolveProfiles {
    selectedRoles = mcfg.profiles;
    metricOverrides = mcfg.metricOverrides;
    memoryBudgetMb = mcfg.memoryBudgetMb;
    sqliteCacheKb = mcfg.sqliteCacheKb;
  };

  hasRole = r: lib.elem r mcfg.profiles;

  # 按角色与显式声明的集成按需注入只读工具，始终使用调用方的 pkgs。
  toolPaths =
    {
      systemctl = "${config.systemd.package}/bin/systemctl";
      "systemd-detect-virt" = "${config.systemd.package}/bin/systemd-detect-virt";
      openssl = "${pkgs.openssl.bin}/bin/openssl";
    }
    // lib.optionalAttrs (mcfg.hostClass == "bare-metal" || mcfg.hostClass == "workstation") {
      lspci = "${pkgs.pciutils}/bin/lspci";
      dmidecode = "${pkgs.dmidecode}/bin/dmidecode";
    }
    // lib.optionalAttrs (hasRole "gateway") {
      ethtool = "${pkgs.ethtool}/bin/ethtool";
    }
    // lib.optionalAttrs (hasRole "storage") {
      smartctl = "${pkgs.smartmontools}/bin/smartctl";
    }
    // lib.optionalAttrs (hasRole "storage" && integ.zfs) {
      zpool = "${config.boot.zfs.package}/bin/zpool";
    }
    // lib.optionalAttrs integ.postgresql {
      psql = "${config.services.postgresql.package}/bin/psql";
    }
    // lib.optionalAttrs integ.cups {
      lpstat = "${pkgs.cups}/bin/lpstat";
    };

  integrationsPayload = {
    multi_wan_status_file = integ.multiWanStatusFile;
    mosdns_metrics_url = integ.mosdnsMetricsUrl;
    caddy_metrics_url = integ.caddyMetricsUrl;
    hysteria2_stats = lib.optionalAttrs (integ.hysteria2Stats.listen != null && integ.hysteria2Stats.secretFile != null) {
      listen = integ.hysteria2Stats.listen;
      secret_file = integ.hysteria2Stats.secretFile;
    };
    proxy_tcp_ports = integ.proxyTcpPorts;
    postgresql = integ.postgresql;
    docker = integ.docker;
    cups = integ.cups;
    zfs = integ.zfs;
    kea_lease_dir = integ.keaLeaseDir;
    acme_dir = integ.acmeDir;
    nixos_deploy = {
      enable = integ.nixosDeploy.enable;
      state_dir = integ.nixosDeploy.stateDir;
      profile_link = integ.nixosDeploy.profileLink;
    };
    rsync_mirrors = map (m: {
      name = m.name;
      unit = m.unit;
      log_file = m.logFile;
    }) integ.rsyncMirrors;
    device_paths = integ.devicePaths;
  };

  configData = {
    hostname = cfg.hostname;
    port = cfg.port;
    bind_address = cfg.bindAddress;
    tls = {
      cert_file = cfg.tls.certFile;
      key_file = cfg.tls.keyFile;
    };
    access_control = {
      allowed_ips = cfg.accessControl.allowedIPs;
      allowed_origins = cfg.accessControl.allowedOrigins;
      mutation_header = cfg.accessControl.mutationHeader;
    };
    runuser_bin = "${pkgs.util-linux}/bin/runuser";
    dcg = {
      enable = cfg.dcg.enable;
      bin = cfg.dcg.bin;
      config_file = cfg.dcg.configFile;
      state_dir = cfg.dcg.stateDir;
      user = cfg.dcg.user;
      runuser_bin = "${pkgs.util-linux}/bin/runuser";
      env_bin = "${pkgs.coreutils}/bin/env";
      coreutils_path = lib.makeBinPath [ pkgs.coreutils ];
    };
    monitoring = {
      enable = mcfg.enable;
      profiles = resolved.profiles;
      host_class = mcfg.hostClass;
      parent_host = mcfg.parentHost;
      public_egress_interfaces = mcfg.publicEgressInterfaces;
      ignored_total_net_prefixes = mcfg.ignoredTotalNetPrefixes;
      storage_dir = mcfg.storageDir;
      memory_budget_mb = resolved.memoryBudgetMb;
      sqlite_cache_kb = resolved.sqliteCacheKb;
      metrics = resolved.metrics;
      collectors = resolved.collectors;
      integrations = integrationsPayload;
      tool_paths = toolPaths;
      watched_units = mcfg.watchedUnits;
    };
  };

  configFile = pkgs.writeText "host-agent-${cfg.hostname}.json" (builtins.toJSON configData);

  portInRanges = port: ranges: lib.any (r: port >= r.from && port <= r.to) ranges;
  allowedIfaceSet = cfg.network.allowedInterfaces;
  otherInterfaces = lib.filterAttrs (name: _: !(lib.elem name allowedIfaceSet)) config.networking.firewall.interfaces;
  unexpectedTrusted = lib.filter (
    iface: iface != "lo" && !(lib.elem iface allowedIfaceSet)
  ) config.networking.firewall.trustedInterfaces;
in
{
  options.services.host-agent = {
    enable = lib.mkEnableOption "Decentralized per-host HTTPS monitoring and optional DCG agent";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { }";
      description = "Host Agent package built with the caller's pkgs.";
    };

    hostname = lib.mkOption {
      type = lib.types.nonEmptyStr;
      default = config.networking.hostName;
      description = "Hostname reported by the agent.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8449;
      description = "HTTPS listening port.";
    };

    bindAddress = lib.mkOption {
      type = lib.types.nonEmptyStr;
      default = "::";
      description = "Bind IP address ('::' uses dual-stack IPv4/IPv6).";
    };

    tls = {
      certFile = lib.mkOption {
        type = lib.types.nonEmptyStr;
        description = "Runtime path to TLS fullchain certificate file.";
      };
      keyFile = lib.mkOption {
        type = lib.types.nonEmptyStr;
        description = "Runtime path to TLS private key file.";
      };
    };

    network = {
      allowedInterfaces = lib.mkOption {
        type = lib.types.listOf lib.types.nonEmptyStr;
        default = [ ];
        description = "Firewall interfaces where the agent TCP port is opened.";
      };
      strictFirewallAssertions = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Assert that the port is not opened globally or on non-allowed interfaces.";
      };
    };

    accessControl = {
      allowedIPs = lib.mkOption {
        type = lib.types.listOf lib.types.nonEmptyStr;
        description = "Real peer IPv4/IPv6 allowlist.";
      };
      allowedOrigins = lib.mkOption {
        type = lib.types.listOf lib.types.nonEmptyStr;
        default = [ "http://127.0.0.1:8765" ];
        description = "Exact allowed Origin values (no '*' or 'null').";
      };
      mutationHeader = lib.mkOption {
        type = lib.types.nonEmptyStr;
        default = "X-Host-Agent-Request";
        description = "Custom header required on write requests to trigger CORS preflight.";
      };
    };

    systemd = {
      after = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ "network-online.target" ];
      };
      wants = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ "network-online.target" ];
      };
      requires = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
      };
    };

    dcg = {
      enable = lib.mkEnableOption "Optional DCG one-time approval queue API";
      bin = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
      };
      configFile = lib.mkOption {
        type = lib.types.str;
        default = "/etc/dcg/config.toml";
      };
      stateDir = lib.mkOption {
        type = lib.types.str;
        default = "/var/lib/dcg";
      };
      user = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = "dcg-gate";
      };
    };

    monitoring = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
      };
      profiles = lib.mkOption {
        type = lib.types.listOf (lib.types.enum profileLib.roleNames);
        default = [ ];
      };
      hostClass = lib.mkOption {
        type = lib.types.enum [ "bare-metal" "local-vm" "cloud-vps" "iot" "workstation" ];
        default = "bare-metal";
      };
      parentHost = lib.mkOption {
        type = lib.types.nullOr lib.types.nonEmptyStr;
        default = null;
      };
      publicEgressInterfaces = lib.mkOption {
        type = lib.types.listOf lib.types.nonEmptyStr;
        default = [ ];
      };
      ignoredTotalNetPrefixes = lib.mkOption {
        type = lib.types.listOf lib.types.nonEmptyStr;
        default = [ "tailscale" "wg" ];
      };
      storageDir = lib.mkOption {
        type = lib.types.nonEmptyStr;
        default = "/var/lib/host-agent";
      };
      memoryBudgetMb = lib.mkOption {
        type = lib.types.nullOr lib.types.number;
        default = null;
      };
      sqliteCacheKb = lib.mkOption {
        type = lib.types.nullOr lib.types.ints.positive;
        default = null;
      };
      metricOverrides = lib.mkOption {
        type = lib.types.attrsOf (
          lib.types.submodule {
            options = {
              enable = lib.mkOption { type = lib.types.bool; default = true; };
              intervalSec = lib.mkOption { type = lib.types.nullOr lib.types.ints.positive; default = null; };
              persistTier = lib.mkOption {
                type = lib.types.nullOr (lib.types.enum [ "1m" "5m" "1h" "1d" ]);
                default = null;
              };
            };
          }
        );
        default = { };
      };
      watchedUnits = lib.mkOption {
        type = lib.types.listOf lib.types.nonEmptyStr;
        default = [ ];
      };
      integrations = {
        multiWanStatusFile = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
        mosdnsMetricsUrl = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
        caddyMetricsUrl = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
        hysteria2Stats = {
          listen = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
          secretFile = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
        };
        proxyTcpPorts = lib.mkOption { type = lib.types.listOf lib.types.port; default = [ ]; };
        postgresql = lib.mkOption { type = lib.types.bool; default = false; };
        docker = lib.mkOption { type = lib.types.bool; default = false; };
        cups = lib.mkOption { type = lib.types.bool; default = false; };
        zfs = lib.mkOption { type = lib.types.bool; default = false; };
        keaLeaseDir = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
        acmeDir = lib.mkOption { type = lib.types.nullOr lib.types.str; default = null; };
        nixosDeploy = {
          enable = lib.mkEnableOption "Read-only NixOS deployment state tracking";
          stateDir = lib.mkOption { type = lib.types.str; default = "/var/lib/nixos-deploy"; };
          profileLink = lib.mkOption { type = lib.types.str; default = "/nix/var/nix/profiles/system"; };
        };
        rsyncMirrors = lib.mkOption {
          type = lib.types.listOf (
            lib.types.submodule {
              options = {
                name = lib.mkOption { type = lib.types.nonEmptyStr; };
                unit = lib.mkOption { type = lib.types.nonEmptyStr; };
                logFile = lib.mkOption { type = lib.types.nonEmptyStr; };
              };
            }
          );
          default = [ ];
        };
        devicePaths = lib.mkOption { type = lib.types.listOf lib.types.str; default = [ ]; };
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.accessControl.allowedIPs != [ ];
        message = "services.host-agent: accessControl.allowedIPs must not be empty.";
      }
      {
        assertion =
          cfg.accessControl.allowedOrigins != [ ]
          && !(lib.elem "*" cfg.accessControl.allowedOrigins)
          && !(lib.elem "null" cfg.accessControl.allowedOrigins);
        message = "services.host-agent: accessControl.allowedOrigins must be non-empty exact origins (no '*' or 'null').";
      }
      {
        assertion = !cfg.dcg.enable || cfg.dcg.bin != null;
        message = "services.host-agent: dcg.bin is required when dcg.enable is true.";
      }
    ] ++ lib.optionals (cfg.network.strictFirewallAssertions && allowedIfaceSet != [ ]) [
      {
        assertion =
          !(lib.elem cfg.port config.networking.firewall.allowedTCPPorts)
          && !(portInRanges cfg.port config.networking.firewall.allowedTCPPortRanges);
        message = "services.host-agent: port must not appear in global networking.firewall.allowedTCPPorts.";
      }
      {
        assertion = lib.all (
          ifaceCfg:
          !(lib.elem cfg.port ifaceCfg.allowedTCPPorts)
          && !(portInRanges cfg.port ifaceCfg.allowedTCPPortRanges)
        ) (lib.attrValues otherInterfaces);
        message = "services.host-agent: port may only be opened on network.allowedInterfaces.";
      }
      {
        assertion = unexpectedTrusted == [ ];
        message = "services.host-agent: unexpected trustedInterfaces outside lo and network.allowedInterfaces.";
      }
    ];

    networking.firewall.interfaces = lib.genAttrs allowedIfaceSet (_: {
      allowedTCPPorts = [ cfg.port ];
    });

    systemd.services.host-agent = {
      description = "Decentralized Host Agent (HTTPS)";
      wantedBy = [ "multi-user.target" ];
      after = cfg.systemd.after;
      wants = cfg.systemd.wants;
      requires = cfg.systemd.requires;
      serviceConfig = {
        Type = "simple";
        User = "root";
        Group = "root";
        StateDirectory = "host-agent";
        StateDirectoryMode = "0700";
        Environment = [ "HOST_AGENT_CONFIG=${configFile}" ];
        ExecStart = lib.getExe cfg.package;
        Restart = "on-failure";
        RestartSec = "5s";
        UMask = "0077";
      };
    };
  };
}
