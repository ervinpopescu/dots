{ lib, ... }:
let
  etcRoot = ../../system/hetzner/etc;

  # pacman.conf stays with the legacy deploy hook: System Manager does not own
  # the native package manager. Nginx and /www/data live in archnet-cfg.
  excludedEtcFiles = [ "pacman.conf" ];

  etcFiles = builtins.filter (relativePath: !builtins.elem relativePath excludedEtcFiles) (
    map (path: lib.removePrefix "${toString etcRoot}/" (toString path)) (
      lib.filesystem.listFilesRecursive etcRoot
    )
  );

  etcEntries = lib.genAttrs etcFiles (relativePath: {
    source = etcRoot + "/${relativePath}";
    mode = if relativePath == "grafana.ini" then "0640" else "0644";
    group = if relativePath == "grafana.ini" then "grafana" else "root";
    replaceExisting = true;
  });
in
{
  # System Manager targets existing systemd Linux distributions. It does not
  # own the kernel, bootloader, native packages, service data, or networking.
  nixpkgs.hostPlatform = "x86_64-linux";

  environment.etc = etcEntries;
}
