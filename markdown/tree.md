# Repository Structure

```text
dots/                              # Nix/Home Manager source directory
├── flake.nix                      # pinned Nix/Home Manager entrypoint
├── nix/                           # reusable Home Manager, Darwin, and System Manager modules
│   ├── bootstrap.sh               # curl-able Nix installer + repo bootstrapper
│   ├── completions/               # shell completions for hm-* and darwin-switch wrappers
│   ├── home/profiles/             # shared and host-specific user profiles
│   ├── lib/                       # profile flags, pure-Nix template renderer, age & HM safety tools
│   ├── scripts/                   # executable Home Manager, bootstrap, and parity workflows
│   ├── darwin/                    # Apple Silicon nix-darwin integration
│   └── system/                    # Aslan System Manager module
├── secrets/                       # sops-nix encrypted secrets and instructions
├── .chezmoi.toml.tmpl             # transitional legacy config (to be removed)
├── .chezmoiignore                 # transitional legacy exclusions
├── .markdownlint.yaml             # markdownlint configuration
├── .pre-commit-config.yaml        # code quality hooks (black, isort, ruff, stylua, shellcheck...)
├── AGENTS.md                      # repository agent instructions
├── LICENSE
├── README.md
├── SESSION.md                     # local session context and deferred notes
├── pkgs                           # transitional legacy package inventory
├── ruff.toml                      # ruff linter configuration
├── run_after_system-deploy.sh.tmpl # post-apply system file deployment hook
├── run_onchange_install-deps.sh.tmpl # dependency installation hook
├── secrets.age                    # age-encrypted secrets archive
│
├── bin/                           # -> $HOME/bin (user scripts)
│   ├── *.py                       # Python utilities (wallpaper, theme, bt-bat, pop-report...)
│   ├── *.sh                       # Shell utilities (run_wall, filesizes, git-status...)
│   └── *.tmpl                     # Templated scripts (volctl.sh)
│
├── dot_agents/                    # -> $HOME/.agents
│   ├── AGENTS.md.tmpl             # global agent guidance (includes cloudtop.md.age on cloudtop)
│   ├── cloudtop.md.age            # age-encrypted cloudtop rules
│   └── skills/                    # shared agent skills (gws-docs, incremental-squash, nm-apply-amend...)
│
├── dot_claude/                    # -> $HOME/.claude
│   ├── executable_statusline.sh.tmpl # Claude Code statusline script
│   ├── private_settings.json.tmpl # Claude Code settings (0600)
│   └── symlink_CLAUDE.md.tmpl     # symlink to ~/.agents/AGENTS.md
│
├── dot_codex/                     # -> $HOME/.codex
│   └── hooks.json                 # Codex CLI session hooks
│
├── dot_config/                    # -> $HOME/.config
│   ├── alacritty/                 # Terminal emulator
│   ├── conky/                     # System monitor (Lua config)
│   ├── dunst/                     # Notification daemon
│   ├── git/                       # Git config (config.tmpl - cloudtop-conditional includeIf)
│   ├── herdr/                     # tmux-herdr configuration
│   ├── lazygit/                   # TUI git client
│   ├── lf/                        # Terminal file manager
│   ├── md-preview/                # Markdown preview CSS
│   ├── nvim/                      # Neovim (LazyVim-based)
│   │   └── lua/plugins/
│   │       └── lspconfig.lua.tmpl # LSP config (lemminx/Apigee only on cloudtop)
│   ├── nwg-launchers/             # nwgbar (powermenu)
│   ├── picom.conf.tmpl            # Compositor (xrender backend on cloudtop)
│   ├── qtile/                     # Unified Qtile window manager (X11 & Wayland)
│   │   ├── modules/               # Python modules (keys, groups, layouts, screens, hooks...)
│   │   ├── extras/widgets/        # Custom widget implementations
│   │   ├── json/                  # JSON-driven settings (settings, config, rules, matches)
│   │   └── themes/                # catppuccin.json, nord.json
│   ├── rofi/                      # App launcher themes
│   ├── spicetify/                 # Spotify client extensions
│   ├── tmux/                      # Terminal multiplexer
│   ├── VSCodium/                  # VSCodium settings (JSONC)
│   ├── X11/
│   │   └── Xresources.tmpl        # X resources
│   ├── zathura/                   # PDF viewer
│   └── zsh/                       # Zsh config (ZDOTDIR=$XDG_CONFIG_HOME/zsh)
│       ├── env/                   # Variables, aliases, functions, path
│       ├── rc/                    # Keys, opts, completions, prompt, hooks
│       ├── plugins/               # Zsh plugins
│       └── files/                 # Misc zsh files
│
├── dot_gemini/                    # -> $HOME/.gemini
│   ├── settings.json.tmpl         # Gemini CLI settings
│   └── symlink_GEMINI.md.tmpl     # symlink to ~/.agents/AGENTS.md
│
├── dot_pi/                        # -> $HOME/.pi
│   └── private_agent/             # Pi agent config (0700)
│       ├── AGENTS.md.tmpl         # Pi subagent, fallback, and worktree policy
│       ├── APPEND_SYSTEM.md.tmpl  # Pi orchestration system-prompt directive
│       ├── extensions/            # Pi TypeScript extensions (claude-status, quota-startup...)
│       ├── keybindings.json
│       ├── models.json.tmpl
│       └── settings.json.tmpl
│
├── private_dot_local/             # -> $HOME/.local
│   ├── bin/                       # executable_quota-watch
│   └── private_share/zsh/completions/ # zsh completion functions
│
├── private_dot_ssh/               # -> $HOME/.ssh (0700)
│   ├── config
│   └── config.d/                  # host-specific SSH configs
│
├── system/                        # Transitional system sources and Aslan System Manager inputs (legacy preview: chezmoi-dry-apply or system-deploy.sh -n)
│   ├── arch/                      # Remaining Arch-only legacy system configuration
│   │   └── etc/                   # pacman.conf, reflector.conf, zsh/zprofile
│   ├── etc/
│   │   └── zsh/zshenv             # Sets ZDOTDIR system-wide
│   ├── hetzner/                   # Aslan-only server configuration
│   │   └── etc/                   # Fail2ban, Grafana, Prometheus, SSH, sysctl, systemd overrides
│   ├── macos/
│   │   └── etc/zshenv             # macOS global zsh startup file
│   └── usr/lib/python3.11/        # Custom Python logging library
│
├── markdown/                      # Documentation
│   ├── archinstall.md             # Arch Linux installation guide
│   ├── features.md
│   ├── keybinds.md
│   ├── nix-migration.md            # Migration architecture and boundaries
│   ├── nix-operations.md           # Host activation and recovery runbook
│   ├── profiles.md                # Machine profile matrix and detection
│   ├── solux-migration.md         # Solux static hosting migration runbook
│   ├── tmux-herdr.md              # tmux-herdr design and architecture
│   ├── tree.md                    # This file
│   └── zero-trust-origin-lockdown.md # Hetzner origin lockdown runbook
│
└── tests/                         # Unit and regression test suites
```
