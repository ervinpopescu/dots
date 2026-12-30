{
  config,
  lib,
  pkgs,
  ...
}:
let
  home = config.home.homeDirectory;
  ownedLaunchAgentLabels =
    map (name: lib.removeSuffix ".plist" (lib.removePrefix "Library/LaunchAgents/" name))
      (
        lib.filter (name: lib.hasPrefix "Library/LaunchAgents/" name && lib.hasSuffix ".plist" name) (
          builtins.attrNames config.home.file
        )
      );

  mkSplashPlist =
    {
      label,
      model,
      servedName,
      modelDir,
      draftModel,
      port,
      extraArgs,
      runAtLoad,
      logFile,
    }:
    lib.generators.toPlist { escape = true; } {
      Label = label;
      EnvironmentVariables.PATH = "/opt/homebrew/bin:/usr/bin:/bin";
      ProgramArguments = [
        "/opt/homebrew/bin/splash"
        "serve"
        "--model"
        model
        "--served-model-name"
        servedName
        "--announce-served-name"
        "--model-dir"
        modelDir
        "--draft-model"
        draftModel
      ]
      ++ extraArgs
      ++ [
        "--host"
        "127.0.0.1"
        "--port"
        port
        "--max-context"
        "128K"
        "--max-concurrent-requests"
        "1"
        "--state-format"
        "bf16"
        "--idle-release"
        "5m"
        "--max-cache-disk"
        "0"
        "--sampling-default"
        "temperature=0.6"
        "--sampling-default"
        "top_p=0.95"
        "--sampling-default"
        "top_k=20"
      ]
      ++ lib.optionals (servedName == "qwen4-35b-a3b") [
        "--sampling-default"
        "min_p=0.01"
      ]
      ++ [
        "--sampling-default"
        "presence_penalty=1.5"
        "--no-webui"
      ];
      RunAtLoad = runAtLoad;
      KeepAlive = false;
      ThrottleInterval = 30;
      StandardOutPath = logFile;
      StandardErrorPath = logFile;
    };

  mkT3TunnelPlist =
    {
      label,
      host,
      forwards,
      throttleInterval ? 30,
    }:
    lib.generators.toPlist { escape = true; } {
      Label = label;
      ProgramArguments = [
        "/usr/bin/ssh"
        "-NT"
        "-S"
        "none"
        "-o"
        "BatchMode=yes"
        "-o"
        "ExitOnForwardFailure=yes"
        "-o"
        "ConnectTimeout=10"
        "-o"
        "ServerAliveInterval=30"
        "-o"
        "ServerAliveCountMax=3"
      ]
      ++ lib.concatMap (forward: [
        "-L"
        forward
      ]) forwards
      ++ [ host ];
      KeepAlive = true;
      ThrottleInterval = throttleInterval;
    };
in
{
  imports = [ ./desktop.nix ];

  home = {
    activation = {
      reloadLaunchAgents = lib.hm.dag.entryAfter [ "restoreLinkCommand" ] ''
        NEW_GEN_PATH="''${newGenPath:-}" \
          ${pkgs.bash}/bin/bash ${../../scripts/reload-launch-agents.sh} \
          ${lib.escapeShellArgs ownedLaunchAgentLabels}
      '';

      buildCalibreBooksSync = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        source=${../../scripts/calibre-books-sync.swift}
        app=${lib.escapeShellArg "${home}/Applications/Calibre Books Sync.app"}
        app_parent=${lib.escapeShellArg "${home}/Applications"}
        stamp=${lib.escapeShellArg "${home}/Library/Caches/calibre-books-sync/launcher.sha256"}
        if ! /usr/bin/swiftc -version >/dev/null 2>&1 || [[ ! -x /usr/bin/codesign ]]; then
          echo "calibre-books-sync: Xcode command line tools unavailable; launcher build skipped" >&2
        else
          source_hash=$(/usr/bin/shasum -a 256 "$source" | /usr/bin/awk '{print $1}')
          old_hash=""
          [[ ! -r "$stamp" ]] || old_hash=$(<"$stamp")
          if [[ "$source_hash" != "$old_hash" || ! -x "$app/Contents/MacOS/calibre-books-sync" ]]; then
            if [[ -v DRY_RUN ]]; then
              echo "would build Calibre Books Sync.app"
            else
              /bin/mkdir -p "$app_parent" "$(/usr/bin/dirname "$stamp")"
              temporary=$(/usr/bin/mktemp -d "$app_parent/.calibre-books-sync.XXXXXX")
              temporary_app="$temporary/Calibre Books Sync.app"
              /bin/mkdir -p "$temporary_app/Contents/MacOS"
              if ! /usr/bin/swiftc -O -o "$temporary_app/Contents/MacOS/calibre-books-sync" "$source"; then
                /bin/rm -rf "$temporary"
                exit 1
              fi
              /bin/cat > "$temporary_app/Contents/Info.plist" <<'PLIST'
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0"><dict>
        <key>CFBundleIdentifier</key><string>local.calibre-books-sync</string>
        <key>CFBundleExecutable</key><string>calibre-books-sync</string>
        <key>CFBundleName</key><string>Calibre Books Sync</string>
        <key>LSUIElement</key><true/>
        </dict></plist>
        PLIST
              if ! /usr/bin/codesign --force --sign - --identifier local.calibre-books-sync "$temporary_app" \
                || ! /usr/bin/codesign --verify --deep --strict "$temporary_app"; then
                /bin/rm -rf "$temporary"
                exit 1
              fi
              previous="$temporary.previous.$$"
              if [[ -e "$app" ]]; then
                /bin/mv "$app" "$previous"
              fi
              if ! /bin/mv "$temporary_app" "$app"; then
                if [[ -e "$previous" ]]; then /bin/mv "$previous" "$app"; fi
                /bin/rm -rf "$temporary"
                exit 1
              fi
              /bin/rm -rf "$temporary"
              [[ ! -e "$previous" ]] || /bin/rm -rf "$previous"
              /bin/echo "$source_hash" > "$stamp"
              echo "Calibre Books Sync.app rebuilt; grant Full Disk Access again."
            fi
          fi
        fi
      '';

    };

    file = {
      # Give the environment link a stable endpoint across desktop restarts.
      # The Mac's own T3 server already listens on 3773.
      "Library/LaunchAgents/local.t3-aslan-tunnel.plist".text = mkT3TunnelPlist {
        label = "local.t3-aslan-tunnel";
        host = "hetzner";
        forwards = [
          "127.0.0.1:13773:127.0.0.1:3773"
          "127.0.0.1:17375:127.0.0.1:17375"
          "127.0.0.1:17376:127.0.0.1:17374"
        ];
      };

      # Separate tunnel so an offline Lenovo laptop never stops Aslan forwarding.
      "Library/LaunchAgents/local.t3-lenovo-tunnel.plist".text = mkT3TunnelPlist {
        label = "local.t3-lenovo-tunnel";
        host = "lenovo";
        forwards = [
          "127.0.0.1:13774:127.0.0.1:3773"
          "127.0.0.1:17377:127.0.0.1:17374"
        ];
        throttleInterval = 120;
      };

      "Library/LaunchAgents/local.calibre-books-sync.plist".text =
        lib.generators.toPlist { escape = true; }
          {
            Label = "local.calibre-books-sync";
            ProgramArguments = [
              "${home}/Applications/Calibre Books Sync.app/Contents/MacOS/calibre-books-sync"
            ];
            RunAtLoad = true;
            StartInterval = 3600;
            StandardOutPath = "${home}/Library/Logs/calibre-books-sync.log";
            StandardErrorPath = "${home}/Library/Logs/calibre-books-sync.log";
            LowPriorityIO = true;
            Nice = 10;
          };

      "Library/LaunchAgents/local.splash.qwen4.plist".text = mkSplashPlist {
        label = "local.splash.qwen4";
        model = "local/qwen4-35b-a3b";
        servedName = "qwen4-35b-a3b";
        modelDir = "${home}/models/qwen4-35b-a3b/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf";
        draftModel = "${home}/models/qwen4-35b-a3b/splash-dflash2";
        port = "8081";
        extraArgs = [
          "--mmproj"
          "${home}/models/qwen4-35b-a3b/mmproj-F16.gguf"
          "--lora"
          "${home}/models/lora/qwen4-heretic-v2-trial25"
          "--kv-format"
          "nvfp4"
        ];
        runAtLoad = false;
        logFile = "${home}/models/logs/splash.log";
      };

      "Library/LaunchAgents/local.splash.qwen36.plist".text = mkSplashPlist {
        label = "local.splash.qwen36";
        model = "local/qwen3.6-35b-a3b";
        servedName = "qwen3.6-35b-a3b";
        modelDir = "${home}/models/qwen36-35b-a3b/Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf";
        draftModel = "${home}/models/qwen36-35b-a3b/splash-dflash2";
        port = "8082";
        extraArgs = [ "--language-only" ];
        runAtLoad = false;
        logFile = "${home}/models/logs/splash-qwen36.log";
      };

      "models/local-models.json".source = ../../data/local-models.json;
    };
  };
}
