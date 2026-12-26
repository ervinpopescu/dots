# T3 Code preferences. T3 Code writes these files itself, so activation only
# seeds missing files (--seed-missing). Use sync-t3-settings while T3 Code is
# stopped to fill missing keys into existing files.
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
  sharedSettings = read (data + "/settings.json") // read (data + "/settings-${profile}.json");
  t3SettingsFile = pkgs.writeText "t3-settings.json" (builtins.toJSON sharedSettings);
  t3ClientSettingsFile = pkgs.writeText "t3-client-settings.json" (
    builtins.toJSON (read (data + "/client-settings.json"))
  );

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

  runSync = mode: name: file: ''
    if ! ${syncWritableJson}/bin/sync-writable-json \
      "''${t3_sync_flags[@]}" \
      ${mode} \
      ${lib.escapeShellArg "${userdata}/${name}"} \
      ${file}; then
      echo "syncT3Settings: skipped ${name} (sync failed)" >&2
    fi
  '';

  syncT3Settings = pkgs.writeShellApplication {
    name = "sync-t3-settings";
    text = ''
      t3_sync_flags=("$@")
    ''
    + runSync "--fill" "settings.json" t3SettingsFile
    + lib.optionalString (profile == "macbook") (
      runSync "--fill" "client-settings.json" t3ClientSettingsFile
    );
  };
in
lib.mkIf (profile != "cloudtop") {
  home.packages = [ syncT3Settings ];

  home.activation.syncT3Settings = lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
    ''
      t3_sync_flags=()
      if [[ -v DRY_RUN ]]; then
        t3_sync_flags+=(--dry-run)
      fi
    ''
    + runSync "--seed-missing" "settings.json" t3SettingsFile
    # Client settings exist only where the desktop app runs.
    + lib.optionalString (profile == "macbook") (
      runSync "--seed-missing" "client-settings.json" t3ClientSettingsFile
    )
  );
}
