# dots

## What This Is

Personal dotfiles managed with [chezmoi](https://www.chezmoi.io/). Go templates
provide machine-conditional configuration and age encryption protects secrets.
One branch supports five profiles: `lenovo`, `cloudtop`, `macbook`, `hp`, and
`hetzner` (`aslan`).

## Installation

```bash
chezmoi init --source /path/to/this/repo   # prompts for machine profile + secrets
chezmoi apply
```

## Host configuration ownership

This repository is the source of truth for its user dotfiles and host policy
under `system/`, including the tracked Aslan service units and package policy
overrides. Make changes in a dedicated worktree/branch, review the diff, and
preview with `chezmoi-dry-apply` or `system-deploy.sh --dry-run` before an
approved deployment. Do not edit the rendered files in `$HOME`, `/etc`, or
`/usr` directly, and do not apply an unreviewed worktree.

The installed host Nginx configuration and `/www/data` belong to
`archnet-cfg`, not this repository. Do not add Nginx vhosts, fragments, or
static pages here, and do not treat duplicated Grafana, SSH, Calibre,
Fail2ban, Prometheus, or systemd policy as permission to migrate or delete
one source without a separate reviewed ownership decision. Application
repositories own their application, static artifact, or service definitions
only where their own deployment contract says they do; they do not install
Aslan's host Nginx.

The Laura development Cloudflare CIDR include refresh remains the explicit
generated exception until a reviewed handoff. Its existing validation,
atomic-write, `nginx -t`, and rollback guards must remain intact; this
exception does not transfer installed Nginx ownership. Historical/manual Nginx
instructions in feature runbooks remain context and are not the active Aslan
deployment method.

Secrets are age-encrypted. Place the age key at
`~/.config/chezmoi/key.txt` before initialization.

## Repository Structure

- `dot_config/` - XDG config home (`$HOME/.config`) in chezmoi source layout
- `bin/` - user scripts for `$HOME/bin` (files prefixed `executable_`)
- `system/` - system configs for `/etc` and `/usr`, deployed by
  `run_after_system-deploy.sh.tmpl`; `arch/` and `hetzner/` subtrees are
  conditionally applied
- `dot_agents/` - shared global agent guidance
- `dot_pi/` - Pi configuration and private agent files
- `pkgs` - complete package list
- `.chezmoi.toml.tmpl` - machine detection, secrets, and age settings
- `.chezmoiignore` - machine-conditional file exclusions
- `markdown/` - feature, keybind, installation, and directory-tree documentation

Preview changes with `chezmoi-dry-apply` or
`system-deploy.sh --dry-run`. `chezmoi apply --dry-run` alone skips hooks, and
these wrappers detect the active worktree when run from one.

## Key Configurations

### Zsh (`dot_config/zsh/`)

The chain is `.zshenv` -> `env/*.zsh` (variables, aliases, functions,
bookmarks, and path), `.zshrc` -> plugins and `rc/*.zsh` modules (keys, options,
completions, prompt, and hooks), and `.zprofile` -> X on tty2 or Qtile Wayland
on tty3. `ZDOTDIR` is `$XDG_CONFIG_HOME/zsh`, set by `/etc/zsh/zshenv`, not
`$HOME`. Plugins use zplug, with `ZPLUG_HOME` selected by OS or machine.

### Qtile (`dot_config/qtile/`)

See `dot_config/qtile/AGENTS.md`. The entry point is `config.py`; a single
backend-aware modular Python config with JSON-driven settings supports both X11
and Wayland. Format with Black (line length 98) and isort (profile `black`).

### Tmux (`dot_config/tmux/`)

Single configuration file: `tmux.conf`.

### Neovim (`dot_config/nvim/`)

LazyVim-based configuration. The entry point is `init.lua`, Lua configuration
lives under `lua/`, and formatting uses `stylua.toml`.

## Templating

Files ending in `.tmpl` are Go templates rendered by chezmoi. Variables in
`.chezmoi.toml.tmpl` include machine flags (`is_lenovo`, `is_cloudtop`,
`is_macbook`, `is_hp`, `is_hetzner`, `is_server`, and `is_linux`) and secrets
(`opensubtitles_api_key`, `opensubtitles_username`, `opensubtitles_password`,
`tstruct_token`, and `openweather_api_key`). The
`encrypted_` prefix marks age-encrypted files; `private_` marks source
directories deployed with mode 0700.

## Conventions

- Do not kill the tmux server without approval.
- Keep non-main and feature branches in dedicated worktrees under
  `.worktrees/<branch-name>`; keep the primary checkout on `main`.
- Follow XDG Base Directory conventions.
- Git commits are GPG-signed with an SSH key, per `dot_config/git/config`.
- Use Catppuccin Mocha across tools, including zsh syntax highlighting, Qtile,
  and FZF.
- Pre-commit hooks run Black, ruff, shellcheck, shfmt, stylua, and jq key
  sorting.
- This repository is public on GitHub: never commit `@google.com` author emails
  or internal Google skills (`ship-swarm`, `buganizer-taskflow`).
- Never run `chezmoi add` on `.tmpl` files (it overwrites template logic with
  static content); use `chezmoi edit`.
- Validate Qtile config with `qtile check` before restarting or reloading Qtile.
