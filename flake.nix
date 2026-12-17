{
  description = "Decentralized per-host HTTPS monitoring, multi-resolution local history, and optional DCG approval agent & dashboard";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems =
        f:
        nixpkgs.lib.genAttrs supportedSystems (
          system:
          f {
            inherit system;
            pkgs = import nixpkgs { inherit system; };
          }
        );

      mkPackages = pkgs: {
        host-agent = pkgs.callPackage ./nix/package.nix { };
        dashboard = pkgs.callPackage ./nix/dashboard.nix { };
      };
    in
    {
      lib = {
        inherit mkPackages;
        profiles = import ./nix/profiles;
      };

      overlays.default = final: _prev: {
        host-agent = final.callPackage ./nix/package.nix { };
        host-agent-dashboard = final.callPackage ./nix/dashboard.nix { };
      };

      # 通用 NixOS 模块：内部始终通过调用方系统的 `pkgs` 构建软件包，不强绑本 flake 的 nixpkgs。
      nixosModules.default = import ./nix/module.nix;
      nixosModules.host-agent = self.nixosModules.default;

      packages = forAllSystems (
        { pkgs, ... }:
        let
          p = mkPackages pkgs;
        in
        p // { default = p.host-agent; }
      );

      apps = forAllSystems (
        { pkgs, ... }:
        let
          p = mkPackages pkgs;
        in
        {
          default = {
            type = "app";
            program = "${p.dashboard}/bin/host-agent-dashboard";
            meta.description = "Launch the local Host Agent Dashboard static server";
          };
          dashboard = {
            type = "app";
            program = "${p.dashboard}/bin/host-agent-dashboard";
            meta.description = "Launch the local Host Agent Dashboard static server";
          };
          host-agent = {
            type = "app";
            program = "${p.host-agent}/bin/host-agent";
            meta.description = "Run the Host Agent HTTPS server";
          };
        }
      );

      checks = forAllSystems (
        { pkgs, system }:
        import ./nix/checks.nix {
          inherit pkgs system self nixpkgs;
        }
      );
    };
}
