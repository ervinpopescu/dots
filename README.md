# Home, sweet home

```text
       ██              ██
  ▄███▄██   ▄████▄   ███████   ▄▄█████▄
 ██▀  ▀██  ██▀  ▀██    ██      ██▄▄▄▄ ▀
 ██    ██  ██    ██    ██       ▀▀▀▀██▄
 ▀██▄▄███  ▀██▄▄██▀    ██▄▄▄   █▄▄▄▄▄██
   ▀▀▀ ▀▀    ▀▀▀▀       ▀▀▀▀    ▀▀▀▀▀▀
```

Cross-platform dotfiles for five machine profiles: `lenovo`, `cloudtop`,
`macbook`, `hp`, and `hetzner` (the `aslan` server hostname).
Managed with [chezmoi](https://www.chezmoi.io/), secrets age-encrypted, single branch.

**Stack:** Qtile · Zsh · Neovim (LazyVim) · Alacritty · Catppuccin Mocha

---

## Install

```bash
# 1. Install dependencies
pacman -S chezmoi age

# 2. Place age key (from backup / password manager)
mkdir -p ~/.config/chezmoi
cp /path/to/key.txt ~/.config/chezmoi/key.txt

# 3. Initialize — prompts for machine profile and secrets on first run
chezmoi init --source /path/to/this/repo

# 4. Preview, then apply
chezmoi-dry-apply            # preview both user dotfiles and system changes
chezmoi apply                # apply dotfiles and deploy system files
```

System files under `system/` (e.g. `/etc/zsh/zshenv`) are deployed automatically
via a post-apply script with `sudo` for non-`aslan` profiles (`lenovo`, `hp`,
`cloudtop`, and `macbook`, with `system/arch/` applied on Arch Linux and
`system/macos/` on macOS). On `aslan` (`hetzner` profile), `dots` is
user-only (managing user dotfiles and user systemd units under
`~/.config/systemd/user/*`), and `run_after_system-deploy.sh.tmpl` skips all
system deployment.

All `aslan` system-level `/etc` files, system systemd units, `/etc/nginx`, and
`/www/data` live in the
[archnet-cfg repository](https://github.com/ervinpopescu/archnet-cfg), which is
the single reviewed deployment owner for `aslan` system configuration. See
[`markdown/host-config-ownership.md`](./markdown/host-config-ownership.md) for
the ownership boundary, the Laura generated-CIDR exception, merge-hold order,
and the unmerged `migration/nix-home-manager` `nix/system/aslan.nix` conflict.

> **Merge hold:** Do not merge or apply the `aslan` user-only change until
> `archnet-cfg` has consolidated `aslan` system files and completed
> `sudo ./deploy.sh --bootstrap` on `aslan`. Make changes in a dedicated
> worktree, review them, and preview them with `chezmoi-dry-apply` or
> `system-deploy.sh --dry-run` before an approved deployment. Do not edit
> rendered files directly.

To preview pending changes safely without mutating `/etc`, modifying files, or
reloading services, run:

```bash
chezmoi-dry-apply
```

This single command previews both normal chezmoi user dotfile changes
(`chezmoi apply --dry-run --verbose`) and system configuration changes.

> **Warning:** Running `chezmoi apply --dry-run` or `chezmoi diff` alone
> **skips post-apply lifecycle hooks** (`run_after_system-deploy.sh.tmpl`).
> Running `chezmoi apply --dry-run` will therefore never preview system files
> under `/etc` or `/usr`. Always use `chezmoi-dry-apply` to safely inspect both
> user dotfiles and system changes together.

To preview system configuration changes alone, run:

```bash
system-deploy.sh --dry-run   # or: system-deploy.sh -n
```

Key dry-run safety features:

- **Worktree Source Detection:** When invoked from inside a git feature worktree,
  both `chezmoi-dry-apply` and `system-deploy.sh` automatically detect and use that
  worktree's source templates instead of falling back to the main configured chezmoi
  source path.
- **Fail-Closed Protection:** If `--dry-run` is requested but the target template
  lacks explicit dry-run capability headers (`SYSTEM_DEPLOY_CAPABILITIES`), execution
  aborts immediately with an error to prevent accidental live mutation.
- **Guarded Destructive Cleanup:** Decommissioned configurations and service removals
  are reported as `[dry-run] would remove ...` without deleting any files. Setting
  `DRY_RUN=1` in the environment also activates dry-run mode.

The `archnet-cfg` repository is the active reviewed deployment owner for all
`aslan` system-level `/etc` files, system systemd units, `/etc/nginx`, and
`/www/data`, as well as Hetzner installation, package bootstrap, and
service-data migration. On `aslan`, this repository manages only user dotfiles
and user systemd units (`~/.config/systemd/user/*`).

---

## Docs

- [Features](./markdown/features.md) — configs, tools, machine-specific behaviour
- [Profiles](./markdown/profiles.md) — profile detection, capabilities, and exclusions
- [Keybindings](./markdown/keybinds.md) — Qtile key reference
- [Directory tree](./markdown/tree.md) — repo layout explained
- [Arch install guide](./markdown/archinstall.md)

---

## Machine Profiles

| Profile    | Hostname | Platform / session      | Battery | Cursor |
| ---------- | -------- | ----------------------- | ------- | ------ |
| `lenovo`   | lenovo   | Linux / Qtile Wayland   | yes     | 24px   |
| `cloudtop` | cloudtop | Linux / Qtile X11 HiDPI | no      | 48px   |
| `macbook`  | prompted | macOS / native desktop  | yes     | n/a    |
| `hp`       | hp       | Linux / Qtile X11       | yes     | 48px   |
| `hetzner`  | aslan    | Linux / headless server | no      | n/a    |

The profiles are auto-selected for the `lenovo`, `cloudtop`, `hp`, and `aslan`
hostnames. `macbook` and unknown hosts use the profile prompt during
`chezmoi init`. See [Profiles](./markdown/profiles.md) for all capability flags
and machine-specific behavior.

---

## Code Quality

Pre-commit hooks run on every commit:

| Hook               | Covers                    |
| ------------------ | ------------------------- |
| black + isort      | Python (`bin/`, `qtile/`) |
| ruff               | Python linting + auto-fix |
| stylua             | Lua (`nvim/`)             |
| prettier           | JSON, YAML, CSS, Markdown |
| shellcheck + shfmt | Shell scripts (`bin/`)    |
| gitleaks           | Secret detection          |

```bash
pre-commit install        # install hooks
pre-commit run --all-files  # run manually
```
