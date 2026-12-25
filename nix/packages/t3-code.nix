{
  lib,
  stdenv,
  fetchurl,
  autoPatchelfHook,
  vulkan-loader,
}:
stdenv.mkDerivation (finalAttrs: {
  pname = "t3-code";
  version = "0.1.18-nightly.20261225.6774";

  src = fetchurl {
    url = "https://github.com/pingdotgg/t3code/releases/download/v${finalAttrs.version}/t3-${finalAttrs.version}-linux-x64.tar.gz";
    hash = "sha256-i6F71X5H4V8pImwoGrr88UDzRQglIPqfLPK66iNwbF8=";
  };

  nativeBuildInputs = [ autoPatchelfHook ];
  buildInputs = [
    stdenv.cc.cc.lib
    vulkan-loader
  ];
  dontBuild = true;
  dontStrip = true;

  # Keep the web client and native Node modules next to the executable.
  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin" "$out/libexec/t3"
    cp -R t3 client lib node_modules resource-monitor "$out/libexec/t3/"
    rm -r "$out/libexec/t3/node_modules/@koromix/koffi-linux-x64/musl_x64"
    ln -s "$out/libexec/t3/t3" "$out/bin/t3"
    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    HOME="$TMPDIR" "$out/bin/t3" --version | grep -Fx "t3 v${finalAttrs.version}"
  '';

  meta = {
    description = "T3 Code CLI and headless server";
    homepage = "https://github.com/pingdotgg/t3code";
    mainProgram = "t3";
    platforms = [ "x86_64-linux" ];
  };
})
