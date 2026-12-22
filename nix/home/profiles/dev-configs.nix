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
  isLenovo = profile == "lenovo";

  gitConfig = template.renderTemplate {
    conditions = {
      ".is_cloudtop" = isCloudtop;
      ".is_hetzner" = capabilities.isServer;
    };
  } (builtins.readFile ../../../dot_config/git/config.tmpl);

  sshGithubConfig = template.renderTemplate {
    conditions = {
      "eq .chezmoi.os \"darwin\"" = capabilities.isMacbook;
      ".is_hetzner" = capabilities.isServer;
    };
  } (builtins.readFile ../../../private_dot_ssh/config.d/github.com.tmpl);

  lazygitConfig = lib.replaceStrings [ "{{ `" "` }}" ] [ "" "" ] (
    builtins.readFile ../../../dot_config/lazygit/config.yml.tmpl
  );

  tmuxConfig = template.renderTemplate {
    conditions.".has_battery" = capabilities.hasBattery;
  } (builtins.readFile ../../../dot_config/tmux/tmux.conf.tmpl);

  nvimConform = template.renderTemplate {
    conditions.".is_lenovo" = isLenovo;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/conform.lua.tmpl);

  nvimLang = template.renderTemplate {
    conditions."not .is_cloudtop" = !isCloudtop;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/lang.lua.tmpl);

  nvimLspconfig = template.renderTemplate {
    conditions.".is_cloudtop" = isCloudtop;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/lspconfig.lua.tmpl);

  nvimMason = template.renderTemplate {
    conditions.".is_cloudtop" = isCloudtop;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/mason.lua.tmpl);

  pythonrc = template.renderTemplate {
    conditions."or .is_lenovo .is_hp" = isLenovo || profile == "hp";
  } (builtins.readFile ../../../dot_config/pythonrc.tmpl);

  herdrMachines = lib.optionals (!capabilities.isServer) [
    {
      id = builtins.substring 0 32 (builtins.hashString "sha256" "herdr-machine:hetzner:pilot");
      label = "hetzner/pilot";
      target = "hetzner";
      session = "pilot";
      enabled = true;
    }
  ];

  herdrMachinesFile = pkgs.writeText "herdr-seed-machines.json" (builtins.toJSON herdrMachines);

  seedHerdrMachines = pkgs.writeShellApplication {
    name = "seed-herdr-machines";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.jq
    ];
    text = builtins.readFile ../../scripts/seed-herdr-machines.sh;
  };

  herdrPluginPins = pkgs.writeText "herdr-plugins.json" (
    builtins.readFile ../../data/herdr-plugins.json
  );
  syncHerdrPlugins = pkgs.writeShellApplication {
    name = "sync-herdr-plugins";
    runtimeInputs = with pkgs; [
      bash
      bun
      coreutils
      curl
      cargo
      gawk
      git
      gnugrep
      gnutar
      gnused
      gzip
      jq
      nodejs
      python3
      rustc
      stdenv.cc
      unzip
      xz
    ];
    text = builtins.readFile ../../scripts/sync-herdr-plugins.sh;
  };
in
{
  xdg.configFile = {
    "git/allowed_signers".source = ../../../dot_config/git/allowed_signers;
    "git/config".text = gitConfig;
    # reviewr only reads this file, so a read-only store link is safe.
    "herdr/plugins/config/persiyanov.reviewr/config.toml".source =
      ../../../dot_config/herdr/plugins/config/persiyanov.reviewr/config.toml;
    "lazygit/config.yml".text = lazygitConfig;
    "nvim/lua/plugins/conform.lua".text = nvimConform;
    "nvim/lua/plugins/lang.lua".text = nvimLang;
    "nvim/lua/plugins/lspconfig.lua".text = nvimLspconfig;
    "nvim/lua/plugins/mason.lua".text = nvimMason;
    "pythonrc".text = pythonrc;
    "tmux/tmux.conf".text = tmuxConfig;
  }
  // lib.optionalAttrs capabilities.isMacbook {
    # Herdr's nvim sidebar is vanilla unless this opts into the user's config.
    # Snacks.image then renders supported images through Ghostty's Kitty protocol.
    "herdr-nvim/config.toml".source = ../../../dot_config/herdr-nvim/config.toml;
  };

  home = {
    activation = {
      # Herdr rewrites config.toml itself (settings UI, reset-keys), so seed a
      # writable copy once instead of linking the read-only store file. An old
      # store symlink is replaced; an existing regular file is left untouched.
      seedHerdrConfig = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        herdr_config="''${XDG_CONFIG_HOME:-$HOME/.config}/herdr/config.toml"
        if [[ -L $herdr_config || ! -e $herdr_config ]]; then
          run mkdir -p "$(dirname "$herdr_config")"
          run rm -f "$herdr_config"
          run install -m 0644 ${../../../dot_config/herdr/config.toml} "$herdr_config"
        fi
      '';

      # Seed saved SSH machine profiles into Herdr's writable runtime catalog on
      # non-server hosts without clobbering existing entries or user edits.
      seedHerdrMachines = lib.mkIf (herdrMachines != [ ]) (
        lib.hm.dag.entryAfter [ "writeBoundary" ] ''
          herdr_default_state=${lib.escapeShellArg "${config.home.homeDirectory}/.local/state"}
          herdr_endpoints="''${XDG_STATE_HOME:-$herdr_default_state}/herdr/client/endpoints.json"
          if [[ -v DRY_RUN ]]; then
            ${seedHerdrMachines}/bin/seed-herdr-machines --dry-run "$herdr_endpoints" ${herdrMachinesFile}
          else
            ${seedHerdrMachines}/bin/seed-herdr-machines "$herdr_endpoints" ${herdrMachinesFile}
          fi
        ''
      );

      syncHerdrPlugins = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        herdr_bin=${lib.escapeShellArg (lib.getExe pkgs.herdr)}
        if [[ ! -x $herdr_bin ]]; then
          for candidate in "$HOME/.local/bin/herdr" /usr/local/bin/herdr /usr/bin/herdr; do
            if [[ -x $candidate ]]; then
              herdr_bin=$candidate
              break
            fi
          done
        fi
        if [[ ! -x $herdr_bin ]]; then
          echo "sync-herdr-plugins: herdr is unavailable; skipping plugin sync" >&2
        elif [[ -v DRY_RUN ]]; then
          HERDR_BIN="$herdr_bin" ${syncHerdrPlugins}/bin/sync-herdr-plugins --dry-run ${herdrPluginPins} || echo "sync-herdr-plugins: activation failed; continuing" >&2
        else
          HERDR_BIN="$herdr_bin" ${syncHerdrPlugins}/bin/sync-herdr-plugins ${herdrPluginPins} || echo "sync-herdr-plugins: activation failed; continuing" >&2
        fi
      '';
    };

    file.".ssh/config.d/github.com".text = sshGithubConfig;
  };
}
