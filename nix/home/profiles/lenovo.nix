{
  config,
  lib,
  pkgs,
  ...
}:
let
  secretFile = ../../../secrets/lenovo.yaml;
  hasSecret = builtins.pathExists secretFile;
  transmissionPackage = pkgs.transmission_4;
  transmissionTemplate = ../../data/transmission-settings.json;

  # Render settings.json as a regular mode 0600 file right before daemon
  # start so: (1) sops-nix.service has already decrypted the password,
  # (2) JSON encoding handles any characters safely, and (3) transmission's
  # own shutdown rewrite never clobbers a Home Manager symlink.
  renderTransmissionSettings = pkgs.writeShellScript "render-transmission-settings" ''
    set -euo pipefail
    umask 077
    config_dir="${config.xdg.configHome}/transmission-daemon"
    target="$config_dir/settings.json"
    secret_path=${lib.escapeShellArg config.sops.secrets."transmission/rpc-password".path}
    ${pkgs.coreutils}/bin/mkdir -p -- "$config_dir"
    tmp=$(${pkgs.coreutils}/bin/mktemp "$config_dir/.settings.json.XXXXXX")
    trap '${pkgs.coreutils}/bin/rm -f -- "$tmp"' EXIT
    password=$(<"$secret_path")
    ${pkgs.jq}/bin/jq --arg pw "$password" '.["rpc-password"] = $pw' \
      ${transmissionTemplate} >"$tmp"
    ${pkgs.coreutils}/bin/chmod 0600 "$tmp"
    ${pkgs.coreutils}/bin/mv -f -- "$tmp" "$target"
  '';
in
{
  imports = [
    ./desktop.nix
    ./fleet-worker.nix
    ./qtile-vnc.nix
  ];

  # The upstream installer owns the T3 Code server here.
  fleetWorker.t3Unit = "t3code.service";

  home.packages = [ transmissionPackage ];

  sops = lib.optionalAttrs hasSecret {
    age.keyFile = lib.mkDefault "${config.home.homeDirectory}/.config/sops/age/keys.txt";
    secrets."transmission/rpc-password" = {
      sopsFile = secretFile;
    };
  };

  systemd.user.services.transmission = lib.mkIf hasSecret {
    Unit = {
      Description = "Transmission daemon";
      After = [
        "network-online.target"
        "sops-nix.service"
      ];
      Wants = [ "sops-nix.service" ];
    };
    Service = {
      ExecStartPre = "${renderTransmissionSettings}";
      ExecStart = "${transmissionPackage}/bin/transmission-daemon --foreground --config-dir=${config.xdg.configHome}/transmission-daemon";
      Restart = "on-failure";
      RestartSec = 5;
    };
    Install.WantedBy = [ "default.target" ];
  };
}
