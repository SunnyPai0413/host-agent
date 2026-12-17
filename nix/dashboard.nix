{
  lib,
  stdenvNoCC,
  python3,
  makeWrapper,
}:
stdenvNoCC.mkDerivation {
  pname = "host-agent-dashboard";
  version = "0.2.0";

  src = ../dashboard;

  nativeBuildInputs = [ makeWrapper ];

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/share/host-agent-dashboard" "$out/bin"
    cp -r . "$out/share/host-agent-dashboard/"
    makeWrapper "${python3}/bin/python3" "$out/bin/host-agent-dashboard" \
      --add-flags "-B $out/share/host-agent-dashboard/serve.py"
    runHook postInstall
  '';

  meta = {
    description = "Zero-dependency local static frontend launcher for Host Agent";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "host-agent-dashboard";
  };
}
