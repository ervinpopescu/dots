{
  config,
  lib,
  pkgs,
  profile,
  ...
}:
let
  capabilities = import ../../lib/profiles.nix { inherit profile; };

  runtimeConfigPaths = [
    "nvim/lua/plugins/colorscheme.lua"
    "VSCodium/User/settings.json"
    "karabiner/karabiner.json"
  ]
  ++ lib.optionals (configEnabled "qtile") [
    "qtile/firefox_themes/firefox_theme.json"
    "qtile/json/config.json"
  ];

  staticSourceFilter =
    excludeExecutables: path: type:
    let
      name = builtins.baseNameOf path;
      pathString = toString path;
      isRuntimeConfig = lib.any (relative: lib.hasSuffix "/${relative}" pathString) runtimeConfigPaths;
    in
    (type == "directory" && name != "__pycache__")
    || (
      !isRuntimeConfig
      && !(excludeExecutables && lib.hasPrefix "executable_" name)
      && !lib.hasSuffix ".tmpl" name
      && !lib.hasPrefix "encrypted_" name
      && !lib.hasSuffix ".log" name
      && name != ".gitignore"
      && name != "focus_history.json"
    );

  staticConfigSource = builtins.path {
    path = ../../../dot_config;
    name = "dots-static-config-source";
    filter = staticSourceFilter true;
  };

  staticBinSource = builtins.path {
    path = ../../../bin;
    name = "dots-static-bin-source";
    filter = staticSourceFilter false;
  };

  staticConfig = pkgs.runCommand "dots-static-config" { } ''
    mkdir -p "$out"
    cp -R ${staticConfigSource}/. "$out/"
  '';

  staticBin = pkgs.runCommand "dots-static-bin" { } ''
    mkdir -p "$out"
    cp -R ${staticBinSource}/. "$out/"
  '';

  renderedBinSources = import ../../lib/rendered-bin.nix {
    inherit lib pkgs profile;
  };

  configEntries = builtins.readDir ../../../dot_config;
  binEntries = builtins.readDir ../../../bin;

  # Directories whose destinations are declared directly by dedicated Home
  # Manager modules (aslan.nix / dev-configs.nix / desktop.nix / zsh.nix)
  # rather than static copy.
  moduleManagedConfigEntries = [
    "alacritty"
    "Code"
    "Code - OSS"
    "git"
    "herdr"
    "herdr-nvim"
    "lazygit"
    "private_notify"
    "tmux"
    "zsh"
  ];

  desktopConfigEntries = [
    "alacritty"
    "Code"
    "Code - OSS"
    "dunst"
    "libinput-gestures.conf"
    "md-preview"
    "nwg-launchers"
    "qtile"
    "rofi"
    "spicetify"
    "VSCodium"
    "X11"
    "zathura"
  ];

  # Directories/files that only exist on the macOS profile.
  macbookConfigEntries = [
    "flashspace"
    "karabiner"
  ];

  macbookBinEntries = [
    "gen-image"
    "llm"
  ];

  desktopBinEntries = [
    "alacritty-nemo"
    "autostart.sh"
    "autostart-wl.sh"
    "birthday-notification.sh"
    "bookmarks.py"
    "bookmarkthis.py"
    "brightnessctl.sh"
    "bt-archnet.sh"
    "bt-bat.py"
    "change_theme.py"
    "change_wallpaper.sh"
    "check-qtile-version.sh"
    "dw-playground.sh"
    "generate_primary_wallpaper.py"
    "hide-show-bar.sh"
    "libinput-gestures-start.sh"
    "location.py"
    "lock_and_sleep.sh"
    "md-preview.py"
    "mediactl.sh"
    "mutevol.sh"
    "netspeed.sh"
    "network-text.sh"
    "orar.py"
    "password-window.py"
    "pkg_remove_fzf.sh"
    "qt_html.py"
    "qtilekeys.py"
    "reboot-to-win.sh"
    "rofi-wallpaper"
    "run_wall.sh"
    "run_wall_wl.sh"
    "search_phone.sh"
    "second_display.sh"
    "start-spotify.py"
    "suspend-toggle"
    "switch_windows_in_group.py"
    "systray_profile.py"
    "tail-qtile-log.sh"
    "teriyaki.sh"
    "transmission-open"
    "update-qtile.py"
    "volctl.sh"
    "volleyball.py"
    "wallpaper.sh"
    "wallpaper-wl.sh"
    "watcher.py"
  ];

  serverBinEntries = [
    "notify-alert.sh"
    "systemd-notify-failure.sh"
  ];

  isDesktopLinux = capabilities.isLinux && !capabilities.isServer;

  configEnabled =
    name:
    !lib.hasSuffix ".tmpl" name
    && !builtins.elem name moduleManagedConfigEntries
    && (name != "conky" || (isDesktopLinux && profile != "cloudtop"))
    && (name != "lf" || capabilities.isLinux)
    && (name != "npm" || capabilities.isMacbook)
    && (name != "systemd" || capabilities.isServer)
    && (name != "vim" || capabilities.isMacbook)
    && (capabilities.isMacbook || !builtins.elem name macbookConfigEntries)
    && (isDesktopLinux || !builtins.elem name desktopConfigEntries);

  binTarget = name: lib.removeSuffix ".tmpl" (lib.removePrefix "executable_" name);

  binEnabled =
    name:
    let
      target = binTarget name;
    in
    lib.hasPrefix "executable_" name
    && (capabilities.isServer || !builtins.elem target serverBinEntries)
    && (target != "battery-notification.py" || profile == "lenovo")
    && (target != "dismiss-keychain-prompts" || profile == "macbook")
    && (target != "calibre-books-sync" || profile == "macbook")
    && (capabilities.isMacbook || !builtins.elem target macbookBinEntries)
    && (target != "lfub" || capabilities.isLinux)
    && (target != "send_cmd_tmux.py" || profile == "cloudtop")
    && (isDesktopLinux || !builtins.elem target desktopBinEntries);

  configFiles = lib.listToAttrs (
    map (name: {
      inherit name;
      value = {
        source = "${staticConfig}/${name}";
        recursive = configEntries.${name} == "directory";
      };
    }) (lib.filter configEnabled (builtins.attrNames configEntries))
  );

  binFiles = lib.listToAttrs (
    map (name: {
      name = "bin/${binTarget name}";
      value = {
        source =
          if builtins.hasAttr name renderedBinSources then
            renderedBinSources.${name}
          else
            "${staticBin}/${name}";
        executable = true;
      };
    }) (lib.filter binEnabled (builtins.attrNames binEntries))
  );

  launchAgentEntries = builtins.readDir ../../../Library/LaunchAgents;

  # On-demand llama-server router LaunchAgent from Library/LaunchAgents/*.tmpl (Splash LaunchAgents live in macbook.nix).
  launchAgentFiles = lib.optionalAttrs capabilities.isMacbook (
    lib.listToAttrs (
      map (name: {
        name = "Library/LaunchAgents/${lib.removeSuffix ".tmpl" name}";
        value.text = lib.replaceStrings [ "{{ .chezmoi.homeDir }}" ] [ config.home.homeDirectory ] (
          builtins.readFile (../../../Library/LaunchAgents + "/${name}")
        );
      }) (builtins.attrNames launchAgentEntries)
    )
  );

  modelsPresets = lib.optionalAttrs capabilities.isMacbook {
    "models/presets.ini".text =
      lib.replaceStrings [ "{{ .chezmoi.homeDir }}" ] [ config.home.homeDirectory ]
        (builtins.readFile ../../../models/presets.ini.tmpl);
  };

  sshFiles = {
    ".ssh/config".source = ../../../private_dot_ssh/config;
    ".ssh/config.d/archnet".source = ../../../private_dot_ssh/config.d/archnet;
    ".ssh/config.d/lenovo".source = ../../../private_dot_ssh/config.d/lenovo;
  }
  // lib.optionalAttrs (!capabilities.isServer) {
    ".ssh/config.d/hetzner".source = ../../../private_dot_ssh/config.d/hetzner;
  };
  syncWritableJson = pkgs.writeShellApplication {
    name = "sync-writable-json";
    text = ''
      exec ${pkgs.python3}/bin/python3 ${../../scripts/sync-writable-json.py} "$@"
    '';
  };
in
{
  xdg.configFile =
    configFiles
    // lib.optionalAttrs capabilities.isLinux {
      "lf/cleaner" = {
        source = ../../../dot_config/lf/executable_cleaner;
        executable = true;
      };
      "lf/scope" = {
        source = ../../../dot_config/lf/executable_scope;
        executable = true;
      };
    };

  home.activation = {
    initializeSshControlDirectory = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      run ${pkgs.coreutils}/bin/install -d -m 0700 -- \
        ${lib.escapeShellArg "${config.home.homeDirectory}/.ssh"} \
        ${lib.escapeShellArg "${config.home.homeDirectory}/.ssh/cm"}
    '';

    initializeKarabinerConfig = lib.mkIf capabilities.isMacbook (
      lib.hm.dag.entryAfter [ "restoreLinkCommand" ] ''
        karabiner_file=${lib.escapeShellArg "${config.xdg.configHome}/karabiner/karabiner.json"}
        if [[ -v DRY_RUN ]]; then
          ${syncWritableJson}/bin/sync-writable-json --dry-run --seed-only "$karabiner_file" ${../../../dot_config/karabiner/karabiner.json}
        else
          ${syncWritableJson}/bin/sync-writable-json --seed-only "$karabiner_file" ${../../../dot_config/karabiner/karabiner.json}
        fi
      ''
    );

    initializeVSCodiumSettings = lib.mkIf isDesktopLinux (
      lib.hm.dag.entryBetween [ "protectLinkTargets" ] [ "writeBoundary" ] ''
        settings_file=${lib.escapeShellArg "${config.xdg.configHome}/VSCodium/User/settings.json"}
        if [[ ! -e "$settings_file" && ! -L "$settings_file" ]]; then
          settings_dir=$(dirname -- "$settings_file")
          $DRY_RUN_CMD mkdir -p -- "$settings_dir"
          if [[ ! -v DRY_RUN ]]; then
            settings_temporary=$(${pkgs.coreutils}/bin/mktemp \
              "$settings_dir/.settings.json.XXXXXX")
            ${pkgs.coreutils}/bin/install -m 0600 \
              ${../defaults/vscodium-settings.jsonc} "$settings_temporary"
            if ! ${pkgs.coreutils}/bin/ln -- "$settings_temporary" "$settings_file"; then
              if [[ ! -e "$settings_file" && ! -L "$settings_file" ]]; then
                ${pkgs.coreutils}/bin/rm -f -- "$settings_temporary"
                exit 1
              fi
            fi
            ${pkgs.coreutils}/bin/rm -f -- "$settings_temporary"
          fi
        fi
      ''
    );
  };

  home.file =
    binFiles
    // sshFiles
    // launchAgentFiles
    // modelsPresets
    // {
      ".jq".source = ../../../dot_jq;
      ".local/share/zsh/completions" = {
        source = ../../../private_dot_local/private_share/zsh/completions;
        recursive = true;
      };
    };
}
