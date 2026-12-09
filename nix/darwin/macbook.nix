_: {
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

  homebrew = {
    enable = true;
    # Keep cleanup disabled so manually installed formulae/casks are never
    # removed automatically during activation.
    onActivation.cleanup = "none";
    taps = [
      "olets/tap"
    ];
    # Cross-platform CLI/dev tools (bat, claude-code, cmake, delta, eza, fd,
    # fzf, gemini-cli, gh, go, just, lazygit, neovim, pi-coding-agent, python3,
    # ripgrep, shellcheck, tmux, wget, yq, zsh-completions) are owned by Home Manager.
    brews = [
      "actionlint"
      "ada-url"
      "asn"
      "chezmoi"
      "cloudflare-speed-cli"
      "coreutils"
      "csvtomd"
      "diffutils"
      "docker"
      "docker-buildx"
      "docker-clean"
      "docker-credential-helper"
      "dos2unix"
      "dust"
      "exif"
      "exiftool"
      "ffmpeg"
      "findutils"
      "gawk"
      "ghidra"
      "git-flow"
      "gnu-getopt"
      "gnu-indent"
      "gnu-sed"
      "gnu-tar"
      "grep"
      "herdr"
      "htop"
      "hyperfine"
      "imagemagick"
      "iproute2mac"
      "libraw"
      "llama.cpp"
      "lf"
      "markdownlint-cli2"
      # Matches the Herdr plugin manifest, so plugin builds reuse this binary.
      "memex"
      "models"
      "ncdu"
      {
        name = "nmap";
        args = [ "HEAD" ];
      }
      "nvm"
      "olets/tap/zsh-abbr"
      "ollama"
      "pandoc"
      "parallel"
      "pipx"
      "pkg-config-wrapper"
      "podman"
      "poppler"
      "prettier"
      "pv"
      "python-setuptools"
      "python-tk@3.11"
      "python@3.11"
      "python@3.12"
      "python@3.13"
      "showkey"
      "socat"
      "subversion"
      "swift-format"
      "tailscale"
      "telnet"
      "tesseract"
      "tesseract-lang"
      "testdisk"
      "tree"
      "uv"
      "watch"
      "winetricks"
      "xcodegen"
      "xdg-ninja"
      "zenity"
      "zplug"
    ];
    casks = [
      "alt-tab"
      "antigravity-cli"
      "codex"
      "docker-desktop"
      "flashspace"
      "font-caskaydia-mono-nerd-font"
      "gcloud-cli"
      "gitify"
      "homebrew-app"
      "jellyfin-media-player"
      "jordanbaird-ice"
      "karabiner-elements"
      "keepingyouawake"
      "macfuse"
      "mactex-no-gui"
      "middleclick"
      "opensuperwhisper"
      "sshfs-mac"
      "vlc"
      "wezterm"
    ];
  };
}
