{
  config,
  hmTools,
  lib,
  pkgs,
  profile,
  ...
}:
let
  capabilities = import ../../lib/profiles.nix { inherit profile; };
  # Non-conflicting GNU coreutils absent from macOS /bin, /usr/bin, /sbin, and
  # /usr/sbin (excluding dir/dircolors/vdir, SELinux tools, realpath, stdbuf,
  # truncate, and macOS 15+ checksum tools). Keeps Apple BSD date, stat, cp,
  # chmod, and arch unshadowed while coreutils-prefixed provides g* binaries.
  darwinCoreutilsNoConflict = [
    "b2sum"
    "base32"
    "basenc"
    "factor"
    "hostid"
    "nproc"
    "numfmt"
    "pinky"
    "ptx"
    "shred"
    "shuf"
    "tac"
    "timeout"
  ];
  darwinCoreutilsUnprefixed = pkgs.runCommand "coreutils-darwin-unprefixed" { } ''
    mkdir -p "$out/bin"
    for cmd in ${lib.escapeShellArgs darwinCoreutilsNoConflict}; do
      test -x "${pkgs.coreutils}/bin/$cmd"
      ln -s "${pkgs.coreutils}/bin/$cmd" "$out/bin/$cmd"
    done
  '';
in
{
  programs.home-manager.enable = true;
  xdg.enable = true;

  home = {
    stateVersion = "25.11";

    packages =
      with pkgs;
      [
        bash
        bat
        curl
        eza
        fd
        fzf
        git
        git-lfs
        glow
        herdr
        hmTools.applyCommand
        hmTools.planCommand
        hmTools.restoreCollisions
        htop
        jq
        lf
        parallel
        ripgrep
        tmux
        tree
        watch
        wget
      ]
      ++ lib.optionals capabilities.isLinux [
        atool
        ffmpegthumbnailer
        file
        gnupg
        lynx
        mediainfo
        odt2txt
        poppler-utils
        ueberzugpp
      ]
      ++ lib.optionals (capabilities.hasBattery && capabilities.isLinux) [ acpi ]
      ++ lib.optionals capabilities.isServer [ openssh ]
      ++ lib.optionals capabilities.isMacbook [
        coreutils-prefixed
        darwinCoreutilsUnprefixed
        # Shadows /usr/bin/diff so the zsh diff alias can pass GNU-only flags.
        diffutils
        hmTools.darwinApplyCommand
        imagemagick
        vim
      ];

    activation = {
      checkLinkTargets = lib.mkForce (
        lib.hm.dag.entryBefore [ "writeBoundary" ] ''
          function checkNewGenCollision() {
            local newGenFiles
            newGenFiles="$(readlink -e "$newGenPath/home-files")"
            find "$newGenFiles" \( -type f -or -type l \) \
              -exec ${hmTools.checkCollisions}/bin/hm-check-collisions "$newGenFiles" {} +
          }

          checkNewGenCollision || exit 1
        ''
      );

      protectLinkTargets = lib.hm.dag.entryBetween [ "linkGeneration" ] [ "writeBoundary" ] ''
        export HM_LINK_ORIGINAL_PATH="$PATH"
        export HM_LINK_ACTIVATION_ID="hm-link-$(${pkgs.coreutils}/bin/date +%s)-$$-$RANDOM-$RANDOM"
        export PATH=${hmTools.safeLink}/bin:${hmTools.safeRemove}/bin:$PATH
        if [[ ! -v DRY_RUN && -z ''${HM_BACKUP_SESSION:-} ]]; then
          hm_backup_root="''${XDG_STATE_HOME:-$HOME/.local/state}/home-manager/collision-backups"
          ${pkgs.coreutils}/bin/mkdir -p -m 0700 -- "$hm_backup_root"
          HM_BACKUP_SESSION="$(${pkgs.coreutils}/bin/mktemp -d "$hm_backup_root/hm-auto-$(${pkgs.coreutils}/bin/date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
          export HM_BACKUP_SESSION
          export HM_BACKUP_ID="''${HM_BACKUP_SESSION##*/}"
          export HM_OWNED_BACKUP_SESSION=1
          unset hm_backup_root
        fi
      '';

      restoreLinkCommand =
        lib.hm.dag.entryBetween [ "copyApps" "onFilesChange" "reloadSystemd" ] [ "linkGeneration" ]
          ''
            export PATH="$HM_LINK_ORIGINAL_PATH"
            ${pkgs.coreutils}/bin/rm -rf -- \
              "''${XDG_STATE_HOME:-$HOME/.local/state}/home-manager/collision-backups/link-guards/$HM_LINK_ACTIVATION_ID"
            if [[ -n ''${HM_OWNED_BACKUP_SESSION:-} ]]; then
              if [[ ! -s "''${HM_BACKUP_SESSION:-}/manifest" ]]; then
                ${pkgs.coreutils}/bin/rm -rf -- "$HM_BACKUP_SESSION"
              fi
              unset HM_BACKUP_SESSION HM_BACKUP_ID HM_OWNED_BACKUP_SESSION
            fi
            if [[ ! -v DRY_RUN ]]; then
              managed_state="''${XDG_STATE_HOME:-$HOME/.local/state}/home-manager/collision-backups/active-managed-generation"
              ${pkgs.coreutils}/bin/mkdir -p -- "$(${pkgs.coreutils}/bin/dirname -- "$managed_state")"
              managed_state_temporary="$managed_state.$$"
              printf '%s\0' "$newGenPath" >"$managed_state_temporary"
              ${pkgs.coreutils}/bin/mv -f -- "$managed_state_temporary" "$managed_state"
            fi
            unset HM_LINK_ACTIVATION_ID HM_LINK_ORIGINAL_PATH
          '';
    };

    sessionVariables = {
      CARGO_HOME = "${config.xdg.dataHome}/cargo";
      EDITOR = "nvim";
      NPM_CONFIG_USERCONFIG = "${config.xdg.configHome}/npm/npmrc";
      RUSTUP_HOME = "${config.xdg.dataHome}/rustup";
      VISUAL = "nvim";
    };
  };
}
