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
    runtimeInputs = lib.optional pkgs.stdenv.hostPlatform.isLinux pkgs.procps;
    text = ''
      exec ${pkgs.python3}/bin/python3 ${../../scripts/sync-writable-json.py} "$@"
    '';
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

  piGoogleApi = pkgs.writeShellApplication {
    name = "pi-google-api";
    text = ''
      exec ${pkgs.python3}/bin/python3 ${../../scripts/pi-google-api.py} "$@"
    '';
  };

  quotaWatchScript = ../../../private_dot_local/bin/executable_quota-watch;
  hasT3Cli = builtins.elem profile [
    "aslan"
    "lenovo"
  ];
  t3 = pkgs.callPackage ../../packages/t3-code.nix { };
in
lib.mkIf (profile != "cloudtop") {
  home = {
    packages = [
      syncT3Settings
      piGoogleApi
    ]
    ++ lib.optional hasT3Cli t3;

    activation.syncT3Settings = lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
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

    file = {
      # Non-login SSH commands do not inherit the Nix profile PATH.
      ".local/bin/t3" = lib.mkIf hasT3Cli {
        source = lib.getExe t3;
      };

      # Fixed port lives in executable_quota-watch (DEFAULT_SERVE_PORT).
      # GOOGLE_DAILY_USD uses the same default (50) as quota-startup.ts.
      "Library/LaunchAgents/local.quota-watch-http.plist" = lib.mkIf pkgs.stdenv.hostPlatform.isDarwin {
        text = lib.generators.toPlist { escape = true; } {
          Label = "local.quota-watch-http";
          ProgramArguments = [
            "${pkgs.python3}/bin/python3"
            "${quotaWatchScript}"
            "--serve"
          ]
          ++ lib.optionals (profile == "macbook") [
            "--peer"
            "aslan=http://127.0.0.1:17376/usage.json"
            "--peer-host"
            "127.0.0.1:17374"
            "--peer"
            "lenovo=http://127.0.0.1:17377/usage.json"
            "--peer-host"
            "127.0.0.1:17374"
          ];
          RunAtLoad = true;
          KeepAlive.SuccessfulExit = false;
          ThrottleInterval = 30;
          LowPriorityIO = true;
          Nice = 10;
          ProcessType = "Background";
          StandardOutPath = "${config.home.homeDirectory}/Library/Logs/quota-watch-http.log";
          StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/quota-watch-http.log";
        };
      };
    };
  };

  systemd.user.services = {
    # Lenovo runs t3code.service from the upstream installer on the same port.
    t3-serve = lib.mkIf (profile == "aslan") {
      Unit.Description = "T3 Code server";
      Service = {
        WorkingDirectory = "%h";
        Environment = [
          "T3CODE_HOME=${config.home.homeDirectory}/.t3"
          "PATH=${config.home.profileDirectory}/bin:%h/.local/bin:%h/bin:/usr/local/bin:/usr/bin"
        ];
        ExecStart = "${lib.getExe t3} serve --host 127.0.0.1 --port 3773";
        # Standalone serve prints a one-time admin pairing URL to stdout.
        StandardOutput = "null";
        StandardError = "journal";
        KillMode = "mixed";
        Restart = "on-failure";
        RestartSec = 5;
      };
      Install.WantedBy = [ "default.target" ];
    };

    quota-watch-http = lib.mkIf pkgs.stdenv.hostPlatform.isLinux {
      Unit.Description = "Google API budget HTTP source for T3 Code";
      Service = {
        ExecStart = "${pkgs.python3}/bin/python3 %h/.local/bin/quota-watch --serve";
        Restart = "on-failure";
        RestartSec = 10;
        Nice = 10;
        IOSchedulingClass = "idle";
      };
      Install.WantedBy = [ "default.target" ];
    };
  };
}
