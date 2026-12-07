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

  gitConfig =
    template.renderBlock
      {
        open = "{{ if .is_cloudtop -}}";
        close = "{{ end -}}";
        condition = isCloudtop;
      }
      (
        template.renderBlock {
          open = "{{ if .is_hetzner }}";
          elseTag = "{{ else }}";
          close = "{{ end }}";
          condition = capabilities.isServer;
        } (builtins.readFile ../../../dot_config/git/config.tmpl)
      );

  sshGithubConfig =
    template.renderBlock
      {
        open = "{{- if eq .chezmoi.os \"darwin\" }}";
        close = "{{- end }}";
        condition = capabilities.isMacbook;
      }
      (
        template.renderBlock {
          open = "{{- if .is_hetzner }}";
          close = "{{- end }}";
          condition = capabilities.isServer;
        } (builtins.readFile ../../../private_dot_ssh/config.d/github.com.tmpl)
      );

  lazygitConfig = lib.replaceStrings [ "{{ `" "` }}" ] [ "" "" ] (
    builtins.readFile ../../../dot_config/lazygit/config.yml.tmpl
  );

  tmuxConfig =
    template.renderBlock
      {
        open = "{{ if .has_battery }}";
        close = "{{ end }}";
        condition = capabilities.hasBattery;
      }
      (
        template.renderBlock {
          open = "{{ if .has_battery -}}";
          close = "{{ end -}}";
          condition = capabilities.hasBattery;
        } (builtins.readFile ../../../dot_config/tmux/tmux.conf.tmpl)
      );

  nvimConform = template.renderBlock {
    open = "{{ if .is_lenovo }}";
    close = "{{ end }}";
    condition = isLenovo;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/conform.lua.tmpl);

  nvimLang = template.renderBlock {
    open = "{{- if not .is_cloudtop }}";
    close = "{{- end }}";
    condition = !isCloudtop;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/lang.lua.tmpl);

  nvimLspconfig = template.renderBlock {
    open = "{{ if .is_cloudtop -}}";
    close = "{{ end -}}";
    condition = isCloudtop;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/lspconfig.lua.tmpl);

  nvimMason = template.renderBlock {
    open = "{{- if .is_cloudtop }}";
    elseTag = "{{- else }}";
    close = "{{- end }}";
    condition = isCloudtop;
  } (builtins.readFile ../../../dot_config/nvim/lua/plugins/mason.lua.tmpl);

  pythonrc = template.renderBlock {
    open = "{{ if or .is_lenovo .is_hp -}}";
    close = "{{ end -}}";
    condition = isLenovo || profile == "hp";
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
in
{
  xdg.configFile = {
    "git/allowed_signers".source = ../../../dot_config/git/allowed_signers;
    "git/config".text = gitConfig;
    "herdr/config.toml".source = ../../../dot_config/herdr/config.toml;
    "lazygit/config.yml".text = lazygitConfig;
    "nvim/lua/plugins/conform.lua".text = nvimConform;
    "nvim/lua/plugins/lang.lua".text = nvimLang;
    "nvim/lua/plugins/lspconfig.lua".text = nvimLspconfig;
    "nvim/lua/plugins/mason.lua".text = nvimMason;
    "pythonrc".text = pythonrc;
    "tmux/tmux.conf".text = tmuxConfig;
  };

  home = {
    activation = {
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
    };

    file.".ssh/config.d/github.com".text = sshGithubConfig;
  };
}
