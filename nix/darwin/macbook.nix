_:
let
  withExtras = false;
  extraBrews = [
    "actionlint"
    "asn"
    "cloudflare-speed-cli"
    "docker-clean"
    "dos2unix"
    "dust"
    "exif"
    "exiftool"
    "ffmpeg"
    "findutils"
    "gawk"
    "ghidra"
    "gnu-getopt"
    "gnu-indent"
    "gnu-sed"
    "gnu-tar"
    "grep"
    "imagemagick"
    "iproute2mac"
    "llama.cpp"
    "models"
    "ncdu"
    {
      name = "nmap";
      args = [ "HEAD" ];
    }
    "pandoc"
    "pipx"
    "podman"
    "poppler"
    "pv"
    "showkey"
    "socat"
    "subversion"
    "swift-format"
    "telnet"
    "tesseract-lang"
    "testdisk"
    "winetricks"
    "xcodegen"
    "xdg-ninja"
    "zenity"
  ];
  extraCasks = [
    "gitify"
    "homebrew-app"
    "jellyfin-media-player"
    "mactex-no-gui"
    "opensuperwhisper"
    "sshfs-mac"
    "vlc"
  ];
in
{
  nixpkgs.config.allowUnfree = true;

  # Keep flakes enabled in /etc/nix/nix.conf so root-run `sudo darwin-rebuild`
  # continues to work after nix-darwin takes over /etc/nix/nix.conf.
  nix.settings.experimental-features = [
    "nix-command"
    "flakes"
  ];

  # Append the repository's macOS XDG/ZDOTDIR setup into nix-darwin's managed
  # /etc/zshenv without clobbering nix-darwin's own Nix profile initialization,
  # and keep /etc/zshrc from overwriting HISTFILE or running an extra compinit.
  programs.zsh = {
    enableGlobalCompInit = false;
    histFile = "$XDG_STATE_HOME/zsh/history";
    shellInit = builtins.readFile ../../system/macos/etc/zshenv;
  };

  # Terminal-only sudo: the Touch ID sheet cannot appear in remote or
  # background (fast-user-switched) sessions, and sudo hangs waiting for it.
  security.pam.services.sudo_local.touchIdAuth = false;

  users.users.ervin.home = "/Users/ervin";

  # Do not enable system.keyboard hidutil remapping here: Karabiner-Elements
  # manages keyboard remapping via its own virtual HID driver and runtime-editable
  # ~/.config/karabiner/karabiner.json.
  system = {
    primaryUser = "ervin";
    stateVersion = 5;
    defaults = {
      NSGlobalDomain = {
        ApplePressAndHoldEnabled = false;
        AppleShowAllExtensions = true;
        InitialKeyRepeat = 15;
        KeyRepeat = 2;
        NSAutomaticCapitalizationEnabled = true;
        NSAutomaticPeriodSubstitutionEnabled = true;
      };
      dock = {
        autohide = true;
        mru-spaces = true;
        show-recents = false;
        tilesize = 46;
      };
      finder = {
        AppleShowAllFiles = true;
        FXPreferredViewStyle = "icnv";
        ShowPathbar = true;
        ShowStatusBar = false;
        _FXShowPosixPathInTitle = true;
      };
    };
  };

  # nix-darwin links only selected share/ paths into /etc/profiles; zplug is
  # sourced from there by .zshrc, so a fresh machine needs no Homebrew zplug.
  environment.pathsToLink = [ "/share/zplug" ];

  homebrew = {
    enable = true;
    # Keep cleanup disabled so manually installed formulae/casks are never
    # removed automatically during activation.
    onActivation.cleanup = "none";
    taps = [
      "incoai/tap"
      "olets/tap"
    ];
    # Only what this repository's config needs on a first setup. Cross-platform
    # CLI/dev tools and terminals are owned by Home Manager; set withExtras to
    # also install the personal, non-essential tools listed in extraBrews and
    # extraCasks.
    brews = [
      "chezmoi"
      # Pre-commit hooks run these with `language: system`.
      "markdownlint-cli2"
      "prettier"
      # Matches the Herdr plugin manifest, so plugin builds reuse this binary.
      "memex"
      # Sourced from /opt/homebrew by .zprofile and completions.zsh.
      "nvm"
      "olets/tap/zsh-abbr"
      # Run by the splash launchd agent in nix/home/profiles/macbook.nix.
      "incoai/tap/splash"
      # Called by ~/bin scripts that Home Manager installs: coreutils (nproc)
      # and parallel by convert_raw_to_jpg.sh, tree by dots-dir-tree.sh, and
      # watch by watch-runs.
      "coreutils"
      # Shadows /usr/bin/diff; the zsh diff alias passes GNU-only flags.
      "diffutils"
      "parallel"
      "tree"
      "watch"
    ]
    ++ (if withExtras then extraBrews else [ ]);
    casks = [
      "alt-tab"
      "docker-desktop"
      "flashspace"
      "gcloud-cli"
      "jordanbaird-ice"
      "karabiner-elements"
      "keepingyouawake"
      "middleclick"
      # Client for the qtile-vnc session; Screen Sharing refuses a VNC server
      # without a password.
      "tigervnc"
    ]
    ++ (if withExtras then extraCasks else [ ]);
  };
}
