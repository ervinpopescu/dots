# Nix migration

This repository is moving from chezmoi to a pinned Nix flake while keeping the
existing operating systems:

- Linux hosts remain on their current distributions.
- Home Manager owns user packages, dotfiles, development tools, and coding
  agents.
- nix-darwin integrates the MacBook system configuration.
- `archnet-cfg` owns all Aslan `/etc` files, system systemd units, `/etc/nginx`,
  and `/www/data`, as well as installation, bootstrap, disk/data migration, and
  other destructive setup.

The migration is intentionally staged. Do not activate a Home Manager output
until its destination has been reviewed and backed up. Use the
[Nix operations runbook](./nix-operations.md) for exact preflight, activation,
validation, and recovery commands.

## Outputs

```text
homeConfigurations.ervin@lenovo
homeConfigurations.ervinadrian@cloudtop
homeConfigurations.ervin@hp
homeConfigurations.ervin@aslan
homeConfigurations.ervin@macbook-apple-silicon

darwinConfigurations.macbook-apple-silicon
```

The MacBook output is Apple Silicon only. Linux output names refer to the
existing host/profile names; they do not imply NixOS.

## Bootstrap

Install Nix with flakes enabled using the official multi-user installer, or run
`nix/bootstrap.sh` / `just bootstrap`:

- When Nix (root or rootless) is already present, bootstrap proceeds without
  prompts.
- When Nix is missing, an interactive terminal prompts between `--root`
  (multi-user `/nix`, requires `sudo`, supports `--switch`) and `--rootless`
  (Linux-only static Nix in `~/.local/share/nix-rootless`, no `sudo`, dry-run
  previews and CLI). Non-interactive/agent runs must pass `--root`,
  `--rootless`, `--install-mode`, or `NIX_INSTALL_MODE`.
- Running `--switch` against a rootless chroot store prompts on a TTY or
  requires `--root --switch` (or `HM_ALLOW_CHROOT_STORE=1`) rather than running
  `sudo` silently.
- Profile auto-detection includes a Linux `USER=ervinadrian` fallback to
  `cloudtop`.

Then validate the committed flake:

```bash
nix flake check --impure --all-systems --no-build
```

`flake.lock` is committed and is the dependency pin. Do not update it during a
host migration; use a dedicated, reviewed dependency-update change instead.

## Home Manager

See the [Nix operations runbook](./nix-operations.md) for backup-aware first
activation and rollback. The short commands below are architecture examples,
not a substitute for its preflight checklist.

On Linux, review and switch with the flake's pinned Home Manager tools:

```bash
nix run .#hm-preflight -- ervin@lenovo
nix run .#hm-switch -- ervin@lenovo
```

Replace `lenovo` with `hp` or `aslan` on those hosts. Home Manager currently
owns the shared developer baseline, coding-agent configuration (Pi, Claude,
Codex, Gemini, skills, and `quota-watch`), all user dotfiles across all five
profiles (Git, SSH, LazyGit, tmux, Neovim, Zsh, Herdr, `pythonrc`, Qtile,
Cloudtop `.chrome-remote-desktop-session`, Aslan `notify/config.env`, picom,
rofi, Spicetify, Code/Code-OSS symlinks, Alacritty, conky, dunst, lf, VSCodium,
X11, zathura, and `~/bin`), and the Lenovo Transmission module. Desktop
application packages remain native during the staged cutover to avoid duplicate
pacman/Nix binaries.

Cloudtop uses `ervinadrian` as its username and targets the invoking account's
existing `$HOME`; it never assumes or creates `/home/ervin`. Its configuration
therefore requires impure evaluation:

```bash
nix run .#hm-preflight -- ervinadrian@cloudtop
nix run .#hm-switch -- ervinadrian@cloudtop
```

The wrappers add `--impure` automatically for the Cloudtop output.

Run this only as the intended Cloudtop account after confirming `$HOME` is its
actual existing home directory.

On macOS, use nix-darwin, which integrates the same Home Manager modules:

```bash
sudo nix --extra-experimental-features "nix-command flakes" run \
  --inputs-from . nix-darwin#darwin-rebuild -- switch --flake .#macbook-apple-silicon
darwin-switch --flake .#macbook-apple-silicon   # subsequent switches and rollbacks
```

Only Apple Silicon MacBook activation is currently supported.

## Aslan user-only ownership

On Aslan, `dots` and its `ervin@aslan` Home Manager profile are user-only:
they manage user dotfiles and user systemd units (`~/.config/systemd/user/*`),
while `archnet-cfg` owns all root-owned `/etc` files, system systemd units
(`/etc/systemd/system/*`), `/etc/nginx`, and `/www/data`. See
[Host configuration ownership](./host-config-ownership.md) for the ownership
boundary.

## Secrets

Encrypted secrets use sops-nix. The Lenovo Transmission password belongs in
`secrets/lenovo.yaml`, not in the Nix store or a plaintext template:

```bash
sops secrets/lenovo.yaml
```

The Home Manager Lenovo module enables Transmission only after that encrypted
file exists. Authentication, browser state, agent sessions, caches, and plugin
download trees remain runtime state and are not declaratively copied.

## Migration boundary

The legacy chezmoi files remain in the tree during the staged cutover so that
existing machines can be recovered. A destination must be excluded from
chezmoi immediately before Home Manager owns it; the final cleanup will remove
`.chezmoi.toml.tmpl`, `.chezmoiignore`, apply hooks, and `pkgs` only after all
five profiles have been activated and verified.
