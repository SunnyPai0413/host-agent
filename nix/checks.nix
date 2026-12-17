{
  pkgs,
  system,
  self,
  nixpkgs,
}:
let
  inherit (nixpkgs) lib;
  agentPkg = pkgs.callPackage ./package.nix { };
  dashboardPkg = pkgs.callPackage ./dashboard.nix { };
  testPython = pkgs.python3.withPackages (ps: [
    ps.fastapi
    ps.uvicorn
    ps.httpx
  ]);

  evalModule =
    extraConfig:
    (nixpkgs.lib.nixosSystem {
      inherit system;
      modules = [
        self.nixosModules.default
        {
          fileSystems."/" = {
            device = "/dev/null";
            fsType = "ext4";
          };
          boot.loader.grub.enable = false;
          networking.hostName = "test-node";
          system.stateVersion = "26.05";
          services.host-agent = {
            enable = true;
            tls = {
              certFile = "/var/lib/tls/fullchain.pem";
              keyFile = "/var/lib/tls/key.pem";
            };
            network.allowedInterfaces = [ "wg0" ];
            accessControl = {
              allowedIPs = [ "10.0.0.10" ];
              allowedOrigins = [ "http://127.0.0.1:8765" ];
            };
            monitoring = {
              profiles = [ "gateway" "storage" ];
              hostClass = "bare-metal";
              location = "test-location";
              zone = "az1";
            };
          };
        }
        extraConfig
      ];
    }).config;

  valid = cfg: lib.all (a: a.assertion) cfg.assertions;
  okCfg = evalModule { };
  iotCfg = evalModule {
    services.host-agent.monitoring.profiles = lib.mkForce [ "iot" ];
  };
  nvidiaCfg = evalModule {
    nixpkgs.config.allowUnfree = true;
    services.xserver.videoDrivers = [ "nvidia" ];
    hardware.nvidia.open = false;
  };
  invalidGlobalPort = evalModule {
    networking.firewall.allowedTCPPorts = [ 8449 ];
  };
  invalidWildcardOrigin = evalModule {
    services.host-agent.accessControl.allowedOrigins = lib.mkForce [ "*" ];
  };
  invalidNullOrigin = evalModule {
    services.host-agent.accessControl.allowedOrigins = lib.mkForce [ "null" ];
  };
  invalidDcgNoBin = evalModule {
    services.host-agent.dcg.enable = true;
  };

  profileLib = import ./profiles { inherit lib; };
  iotResolved = profileLib.resolveProfiles { selectedRoles = iotCfg.services.host-agent.monitoring.profiles; };
in
assert valid okCfg;
assert valid iotCfg;
assert !(valid invalidGlobalPort);
assert !(valid invalidWildcardOrigin);
assert !(valid invalidNullOrigin);
assert !(valid invalidDcgNoBin);
assert okCfg.systemd.services.host-agent.serviceConfig.StateDirectory == "host-agent";
assert lib.elem 8449 okCfg.networking.firewall.interfaces.wg0.allowedTCPPorts;
assert iotResolved.metrics."cpu.total_pct" == { intervalSec = 10; persistTier = "5m"; };
assert okCfg.services.host-agent.monitoring.location == "test-location";
assert okCfg.services.host-agent.monitoring.zone == "az1";
assert okCfg.hardware.nvidia.enabled == false;
assert nvidiaCfg.hardware.nvidia.enabled == true;
{
  unit-and-module = pkgs.runCommand "host-agent-checks"
    {
      nativeBuildInputs = [ testPython ];
    }
    ''
      set -euo pipefail
      mkdir -p "$out"

      test -x ${lib.getExe agentPkg}
      test -x ${lib.getExe dashboardPkg}

      HOST_AGENT_SRC=${self}/agent \
      DASHBOARD_SRC=${self}/dashboard \
        python3 -B ${self}/tests/test_agent.py

      HOST_AGENT_SRC=${self}/agent \
      DASHBOARD_SRC=${self}/dashboard \
        python3 -B ${self}/tests/test_monitor.py

      echo ok > "$out/passed"
    '';
}
