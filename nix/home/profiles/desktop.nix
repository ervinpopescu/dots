{
  config,
  lib,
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

  picomConfig = template.renderBlock {
    open = "{{- if .is_cloudtop }}";
    elseTag = "{{- else }}";
    close = "{{- end }}";
    condition = isCloudtop;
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

  xresources = template.renderBlock {
    open = "{{ if .is_lenovo }}";
    elseTag = "{{ else }}";
    close = "{{ end }}";
    condition = isLenovo;
  } (builtins.readFile ../../../dot_config/X11/Xresources.tmpl);

  nwgbarConfig = lib.replaceStrings [ "{{ .chezmoi.homeDir }}" ] [ config.home.homeDirectory ] (
    builtins.readFile ../../../dot_config/nwg-launchers/nwgbar/bar.json.tmpl
  );

  rofiConfig = template.renderBlock {
    open = "{{ if .is_cloudtop }}";
    elseTag = "{{ else }}";
    close = "{{ end }}";
    condition = isCloudtop;
  } (builtins.readFile ../../../dot_config/rofi/config.rasi.tmpl);

  rofiWallpapers = template.renderBlock {
    open = "{{ if .is_cloudtop }}";
    elseTag = "{{ else }}";
    close = "{{ end }}";
    condition = isCloudtop;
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

  home.file = lib.optionalAttrs isCloudtop {
    ".chrome-remote-desktop-session".source = ../../../dot_chrome-remote-desktop-session;
  };

  # Desktop application packages remain native during the staged cutover to
  # avoid pacman/Nix duplicate binaries, while their declarative config files
  # are managed here by Home Manager.
  xdg.configFile =
    lib.optionalAttrs capabilities.isDesktop {
      "alacritty/alacritty.toml".text = alacrittyConfig;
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
