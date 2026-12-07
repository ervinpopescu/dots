{
  lib,
  pkgs,
  profile,
  hmTools,
  ...
}:
let
  capabilities = import ../../lib/profiles.nix { inherit profile; };

  # Upstream completion scripts query the CLI at runtime (`nix __complete`),
  # so they complete whichever nix/home-manager the host actually runs.
  upstream = {
    inherit (pkgs) nix;
    home-manager = hmTools.homeManagerPackage;
  };

  ownCommands = [
    "hm-switch"
    "hm-preflight"
    "hm-restore-backups"
  ]
  ++ lib.optional capabilities.isMacbook "darwin-switch";

  # Each shell auto-loads these user directories without rc changes:
  # zsh via the fpath entry in rc/completions.zsh, bash-completion via
  # $XDG_DATA_HOME/bash-completion/completions, fish via ~/.config/fish.
  upstreamFiles = lib.concatMapAttrs (command: package: {
    ".local/share/zsh/completions/_${command}".source =
      "${package}/share/zsh/site-functions/_${command}";
    ".local/share/bash-completion/completions/${command}".source =
      "${package}/share/bash-completion/completions/${command}";
    ".config/fish/completions/${command}.fish".source =
      "${package}/share/fish/vendor_completions.d/${command}.fish";
  }) upstream;

  ownFiles = {
    ".local/share/zsh/completions/_hm-tools".source = ../../completions/_hm-tools;
  }
  // lib.listToAttrs (
    lib.concatMap (command: [
      {
        name = ".local/share/bash-completion/completions/${command}";
        value.source = ../../completions/hm-tools.bash;
      }
      {
        name = ".config/fish/completions/${command}.fish";
        value.source = ../../completions/fish + "/${command}.fish";
      }
    ]) ownCommands
  );
in
{
  home.file = upstreamFiles // ownFiles;
}
