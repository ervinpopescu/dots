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

  zshPluginGitPrompt = pkgs.fetchFromGitHub {
    owner = "woefe";
    repo = "git-prompt.zsh";
    rev = "c7f1d4dee4920cca4559c416a2b4c8a064dc9f45";
    hash = "sha256-dSy7uDOKPfDWi6RyQqWjjWUMjY/6OqF4usEm+ipGS6o=";
  };

  zshPluginTerraform = pkgs.fetchFromGitHub {
    owner = "macunha1";
    repo = "zsh-terraform";
    rev = "765393233a42ea4d854059a40b6ef6961132fd78";
    hash = "sha256-00fLxHX0WadJ1RXBfp8CVc377kxFmB2bZZjmRHuOZLQ=";
  };

  # Pinned plugin bundle built at Nix evaluation time to avoid zplug's
  # per-launch install/cache checks (python + cat subprocesses).
  zshPluginBundle = pkgs.runCommand "zsh-plugin-bundle" { } ''
    # compaudit rejects a completion folder whose parent others can write to,
    # as /nix/store is. So completions go one level down.
    mkdir -p "$out/completions"

    # Strip terraform.zsh's fallback compinit: rc/completions.zsh runs compinit
    # with our XDG dump path right after plugins load, so running it here caused
    # a duplicate compinit and polluted ~/.zcompdump.
    # Also strip its fpath line: it would add the bundle root again.
    sed -e '/^(( \$+functions\[compdef\] )) || {/,/^}/d' -e '/^fpath=/d' \
      "${zshPluginTerraform}/terraform.zsh" > "$out/terraform.zsh"
    ln -s "${zshPluginTerraform}/_terraform" "$out/completions/_terraform"

    cat > "$out/plugins.zsh" <<'EOF'
    zstyle ":omz:alpha:lib:git" async-prompt no

    # zsh-abbr configuration must be set before sourcing the plugin.
    # Keep ABBR_TMPDIR out of shared /tmp because zsh-abbr sources files from
    # it without checking ownership or permissions.
    export ABBR_TMPDIR=""
    () {
      local base
      local -A st
      if zmodload -F zsh/stat b:zstat 2>/dev/null; then
        for base in "''${XDG_RUNTIME_DIR:-}" "''${TMPDIR:-}" "''${XDG_CACHE_HOME:-}" "''${HOME:-}/.cache"; do
          base=''${base%/}
          [[ -n $base ]] || continue
          if zstat -L -H st -- "$base" 2>/dev/null \
            && (( (st[mode] & 8#170000) == 8#040000 && st[uid] == EUID && (st[mode] & 8#0022) == 0 )); then
            ABBR_TMPDIR="''${base}/zsh-abbr-''${UID}/"
            return 0
          fi
        done
        if [[ -n ''${HOME:-} ]]; then
          base=''${HOME%/}
          if [[ -n $base ]] && zstat -L -H st -- "$base" 2>/dev/null \
            && (( (st[mode] & 8#170000) == 8#040000 && st[uid] == EUID && (st[mode] & 8#0022) == 0 )); then
            ABBR_TMPDIR="''${base}/.cache/zsh-abbr-''${UID}/"
          fi
        fi
      else
        for base in "''${XDG_RUNTIME_DIR:-}" "''${TMPDIR:-}" "''${XDG_CACHE_HOME:-}" "''${HOME:-}/.cache"; do
          base=''${base%/}
          if [[ -n $base && $base != /tmp && $base != /var/tmp && ! -L $base && -d $base && -O $base ]]; then
            ABBR_TMPDIR="''${base}/zsh-abbr-''${UID}/"
            return 0
          fi
        done
      fi
    }
    export ABBR_USER_ABBREVIATIONS_FILE="$ZDOTDIR"/files/abbreviations

    fpath=(
      "${pkgs.zsh-completions}/share/zsh/site-functions"
      "${pkgs.zsh-abbr}/share/zsh/zsh-abbr/completions"
      "''${0:A:h}/completions"
      $fpath
    )

    # Queue compdef calls from plugins until rc/completions.zsh runs compinit,
    # also when a system compinit already ran: the next compinit drops its entries.
    typeset -ga _nix_deferred_compdefs
    compdef() { _nix_deferred_compdefs+=("''${(j: :)''${(q)@}}"); }

    source "${pkgs.zsh-history-substring-search}/share/zsh/plugins/zsh-history-substring-search/zsh-history-substring-search.plugin.zsh"
    source "${zshPluginGitPrompt}/git-prompt.zsh"
    source "${zshPluginGitPrompt}/examples/multiline.zsh"
    source "${pkgs.zsh-autosuggestions}/share/zsh/plugins/zsh-autosuggestions/zsh-autosuggestions.plugin.zsh"
    source "${pkgs.zsh-z}/share/zsh-z/zsh-z.plugin.zsh"
    source "''${0:A:h}/terraform.zsh"
    source "${pkgs.oh-my-zsh}/share/oh-my-zsh/lib/git.zsh"
    # The git plugin caches `git version` here, keyed on the selected Git.
    ZSH_CACHE_DIR="''${XDG_CACHE_HOME:-$HOME/.cache}/oh-my-zsh"
    [[ -d "$ZSH_CACHE_DIR" ]] || mkdir -p "$ZSH_CACHE_DIR"
    source "${pkgs.oh-my-zsh}/share/oh-my-zsh/plugins/git/git.plugin.zsh"
    source "${pkgs.zsh-fast-syntax-highlighting}/share/zsh/plugins/fast-syntax-highlighting/fast-syntax-highlighting.plugin.zsh"

    # Load zsh-abbr on the first Space or Enter so startup stays fast. ZLE
    # buffers typed input. .zshrc binds these wrappers after all key setup.
    _zsh_abbr_loaded=0
    _load_zsh_abbr() {
      (( _zsh_abbr_loaded )) && return 0
      [[ -n $ABBR_TMPDIR ]] || return 1
      _zsh_abbr_loaded=1
      # zsh-abbr chains to a user accept-line, which would recurse into the
      # lazy Enter wrapper.
      zle -A .accept-line accept-line
      source "${pkgs.zsh-abbr}/share/zsh/zsh-abbr/zsh-abbr.plugin.zsh"
      if (( $+widgets[abbr-expand-and-insert] )); then
        bindkey ' ' abbr-expand-and-insert
        bindkey '^ ' magic-space
      fi
    }
    _abbr_lazy_space() {
      _load_zsh_abbr
      if (( $+widgets[abbr-expand-and-insert] )); then
        zle abbr-expand-and-insert
      else
        zle self-insert
      fi
    }
    zle -N _abbr_lazy_space
    _abbr_lazy_accept() {
      _load_zsh_abbr
      if (( $+widgets[abbr-expand-and-accept] )); then
        zle abbr-expand-and-accept
      else
        zle .accept-line
      fi
    }
    zle -N _abbr_lazy_accept
    EOF

    {
      echo '# Pre-generated shell hooks (rebuilt when direnv or zoxide updates).'
      "${pkgs.direnv}/bin/direnv" hook zsh
      "${pkgs.zoxide}/bin/zoxide" init zsh
    } > "$out/hooks-init.zsh"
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
    "zsh/nix/plugins.zsh".source = "${zshPluginBundle}/plugins.zsh";
    "zsh/nix/hooks-init.zsh".source = "${zshPluginBundle}/hooks-init.zsh";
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
