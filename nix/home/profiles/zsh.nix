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
  isCloudtop = profile == "cloudtop";

  zshSecretFile = ../../../secrets/zsh.yaml;
  hasZshSecret = builtins.pathExists zshSecretFile;

  cloudtopSecretFile = ../../../secrets/cloudtop.yaml;
  hasCloudtopSecret = isCloudtop && builtins.pathExists cloudtopSecretFile;

  hasAnySecret = hasZshSecret || hasCloudtopSecret;

  zshConditions = {
    ".is_linux" = capabilities.isLinux;
    ".is_arch" = capabilities.isArch;
    ".is_cloudtop" = isCloudtop;
    ".is_macbook" = capabilities.isMacbook;
    ".is_hetzner" = capabilities.isServer;
    ".is_server" = capabilities.isServer;
    ".has_wayland" = capabilities.hasWayland;
    "not .is_cloudtop" = !isCloudtop;
    "not .is_server" = !capabilities.isServer;
    "not .is_macbook" = !capabilities.isMacbook;
    "or .is_cloudtop .is_macbook" = isCloudtop || capabilities.isMacbook;
    "eq .machine \"cloudtop\"" = isCloudtop;
    "ne .machine \"cloudtop\"" = !isCloudtop;
    "eq .chezmoi.os \"darwin\"" = capabilities.isMacbook;
    "ne .chezmoi.os \"darwin\"" = !capabilities.isMacbook;
    "and (not .is_cloudtop) (not .is_macbook)" = !isCloudtop && !capabilities.isMacbook;
    "hasKey . \"opensubtitles_username\"" = false;
  };

  zshValues = {
    ".fact_table" = "\${FACT_TABLE:-}";
  };

  renderZshText = template.renderTemplate {
    conditions = zshConditions;
    values = zshValues;
  };

  renderZshFile = path: renderZshText (builtins.readFile path);

  secretVarPrefixes = [
    "export OPENSUBTITLES_API_KEY="
    "export TSTRUCT_TOKEN="
    "export OPENWEATHER_API_KEY="
    "export FACT_TABLE="
  ];

  zshVarsWithoutSecrets = lib.concatStringsSep "\n" (
    builtins.filter (line: !(lib.any (prefix: lib.hasPrefix prefix line) secretVarPrefixes)) (
      lib.splitString "\n" (builtins.readFile ../../../dot_config/zsh/env/vars.zsh.tmpl)
    )
  );

  zshSecretsLoader = ''
    # Runtime and sops-nix managed secrets (mode 0600, never stored in /nix/store).
    if [[ -r "''${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.zsh" ]]; then
      source "''${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.zsh"
    fi
    if [[ -r "''${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.local.zsh" ]]; then
      source "''${ZDOTDIR:-$XDG_CONFIG_HOME/zsh}/env/secrets.local.zsh"
    fi
  '';

  zshVars = renderZshText zshVarsWithoutSecrets + "\n" + zshSecretsLoader;

  mkSecretExport =
    envVar: secretName:
    let
      secretPath = config.sops.secrets.${secretName}.path;
    in
    ''
      if [[ -r "${secretPath}" ]]; then
        export ${envVar}="$(< "${secretPath}")"
      fi
    '';

  zshSopsLoader = lib.concatStringsSep "\n" (
    [
      (mkSecretExport "OPENSUBTITLES_USERNAME" "zsh/opensubtitles-username")
      (mkSecretExport "OPENSUBTITLES_PASSWORD" "zsh/opensubtitles-password")
      (mkSecretExport "OPENSUBTITLES_API_KEY" "zsh/opensubtitles-api-key")
      (mkSecretExport "TSTRUCT_TOKEN" "zsh/tstruct-token")
    ]
    ++ lib.optional (!isCloudtop) (mkSecretExport "OPENWEATHER_API_KEY" "zsh/openweather-api-key")
  );

in
{
  home = {
    # Linux uses host /bin/zsh so /etc/zsh/zshenv and distro /etc/zsh/zshrc.d/* remain active without splitting system vs Nix zsh.
    packages = [ pkgs.zplug ] ++ lib.optional capabilities.isMacbook pkgs.zsh;

    sessionVariables.ZDOTDIR = "${config.xdg.configHome}/zsh";

    # Cloudtop's private shell helpers (sourced by .zshenv when present) are
    # decrypted from the chezmoi age file at activation, never via /nix/store.
    activation.decryptCloudtopZsh = lib.mkIf isCloudtop (
      lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
        (import ../../lib/age-activation.nix { inherit lib pkgs; }).decryptToHome {
          name = "cloudtop.zsh";
          source = ../../../dot_config/zsh/env/encrypted_private_cloudtop.zsh;
          target = "${config.xdg.configHome}/zsh/env/cloudtop.zsh";
          identity = "${config.xdg.configHome}/chezmoi/key.txt";
        }
      )
    );
  };

  systemd.user.sessionVariables = lib.mkIf capabilities.isLinux {
    ZDOTDIR = "${config.xdg.configHome}/zsh";
  };

  sops = lib.optionalAttrs hasAnySecret {
    age.keyFile = lib.mkDefault "${config.home.homeDirectory}/.config/sops/age/keys.txt";
    secrets =
      lib.optionalAttrs hasZshSecret (
        {
          "zsh/opensubtitles-username".sopsFile = zshSecretFile;
          "zsh/opensubtitles-password".sopsFile = zshSecretFile;
          "zsh/opensubtitles-api-key".sopsFile = zshSecretFile;
          "zsh/tstruct-token".sopsFile = zshSecretFile;
        }
        // lib.optionalAttrs (!isCloudtop) {
          "zsh/openweather-api-key".sopsFile = zshSecretFile;
        }
      )
      // lib.optionalAttrs hasCloudtopSecret {
        "cloudtop/fact-table".sopsFile = cloudtopSecretFile;
      };
  };

  xdg.configFile = {
    "zsh/.zshenv".source = ../../../dot_config/zsh/dot_zshenv;
    "zsh/.zprofile".text = renderZshFile ../../../dot_config/zsh/dot_zprofile.tmpl;
    "zsh/.zshrc".text = renderZshFile ../../../dot_config/zsh/dot_zshrc.tmpl;
    "zsh/env/aliases.zsh".text = renderZshFile ../../../dot_config/zsh/env/aliases.zsh.tmpl;
    "zsh/env/bookmarks.zsh".source = ../../../dot_config/zsh/env/bookmarks.zsh;
    "zsh/env/functions.zsh".text = renderZshFile ../../../dot_config/zsh/env/functions.zsh.tmpl;
    "zsh/env/path.zsh".text = renderZshFile ../../../dot_config/zsh/env/path.zsh.tmpl;
    "zsh/env/vars.zsh".text = zshVars;
    "zsh/files/abbreviations".text =
      renderZshFile ../../../dot_config/zsh/files/private_abbreviations.tmpl;
    "zsh/files/bookmarks".text = renderZshFile ../../../dot_config/zsh/files/bookmarks.tmpl;
    "zsh/rc/completions.zsh".text = renderZshFile ../../../dot_config/zsh/rc/completions.zsh.tmpl;
    "zsh/rc/hooks.zsh".source = ../../../dot_config/zsh/rc/hooks.zsh;
    "zsh/rc/keys.zsh".text = renderZshFile ../../../dot_config/zsh/rc/keys.zsh.tmpl;
    "zsh/rc/misc.zsh".text = renderZshFile ../../../dot_config/zsh/rc/misc.zsh.tmpl;
    "zsh/rc/opts.zsh".text = renderZshFile ../../../dot_config/zsh/rc/opts.zsh.tmpl;
    "zsh/rc/prompt.zsh".text = renderZshFile ../../../dot_config/zsh/rc/prompt.zsh.tmpl;
  }
  // lib.optionalAttrs capabilities.isArch {
    "zsh/rc/command_not_found_handler.zsh".text =
      renderZshFile ../../../dot_config/zsh/rc/command_not_found_handler.zsh.tmpl;
  }
  // lib.optionalAttrs hasZshSecret {
    "zsh/env/secrets.zsh".text = zshSopsLoader;
  }
  // lib.optionalAttrs hasCloudtopSecret {
    "zsh/env/secrets.local.zsh".text = mkSecretExport "FACT_TABLE" "cloudtop/fact-table";
  };
}
