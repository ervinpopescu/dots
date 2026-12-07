{ ... }:
{
  nixpkgs.config.allowUnfree = true;

  # Append the repository's macOS XDG/ZDOTDIR setup into nix-darwin's managed
  # /etc/zshenv without clobbering nix-darwin's own Nix profile initialization.
  programs.zsh.shellInit = builtins.readFile ../../system/macos/etc/zshenv;

  system.primaryUser = "ervin";
  system.stateVersion = 5;

  users.users.ervin.home = "/Users/ervin";
}
