# T3 Code preferences. T3 Code writes these files itself, so activation only
# adds missing keys (--fill): a value changed in the app wins over Git.
{
  config,
  lib,
  pkgs,
  profile,
  ...
}:
let
  data = ../../data/t3;
  read = path: lib.optionalAttrs (builtins.pathExists path) (lib.importJSON path);
  userdata = "${config.home.homeDirectory}/.t3/userdata";

  syncWritableJson = pkgs.writeShellApplication {
    name = "sync-writable-json";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.gawk
      pkgs.jq
    ]
    ++ lib.optional pkgs.stdenv.hostPlatform.isLinux pkgs.procps;
    text = builtins.readFile ../../scripts/sync-writable-json.sh;
  };

  fill = name: values: ''
    ${syncWritableJson}/bin/sync-writable-json \
      "''${t3_sync_flags[@]}" \
      --fill \
      ${lib.escapeShellArg "${userdata}/${name}"} \
      ${pkgs.writeText "t3-${name}" (builtins.toJSON values)}
  '';
in
{
  home.activation.syncT3Settings = lib.mkIf (profile != "cloudtop") (
    lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
      ''
        t3_sync_flags=()
        if [[ -v DRY_RUN ]]; then
          t3_sync_flags+=(--dry-run)
        fi
      ''
      + fill "settings.json" (read (data + "/settings.json") // read (data + "/settings-${profile}.json"))
      # Client settings exist only where the desktop app runs.
      + lib.optionalString (profile == "macbook") (
        fill "client-settings.json" (read (data + "/client-settings.json"))
      )
    )
  );
}
