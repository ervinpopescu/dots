{
  config,
  lib,
  pkgs,
  profile,
  ...
}:
let
  capabilities = import ../../lib/profiles.nix { inherit profile; };
  template = import ../../lib/template.nix { inherit lib; };
  isDesktopLinux = capabilities.isLinux && !capabilities.isServer;
  isCloudtop = profile == "cloudtop";
  isLenovo = profile == "lenovo";

  qtileSecretFile = ../../../secrets/qtile.yaml;
  hasQtileSecret = isDesktopLinux && builtins.pathExists qtileSecretFile;

  alacrittyConfig = template.renderTemplate {
    conditions = {
      "eq .chezmoi.os \"darwin\"" = capabilities.isMacbook;
      ".is_macbook" = capabilities.isMacbook;
      ".is_cloudtop" = isCloudtop;
    };
  } (builtins.readFile ../../../dot_config/alacritty/alacritty.toml.tmpl);

  # Mirror dot_config/alacritty/alacritty.toml.tmpl as closely as Ghostty supports.
  ghosttyFontSize =
    if capabilities.isMacbook then
      "14"
    else if isCloudtop then
      "18"
    else
      "12";
  ghosttyFontFamily =
    if capabilities.isMacbook then "CaskaydiaMono Nerd Font Mono" else "CaskaydiaCove Nerd Font Mono";
  ghosttyConfig = ''
    # Mirrors alacritty.toml: Catppuccin Mocha, frameless maximized window,
    # non-blinking bar cursor, and matching font/keybindings.
    scrollback-limit = 10000000
    copy-on-select = clipboard
    cursor-style = bar
    cursor-style-blink = false
    mouse-hide-while-typing = true
    shell-integration-features = no-cursor,no-title
    ${lib.optionalString isCloudtop "command = zsh\n"}
    ${
      # Borderless macOS windows cannot enter native fullscreen; hide the titlebar instead.
      if capabilities.isMacbook then "macos-titlebar-style = hidden" else "window-decoration = none"
    }
    background-opacity = 0.95
    maximize = true
    window-padding-x = 10
    window-padding-y = 10
    ${lib.optionalString capabilities.isMacbook "macos-option-as-alt = true\n"}
    font-size = ${ghosttyFontSize}
    font-family = ${ghosttyFontFamily}

    background = #1e1e2e
    foreground = #cdd6f4
    cursor-color = #f5e0dc
    cursor-text = #1e1e2e
    selection-background = #f5e0dc
    selection-foreground = #1e1e2e

    palette = 0=#45475a
    palette = 1=#f38ba8
    palette = 2=#a6e3a1
    palette = 3=#f9e2af
    palette = 4=#89b4fa
    palette = 5=#f5c2e7
    palette = 6=#94e2d5
    palette = 7=#bac2de
    palette = 8=#585b70
    palette = 9=#f38ba8
    palette = 10=#a6e3a1
    palette = 11=#f9e2af
    palette = 12=#89b4fa
    palette = 13=#f5c2e7
    palette = 14=#94e2d5
    palette = 15=#a6adc8

    keybind = ctrl+shift+v=paste_from_clipboard
    keybind = ctrl+shift+c=copy_to_clipboard
    keybind = ctrl+zero=reset_font_size
    keybind = ctrl+equal=increase_font_size:1
    keybind = ctrl+minus=decrease_font_size:1
    keybind = kp_add=increase_font_size:1
    keybind = kp_subtract=decrease_font_size:1
    keybind = ctrl+n=new_window
    ${lib.optionalString capabilities.isMacbook "keybind = alt+enter=text:\\x1b[13;3u\n"}
  '';

  picomConfig = template.renderTemplate {
    conditions.".is_cloudtop" = isCloudtop;
  } (builtins.readFile ../../../dot_config/picom.conf.tmpl);

  qtileSettings = template.renderTemplate {
    conditions = {
      ".is_cloudtop" = isCloudtop;
      ".is_lenovo" = isLenovo;
      "or .is_cloudtop .is_lenovo" = isCloudtop || isLenovo;
    };
    values = {
      # OPENWEATHER_API_KEY is loaded from the runtime environment (via
      # zsh/env/secrets.zsh) rather than embedded in /nix/store.
      ".openweather_api_key | toJson" = "\"\"";
    };
  } (builtins.readFile ../../../dot_config/qtile/json/settings.json.tmpl);

  qtileKeys = template.renderTemplate {
    conditions = {
      ".is_cloudtop" = isCloudtop;
      "or .is_cloudtop .is_lenovo" = isCloudtop || isLenovo;
    };
  } (builtins.readFile ../../../dot_config/qtile/modules/keys.py.tmpl);

  xresources = template.renderTemplate {
    conditions.".is_lenovo" = isLenovo;
  } (builtins.readFile ../../../dot_config/X11/Xresources.tmpl);

  nwgbarConfig = lib.replaceStrings [ "{{ .chezmoi.homeDir }}" ] [ config.home.homeDirectory ] (
    builtins.readFile ../../../dot_config/nwg-launchers/nwgbar/bar.json.tmpl
  );

  rofiConfig = template.renderTemplate {
    conditions.".is_cloudtop" = isCloudtop;
  } (builtins.readFile ../../../dot_config/rofi/config.rasi.tmpl);

  rofiWallpapers = template.renderTemplate {
    conditions.".is_cloudtop" = isCloudtop;
  } (builtins.readFile ../../../dot_config/rofi/wallpapers.rasi.tmpl);

  spicetifyConfig = lib.replaceStrings [ "{{ .chezmoi.homeDir }}" ] [ config.home.homeDirectory ] (
    builtins.readFile ../../../dot_config/spicetify/config-xpui.ini.tmpl
  );

  vscodiumSettingsPath = "${config.xdg.configHome}/VSCodium/User/settings.json";
in
{
  sops = lib.optionalAttrs hasQtileSecret {
    age.keyFile = lib.mkDefault "${config.home.homeDirectory}/.config/sops/age/keys.txt";
    secrets."qtile/github-token".sopsFile = qtileSecretFile;
  };

  fonts.fontconfig.enable = capabilities.isLinux;

  home = {
    packages =
      lib.optionals capabilities.isDesktop (
        with pkgs;
        [
          alacritty
          (if capabilities.isMacbook then ghostty-bin else ghostty)
          wezterm
          (if capabilities.isMacbook then nerd-fonts.caskaydia-mono else nerd-fonts.caskaydia-cove)
        ]
      )
      ++ lib.optionals isDesktopLinux (
        with pkgs;
        [
          dunst
          libinput-gestures
          libnotify
          nwg-launchers
          picom
          playerctl
          (callPackage ../../packages/qtile.nix { })
          rofi
          spicetify-cli
          spotify
          vscodium
          xclip
          xdotool
          xmodmap
          xrdb
          xsetroot
          zathura
        ]
      )
      ++ lib.optionals (isDesktopLinux && !isCloudtop) [ pkgs.conky ];

    file = lib.optionalAttrs isCloudtop {
      ".chrome-remote-desktop-session".source = ../../../dot_chrome-remote-desktop-session;
    };
  };

  xdg.configFile =
    lib.optionalAttrs capabilities.isDesktop {
      "alacritty/alacritty.toml".text = alacrittyConfig;
      "ghostty/config".text = ghosttyConfig;
    }
    // lib.optionalAttrs isDesktopLinux {
      "Code/User/settings.json".source = config.lib.file.mkOutOfStoreSymlink vscodiumSettingsPath;
      "Code - OSS/User/settings.json".source = config.lib.file.mkOutOfStoreSymlink vscodiumSettingsPath;
      "X11/Xresources".text = xresources;
      "X11/xinitrc" = {
        source = ../../../dot_config/X11/executable_xinitrc;
        executable = true;
      };
      "nwg-launchers/nwgbar/bar.json".text = nwgbarConfig;
      "picom.conf".text = picomConfig;
      "qtile/firefox_themes/get_firefox_theme.py" = {
        source = ../../../dot_config/qtile/firefox_themes/executable_get_firefox_theme.py;
        executable = true;
      };
      "qtile/json/settings.json".text = qtileSettings;
      "qtile/modules/keys.py".text = qtileKeys;
      "qtile/scripts/qchanger.py" = {
        source = ../../../dot_config/qtile/scripts/executable_qchanger.py;
        executable = true;
      };
      "qtile/scripts/rofi_layout.py" = {
        source = ../../../dot_config/qtile/scripts/executable_rofi_layout.py;
        executable = true;
      };
      "qtile/scripts/set_spotify_size.py" = {
        source = ../../../dot_config/qtile/scripts/executable_set_spotify_size.py;
        executable = true;
      };
      "rofi/config.rasi".text = rofiConfig;
      "rofi/wallpapers.rasi".text = rofiWallpapers;
      "spicetify/config-xpui.ini".text = spicetifyConfig;
    }
    // lib.optionalAttrs (isDesktopLinux && !isCloudtop) {
      "conky/start_qtile.sh" = {
        source = ../../../dot_config/conky/executable_start_qtile.sh;
        executable = true;
      };
    }
    // lib.optionalAttrs hasQtileSecret {
      "qtile/github_token".source =
        config.lib.file.mkOutOfStoreSymlink
          config.sops.secrets."qtile/github-token".path;
    };
}
