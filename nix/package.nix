{
  lib,
  stdenvNoCC,
  python3,
  makeWrapper,
}:
let
  pythonEnv = python3.withPackages (ps: [
    ps.fastapi
    ps.uvicorn
  ]);
in
stdenvNoCC.mkDerivation {
  pname = "host-agent";
  version = "0.2.0";

  src = ../agent/host_agent;

  nativeBuildInputs = [ makeWrapper ];

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/lib/host-agent/host_agent" "$out/bin"
    cp -r . "$out/lib/host-agent/host_agent/"
    makeWrapper "${pythonEnv}/bin/python3" "$out/bin/host-agent" \
      --set PYTHONPATH "$out/lib/host-agent" \
      --add-flags "-B -m host_agent.main"
    runHook postInstall
  '';

  passthru = {
    inherit pythonEnv;
    pythonPath = ../agent;
  };

  meta = {
    description = "Decentralized per-host HTTPS monitoring, multi-resolution history, and optional DCG approval agent";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "host-agent";
  };
}
