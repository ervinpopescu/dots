# dots

## What This Is

Cross-platform configuration repository managed by a pinned Nix flake. Home
Manager owns user configuration and development tools, and nix-darwin integrates
macOS. Active outputs support `lenovo`, `cloudtop`, `macbook`, `hp`, and
`aslan`. Cloudtop uses `ervinadrian` as its username and reads the invoking
account's existing `$HOME` under impure evaluation, and must never assume or
create `/home/ervin`.

## Installation

See `markdown/nix-migration.md` and `markdown/nix-operations.md`. The primary
entrypoint is `flake.nix`; Linux hosts use standalone Home Manager and macOS
uses nix-darwin. Encrypted secrets use sops-nix.

## Host configuration ownership

On `lenovo`, `hp`, `cloudtop`, and `macbook`, this repository owns both user
dotfiles and its tracked `system/` policy (`system/`, `system/arch/`, and
`system/macos/`). On `aslan` (`hetzner` profile), this repository is user-only
under both legacy chezmoi and Nix Home Manager: it owns user dotfiles
(`~/.config`, shell dotfiles, `~/bin`) and user systemd units
(`~/.config/systemd/user/*`), while `archnet-cfg` owns all `aslan`
system-level `/etc` files and system units (`/etc/systemd/system/*`).
`run_after_system-deploy.sh.tmpl` skips all system deployment when
`.is_hetzner` is true. Make changes in a dedicated worktree/branch, review the
diff, and preview with `chezmoi-dry-apply` or `system-deploy.sh --dry-run` (or
`hm-preflight` for Nix) before an approved deployment. Do not edit rendered
files in `$HOME`, `/etc`, or `/usr` directly, and do not apply an unreviewed
worktree.

> **Aslan apply hold:** `archnet-cfg` has consolidated `aslan`'s system-level
> `/etc` files and system units, and `dots` (including
> `migration/nix-home-manager`, with `nix/system/aslan.nix` and
> `system/hetzner/` removed) is user-only on `aslan`. However, `aslan` has
> not yet run `sudo ./deploy.sh --bootstrap` in `archnet-cfg`: verify that
> `sudo ./deploy.sh --bootstrap` has completed on `aslan`, and do not apply
> `dots` (`hm-switch` or `chezmoi apply`) on `aslan` until it has.

Application repositories own their application, static artifact, or service
definitions only where their own deployment contract says they do; they do not
install `aslan`'s host Nginx or `/etc` policy.

The Laura development Cloudflare CIDR include refresh remains the explicit
generated exception until a reviewed handoff. Its existing validation,
atomic-write, `nginx -t`, and rollback guards must remain intact; this
exception does not transfer installed Nginx ownership. Historical/manual Nginx
instructions in feature runbooks remain context and are not the active Aslan
deployment method.

## Repository Structure

- `nix/` - Home Manager, nix-darwin, and profile modules
- `dot_config/` - transitional source material for user configuration
- `dot_agents/` - shared global agent guidance
- `dot_pi/` - Pi configuration and private agent files
- `bin/` - user scripts for `$HOME/bin` (prefixed `executable_`)
- `system/` - transitional legacy system source material (`arch/` and `macos/`
  subtrees are conditionally applied; `.is_hetzner` / `aslan` skips system
  deployment because `archnet-cfg` owns Aslan `/etc`)
- `secrets/` - sops-nix encrypted secrets and instructions
- `flake.nix` - pinned multi-host entrypoint
- `pkgs` - transitional legacy package inventory
- `.chezmoi.toml.tmpl` - transitional chezmoi config template
- `.chezmoiignore` - transitional machine-conditional exclusions
- `markdown/` - documentation (features, profiles, ownership, migration,
  operations, keybinds, tree)

Preview legacy chezmoi changes with `chezmoi-dry-apply` or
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

New machine conditionals belong in Nix profile modules under `nix/`; do not add
new Go templates or chezmoi-only flags. Existing `.tmpl` files are transitional
source material and are removed as their destinations move to Home Manager.

## Conventions

- Do not kill the tmux server without approval.
- Keep non-main and feature branches in dedicated worktrees under
  `.worktrees/<branch-name>`; keep the primary checkout on `main`.
- Follow XDG Base Directory conventions.
- Git commits are GPG-signed with an SSH key, per `dot_config/git/config`.
- Use Catppuccin Mocha across tools, including zsh syntax highlighting, Qtile,
  and FZF.
- Pre-commit hooks run Black, ruff, shellcheck, shfmt, stylua, jq key sorting,
  gitleaks, and `tests/check_public_hygiene.py`.
- This repository is public on GitHub: never commit corporate author emails,
  internal hostnames/trackers, unencrypted local secrets, or unapproved skills
  (enforced locally by pre-commit and in CI via `tests/check_public_hygiene.py`).
- Never run `chezmoi add` on `.tmpl` files (it overwrites template logic with
  static content); use `chezmoi edit`.
- Validate Qtile config with `qtile check` before restarting or reloading Qtile.

## Known Issues / TODOs

- The Nix migration is staged. Do not delete the remaining chezmoi source
  material until all five profiles have been activated and verified.
- All user dotfiles across all five profiles are now owned by Home Manager
  (with Zsh, Qtile, and Aslan notify credentials loaded from runtime or
  sops-nix paths; see `secrets/README.md`).
