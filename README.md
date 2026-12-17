# Host Agent

Decentralized per-host HTTPS system monitoring, multi-resolution local history, hardware inventory snapshots, and optional DCG one-time approval agent & zero-dependency static dashboard.

## Features

- **Zero central server**: each host collects, aggregates, persists (SQLite WAL + bounded RAM ring buffer), and serves HTTPS APIs independently.
- **Role profiles**: declarative `common`, `gateway`, `storage`, `compute`, `proxy`, `desktop`, and `iot` profiles with override support.
- **Strict single-path rollups**: `1m -> 1h -> 1d`, `5m -> 1h -> 1d`, `1h -> 1d`, or `1d` direct; weighted averages and counter-reset detection; restart catch-up.
- **Optional DCG approval queue**: disabled by default; when no node enables DCG, the dashboard automatically hides all DCG UI elements.
- **Caller nixpkgs**: exported NixOS module and package builders always use the caller's `pkgs`.

## Quick Start (NixOS Flake)

```nix
{
  inputs.host-agent = {
    url = "github:SunnyPai0413/host-agent";
    inputs.nixpkgs.follows = "nixpkgs";
  };
}
```

Import `inputs.host-agent.nixosModules.default` and configure `services.host-agent.*` with your TLS certificate paths, allowed interfaces, IP/Origin allowlist, profiles, and optional integrations.

Launch the local static dashboard against your declarative `nodes.json`:

```sh
nix run .#dashboard -- --nodes /path/to/nodes.json
```

## Verification

```sh
nix flake check
```
