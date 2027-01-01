# Nix operations runbook

This is the operational guide for the staged migration from chezmoi. It applies
only to the existing operating systems; it does **not** install NixOS or replace
pacman, Homebrew, the kernel, bootloader, networking, or service data.

Read this document before any activation. Home Manager and nix-darwin refuse
many unsafe changes, but an activation still changes the target account or
host.

## Current ownership

| Area                                                                                                                                                                       | Current owner             | Notes                                                                                                                          |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| Shared CLI/developer packages                                                                                                                                              | Home Manager              | Explicit package baseline only; legacy `pkgs` is not imported.                                                                 |
| Pi, Claude, Codex, Gemini, shared agent instructions, skills, and `~/.local/bin/quota-watch`                                                                               | Home Manager              | Authentication, caches, sessions, Cloudtop Claude API key, and downloaded plugins remain runtime state.                        |
| Lenovo Transmission                                                                                                                                                        | Home Manager              | Only after the encrypted Lenovo secret is present.                                                                             |
| Aslan `/etc`, system units, `/etc/nginx`, and `/www/data`                                                                                                                  | `archnet-cfg`             | Outside `dots`; `dots` is user-only on Aslan (`~/.config`, `~/bin`, `~/.config/systemd/user/*`).                               |
| Git, SSH, LazyGit, tmux, Neovim, Zsh, Herdr, `pythonrc`, `npm`/`vim` (macOS), and `~/bin`                                                                                  | Home Manager              | Chezmoi ignores these destinations after the ownership handoff; Zsh secrets load from `secrets.zsh`.                           |
| Alacritty, Code/Code-OSS, conky, dunst, lf, nwg-launchers, picom, Qtile, rofi, Spicetify, systemd, VSCodium, X11, zathura, Cloudtop CRD session, Aslan `notify/config.env` | Home Manager              | Profile-filtered by OS/host; desktop packages themselves remain native during the staged cutover.                              |
| macOS `/etc/zshenv` (XDG and `ZDOTDIR` bootstrap)                                                                                                                          | nix-darwin                | Injected via `programs.zsh.shellInit` from `system/macos/etc/zshenv` without clobbering `nix-darwin` profile setup.            |
| Cloudtop account and home directory                                                                                                                                        | Existing Cloudtop account | The profile sets username `ervinadrian` and reads the activating account's `$HOME`; it never assumes or creates `/home/ervin`. |

Do not let chezmoi and Home Manager own the same destination. Immediately
exclude a destination from chezmoi when its Home Manager declaration is added.
Do not delete chezmoi metadata, apply hooks, or `pkgs` until all intended hosts
have completed the migration.

## Supported outputs

| Host     | Output                  | System           | Home path          | Special requirement                                       |
| -------- | ----------------------- | ---------------- | ------------------ | --------------------------------------------------------- |
| Lenovo   | `ervin@lenovo`          | `x86_64-linux`   | `/home/ervin`      | Transmission secret is optional until configured.         |
| Cloudtop | `ervinadrian@cloudtop`  | `x86_64-linux`   | activating `$HOME` | Every evaluation/build/switch needs `--impure`.           |
| HP       | `ervin@hp`              | `x86_64-linux`   | `/home/ervin`      | None.                                                     |
| Aslan    | `ervin@aslan`           | `x86_64-linux`   | `/home/ervin`      | User-only; `/etc` and system units live in `archnet-cfg`. |
| MacBook  | `macbook-apple-silicon` | `aarch64-darwin` | `/Users/ervin`     | Apple Silicon only.                                       |

There is no Intel MacBook output.

## Bootstrap and repository preparation

### One-command bootstrap

`nix/bootstrap.sh` (and `just plan` / `just apply`) automates the manual steps
below:

- When Nix (root or rootless) is already installed, it proceeds seamlessly with
  zero prompts (preferring host `/nix` over rootless `~/.local/share/nix-rootless`
  when both exist).
- When Nix is missing on an interactive terminal, it prompts to choose between:
  - `1) Root`: multi-user `/nix` via the official installer (requires `sudo`,
    supports `--apply`).
  - `2) Rootless`: static Nix CLI into `~/.local/share/nix-rootless` with
    `store = local://~/.local/share/nix-root` (Linux only, no `sudo`, suitable
    for dry-run previews and CLI tools).
- For non-interactive or agent runs when Nix is missing, pass `--root`,
  `--rootless`, `--install-mode root|rootless`, or set `NIX_INSTALL_MODE`.
- It enables `nix-command flakes` in `~/.config/nix/nix.conf`, clones this
  repository to `~/src/dots` (or reuses the checkout it runs from), and hands
  off to `nix run .#bootstrap` (or host-mode `dots-bootstrap.sh` on a rootless
  chroot store).
- Passing `--apply` (or running `just apply`) on a host with only rootless Nix
  never invokes `sudo` silently: it prompts for confirmation on a TTY, or
  requires `--root --apply` (or `HM_ALLOW_CHROOT_STORE=1` when `/nix/store` is
  persistently mounted).

```bash
# Interactive terminal: prompts for root vs rootless when Nix is missing
./nix/bootstrap.sh

# Non-interactive / piped runs: pass --root or --rootless explicitly
curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- --root
curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- --rootless
# Targets main by default (pass --branch main explicitly if needed).
```

From an existing checkout, run the host-aware step directly:

```bash
nix run .#bootstrap                    # detect profile, build, plan only
nix run .#bootstrap -- --apply         # then activate Home Manager / nix-darwin
nix run .#bootstrap -- --profile hp    # override detection
```

The profile comes from `--profile`, the existing chezmoi `machine` setting, the
host (`lenovo`, `hp`, `aslan`, `cloudtop`, or Apple Silicon for the MacBook), or
the Linux `USER=ervinadrian` Cloudtop fallback (pass `--profile` when none of
those match). Without `--apply` nothing is activated. Activation asks for
confirmation unless `--yes` is given. The first MacBook switch uses the
`darwin-rebuild` pinned in `flake.lock`; later applies use `darwin-apply`.
Take backups first as described in the steps below.

### Manual steps

1. Install Nix with flakes enabled using the official multi-user installer for
   the host.
2. Enable the required Nix experimental features persistently. On a
   multi-user installation, replace any existing `experimental-features` line
   with the required values, then restart the Linux daemon:

   ```bash
   sudo install -d -m 0755 /etc/nix
   sudo touch /etc/nix/nix.conf
   sudo sed -i -E \
     's/^[[:space:]]*experimental-features[[:space:]]*=.*/experimental-features = nix-command flakes/' \
     /etc/nix/nix.conf
   if ! sudo /usr/bin/grep -qE '^[[:space:]]*experimental-features[[:space:]]*=' /etc/nix/nix.conf; then
     printf '\nexperimental-features = nix-command flakes\n' | sudo tee -a /etc/nix/nix.conf
   fi
   sudo systemctl restart nix-daemon.service  # Linux only
   ```

   On macOS, use the same `/etc/nix/nix.conf` update and open a new shell; do
   not run the Linux `systemctl` command.

   On Arch, if the `nix` package is installed but `/nix/store` is missing,
   initialize the incomplete store once and enable the daemon at boot:

   ```bash
   sudo nix-store --init
   sudo systemctl enable --now nix-daemon.service
   ```

3. Confirm flakes work before continuing:

   ```bash
   nix --version
   nix flake --help >/dev/null
   nix config show | /usr/bin/grep '^experimental-features'
   ```

   As a temporary fallback only, pass
   `--extra-experimental-features 'nix-command flakes'` to every Nix command.

4. Clone this repository as the target user and enter it:

   ```bash
   git clone git@github.com:ervinpopescu/dots.git ~/src/dots
   cd ~/src/dots
   git switch main
   git pull --ff-only
   ```

5. Before changing a host, create an external backup or snapshot of its home
   directory and retain the existing chezmoi source and generated state.

The committed `flake.lock` is the dependency pin. Do **not** run `nix flake
update` during a host migration. Update inputs only in a dedicated change,
then run the checks below and commit both `flake.nix` and `flake.lock`.

## Preflight and Home Manager build

Run the standard checks from the repository. They evaluate configuration but do
not activate it:

```bash
nix flake check --all-systems --no-build
nix build '.#homeConfigurations."ervin@lenovo".activationPackage'
nix run .#hm-plan -- ervin@lenovo
```

`hm-plan` reports path-level `ADD`, `CHANGE`, `COLLISION`, and `REMOVE`
operations without activation. It intentionally does not print file contents by
default. To request unified text diffs, acknowledge that existing local files
may contain secrets:

```bash
nix run .#hm-plan -- ervin@lenovo --content
```

Substitute `lenovo` with `hp` or `aslan` for those Linux hosts. On Cloudtop,
first confirm that the target account has a real, existing home directory and
use impure evaluation:

```bash
test -n "$HOME" && test -d "$HOME"
printf 'Cloudtop target home: %s\n' "$HOME"
nix flake check --impure --all-systems --no-build
nix build --impure '.#homeConfigurations."ervinadrian@cloudtop".activationPackage'
```

On the Apple Silicon MacBook, build without activation:

```bash
nix build --no-link .#darwinConfigurations.macbook-apple-silicon.system
```

After the first successful switch, use `darwin-apply` from the installed profile.

## First Home Manager activation

Home Manager stops before changing anything when a managed file already exists.
The preferred response is to inspect that file and migrate any wanted settings.
After reviewing `hm-plan`, use the repository's pinned apply wrapper:

```bash
nix run .#hm-apply -- ervin@lenovo
```

The wrapper uses Home Manager's custom backup command rather than an unmanaged
`-b` suffix. Each collision is renamed with a unique identifier and recorded in
a NUL-safe manifest below
`$XDG_STATE_HOME/home-manager/collision-backups` (or
`~/.local/state/home-manager/collision-backups`). Backup contents remain in the
home directory and never enter the Nix store.

Cloudtop must run the same operation as its intended account. The wrapper adds
`--impure` automatically for `ervinadrian@cloudtop`:

```bash
test -n "$HOME" && test -d "$HOME"
nix run .#hm-plan -- ervinadrian@cloudtop
nix run .#hm-apply -- ervinadrian@cloudtop
```

If Nix uses a rootless chroot store (`store = ...` without a host `/nix`),
`just plan` (host dry-run) and `just plan <profile>` pre-build the activation
package in the outer host namespace before entering `nix run`, avoiding Linux's
nested-namespace build restriction. Direct `nix run .#hm-plan` cannot run an
inner `nix build` inside a diverted/chroot store and requires `--generation
<path>` from an outer `nix build --no-link --print-out-paths`. Passing `--apply`
to `just apply` or `nix/bootstrap.sh` on a rootless chroot store never runs
`sudo` silently: it prompts on an interactive TTY to install persistent
multi-user `/nix`, or requires `--root --apply` (or `HM_ALLOW_CHROOT_STORE=1`
when `/nix/store` is persistently mounted via `nix-user-chroot`); `hm-apply`
itself refuses activation on chroot stores so symlinks in `$HOME` do not dangle
once `nix` exits.

After each successful Linux activation, verify the managed commands and agent
files without changing authentication state:

```bash
command -v git zsh tmux nvim pi claude
systemctl --user status --no-pager
```

Every generation created by this repository defers collision restoration during
forward activation. The `hm-apply` process remains available across the
activation and explicitly requests restoration after a rollback, including when
rolling back to a generation that predates the hook. Restoration reads every
backup manifest and restores a backup only when its original path is absent. If
the preceding generation still manages that path—or any file now exists
there—the backup is retained and never overwrites it.

```bash
home-manager generations
nix run .#hm-apply -- ervin@lenovo --rollback
```

The first-ever Home Manager generation has no preceding generation, so it
cannot use generation rollback. To abandon Home Manager entirely, run its
interactive uninstall and then restore paths made absent by uninstall:

```bash
home-manager uninstall
hm-restore-backups
```

## Apple Silicon MacBook activation and rollback

First build and run `hm-plan` as above. The nix-darwin Home Manager module
uses the same manifest-recording backup command automatically; it does not use
the standalone `-b` option.

```bash
sudo nix --extra-experimental-features "nix-command flakes" run \
  --inputs-from . nix-darwin#darwin-rebuild -- \
  switch --flake .#macbook-apple-silicon
```

After bootstrap, use the installed wrapper for every apply and rollback:

```bash
darwin-apply --flake .#macbook-apple-silicon
sudo darwin-rebuild --list-generations
darwin-apply --rollback
```

The nix-darwin activation records the actual old and new Darwin system paths,
and `darwin-apply` runs restoration after the rebuild returns. The wrapper
therefore remains able to restore an eligible backup when the target generation
predates the restore hook. As on Linux, the first-ever generation has no earlier
generation to roll back to.

Confirm the current user remains `ervin` with home `/Users/ervin` before the
first switch. Do not use this output on an Intel Mac.

### Handing off migrated Homebrew CLI formulae

`homebrew.onActivation.cleanup` stays `"none"` so activation never uninstalls
existing Homebrew packages automatically. Because `dot_config/zsh/dot_zprofile.tmpl`
prepends `/opt/homebrew/bin` ahead of Nix profiles on `PATH`, old Homebrew copies
of migrated formulae keep winning on `PATH` until you uninstall them manually.

After switching to the Nix generation that owns `coreutils`, `diffutils`,
`parallel`, `tree`, `watch`, `prettier`, `markdownlint-cli2`, and
`olets/tap/zsh-abbr`, hand off in order:

1. Verify that the Nix profile already provides all replacement binaries before
   removing anything from Homebrew:

   ```bash
   darwin-apply --flake .#macbook-apple-silicon
   missing=0
   for cmd in \
     b2sum base32 basenc factor hostid nproc numfmt pinky ptx shred shuf tac timeout \
     gdate diff parallel tree watch prettier markdownlint-cli2; do
     if [ ! -x "/etc/profiles/per-user/$USER/bin/$cmd" ]; then
       echo "missing: $cmd" >&2
       missing=1
     fi
   done
   test "$missing" -eq 0
   ```

   If this check fails, stop here and do not uninstall any Homebrew formula.

2. Check each installed formula separately for remaining Homebrew dependents so
   only installed formulae with no dependents are queued for removal:

   ```bash
   migrated=(
     coreutils
     diffutils
     parallel
     tree
     watch
     prettier
     markdownlint-cli2
     olets/tap/zsh-abbr
   )
   removable=()
   for formula in "${migrated[@]}"; do
     if ! brew list --formula "$formula" >/dev/null 2>&1; then
       continue
     fi
     deps="$(brew uses --installed "$formula")" || {
       printf 'keep %s (brew uses failed)\n' "$formula" >&2
       continue
     }
     if [ -n "$deps" ]; then
       printf 'keep %s (required by: %s)\n' "$formula" "$(printf '%s' "$deps" | tr '\n' ' ')"
     else
       removable+=("$formula")
     fi
   done
   printf 'removable: %s\n' "${removable[*]}"
   ```

3. Uninstall only the installed formulae with no dependents, and remove the
   `olets/tap` tap once `olets/tap/zsh-abbr` is gone:

   ```bash
   if [ "${#removable[@]}" -gt 0 ]; then
     brew uninstall "${removable[@]}"
   fi
   if ! brew list --formula olets/tap/zsh-abbr >/dev/null 2>&1 \
     && brew tap | grep -qx 'olets/tap'; then
     brew untap olets/tap
   fi
   ```

4. Open a new login shell and confirm that removed formulae resolve from Nix
   while Apple BSD tools remain untouched:

   ```bash
   whence -p \
     b2sum base32 basenc factor hostid nproc numfmt pinky ptx shred shuf tac timeout \
     gdate diff parallel tree watch prettier markdownlint-cli2
   whence -p date stat cp chmod arch
   ```

   Every command whose formula was removed in step 3 must resolve under
   `/etc/profiles/per-user/$USER/bin` (not `/opt/homebrew/bin`). A formula kept
   in Homebrew because of remaining dependents is an expected exception and
   still resolves from `/opt/homebrew/bin` until you remove it. The second
   command must stay under `/bin` or `/usr/bin`, and `zsh-abbr` abbreviations
   must continue to expand in interactive Zsh.

## SSH connection reuse

Home Manager sets mode `0700` on `~/.ssh` and `~/.ssh/cm`. Repeated SSH commands to
the same destination, including `BatchMode` commands, can use the existing
connection for up to one hour after the last session closes. Use
`ssh -O check <host>` to check for a master. After a network drop, use
`ssh -O exit <host>` to close an existing master before you reconnect.

GitHub connections authenticate separately so Git can select a key for each
repository. For other destinations, use `ssh -S none` when a command needs
fresh authentication, a different forwarded agent, or a tunnel that must
close when that command exits. An existing master uses its own agent for
agent forwarding.

## Lenovo Transmission

Transmission is Lenovo-only. Before activation, install `sops` by a trusted
means and place the age private identity at:

```text
~/.config/sops/age/keys.txt
```

Create or edit the encrypted repository file:

```bash
sops secrets/lenovo.yaml
```

It must contain:

```yaml
transmission:
  rpc-password: replace-with-a-real-secret
```

Home Manager treats the Transmission settings symlink as a normal managed path,
so `hm-plan` reports any existing file before activation and the manifest
backup mechanism preserves a collision. The rendered secret remains in the
runtime sops directory rather than the Nix store. To deliberately adopt the
Nix-generated settings, stop Transmission, inspect the plan, and activate
with the repository wrapper:

```bash
systemctl --user stop transmission
nix run .#hm-plan -- ervin@lenovo
nix run .#hm-apply -- ervin@lenovo
```

Then validate:

```bash
stat -c '%a %n' ~/.config/transmission-daemon/settings.json
systemctl --user restart transmission
systemctl --user status --no-pager transmission
```

A settings file created by Home Manager has mode `600`. Confirm Transmission is
bound as configured and that no Aslan Transmission service, Nginx proxy, or
server configuration is reintroduced.

## T3 Code on Aslan

Home Manager installs the CLI and starts `t3-serve.service` as a user service.
Connect over SSH using the `hetzner` alias. T3 listens on `127.0.0.1:3773` and
keeps projects, sessions, and device credentials in `~/.t3`.

On the MacBook, `local.t3-aslan-tunnel` forwards `127.0.0.1:13773` to that
listener over SSH. Port 17375 carries an optional local usage page of the
server. Port 17376 forwards Aslan's `quota-watch` HTTP endpoint
(`127.0.0.1:17374`), which the MacBook's `local.quota-watch-http` agent reads
with `--peer` (sending `Host: 127.0.0.1:17374`) so
`http://127.0.0.1:17374/usage.json` combines active hosts' Google API spend
against their summed daily cap and sums requests against the shared daily
request limit. If the peer is unreachable or stale, `/usage.json` falls back to
local usage with its local cap and marks `aslan unavailable`. The Mac's own T3
server uses port 3773. Check the tunnel
with `launchctl list local.t3-aslan-tunnel` and `t3 environment list`. To
pair the Mac for the first time, run `t3 pair` on Aslan and then
`t3 environment link http://127.0.0.1:13773` on the Mac. Enter the one-time
code at the prompt. Keep pairing codes and provider credentials out of Git.

Check `systemctl --user status t3-serve.service` and `t3 --version` on Aslan.
The built-in `t3 service status` checks only the upstream installer's unit.
User lingering must be enabled for startup at boot and after logout. If an
SSH-launched server already owns the port on first activation, let its
agents finish, stop that server, then start the user unit.

Update the version and release checksum in `nix/packages/t3-code.nix` and
use the usual Home Manager plan and apply steps. Avoid `t3 up`, `t3 update`,
and `t3 service install` because Home Manager owns the unit and executable.

## T3 Code on Lenovo

Home Manager installs the same `t3` CLI (`~/.local/bin/t3`) as on Aslan, but
not the server unit. The upstream installer owns `t3code.service`, which
listens on `127.0.0.1:3773`. Do not add `t3-serve.service` here: both use the
same port. Check the server with `systemctl --user status t3code.service`.
Enable user lingering once on Lenovo so it runs without an active login:

```bash
sudo loginctl enable-linger ervin
```

On the MacBook, `local.t3-lenovo-tunnel` connects to the `lenovo` SSH alias and
forwards `127.0.0.1:13774` to `127.0.0.1:3773` and `127.0.0.1:17377` to
`127.0.0.1:17374`. It is separate from `local.t3-aslan-tunnel` and uses a
120-second `ThrottleInterval` because Lenovo is often offline. Load it once
after activation with
`launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/local.t3-lenovo-tunnel.plist`.

`local.quota-watch-http` reads `lenovo=http://127.0.0.1:17377/usage.json` with
`Host: 127.0.0.1:17374`. When Lenovo is offline (`lenovo unavailable`) or has
no Google API key (`lenovo off`), MacBook and Aslan totals and caps stay
unchanged. The daily USD total sums the caps of the active hosts that answer
(`$100` for two hosts at the `$50` default, `$150` for all three); daily
requests use the lowest shared limit.

To pair the MacBook, run `t3 pair` on Lenovo, then run
`t3 environment link http://127.0.0.1:13774` on the MacBook and enter the
one-time code. Keep pairing codes and URLs out of Git.

## Fleet worker tools

`nix/home/profiles/fleet-worker.nix` gives Aslan and Lenovo the same two
commands. The pinned tools stay off the normal `PATH`.

- `worker-env COMMAND [ARG...]` runs a command with the pinned developer tools
  first on `PATH`. It sets `CHROME_PATH`; in Playwright, set
  `launchOptions.executablePath` to `process.env.CHROME_PATH`.
- `worker-ready [--json]` checks the tools, free disk space, Chromium, and the
  T3 Code server. Exit codes: 0 ready, 1 not ready, 2 usage error. Monitors
  parse the JSON, so keep `schema` 1 compatible. Check names can contain only
  letters, digits, `_`, `.`, and `-`.

The `fleetWorker` options set the host differences: `t3Unit`,
`minFreeDiskGib`, and `maxIoPressure` (no `io` check if null).

## Aslan state bind mounts

Aslan keeps application state on the large native ext4 RAID1 data filesystem.
The filesystem layout and `/etc/fstab` remain distro-owned; `archnet-cfg`
manages Aslan's `/etc` and system units, while Home Manager manages only
`ervin`'s user environment. The following bind mounts prevent Minikube,
Docker, and containerd state from filling the root filesystem:

| Source on `/mnt/data`                   | Runtime path                        |
| --------------------------------------- | ----------------------------------- |
| `/mnt/data/system-state/minikube-ervin` | `/home/ervin/.local/share/minikube` |
| `/mnt/data/system-state/minikube-root`  | `/root/.minikube`                   |
| `/mnt/data/system-state/docker`         | `/var/lib/docker`                   |
| `/mnt/data/system-state/containerd`     | `/var/lib/containerd`               |

The persistent `/etc/fstab` entries are:

```fstab
/mnt/data/system-state/minikube-ervin /home/ervin/.local/share/minikube none bind,x-systemd.requires-mounts-for=/mnt/data/system-state/minikube-ervin 0 0
/mnt/data/system-state/minikube-root /root/.minikube none bind,x-systemd.requires-mounts-for=/mnt/data/system-state/minikube-root 0 0
/mnt/data/system-state/docker /var/lib/docker none bind,x-systemd.requires-mounts-for=/mnt/data/system-state/docker 0 0
/mnt/data/system-state/containerd /var/lib/containerd none bind,x-systemd.requires-mounts-for=/mnt/data/system-state/containerd 0 0
```

`x-systemd.requires-mounts-for` ensures `/mnt/data` is available before the
binds. Do not add `nofail`: starting a service against an empty fallback path on
`/` would create split state. Before changing these mounts, stop the Ervin user
Minikube unit, both Minikube VMs, Docker, and containerd; copy state with
`rsync -aHAXS --numeric-ids`; verify a dry run has no differences; and retain a
copy of `/etc/fstab` outside the edited path until validation succeeds.

QEMU runs as `libvirt-qemu`. The Aslan Home Manager profile grants that account
execute-only traversal ACLs on `$HOME/.local` and `$HOME/.local/share`; it does
not grant directory listing or file read access. Verify the final state with:

```bash
for path in \
  /home/ervin/.local/share/minikube \
  /root/.minikube \
  /var/lib/docker \
  /var/lib/containerd; do
  sudo findmnt "$path"
done
getfacl -cp ~/.local ~/.local/share
sudo docker info --format 'root={{.DockerRootDir}} images={{.Images}}'
systemctl --user status --no-pager minikube.service
sudo virsh list --all
```

The first migration recovered about 105 GiB on `/dev/md2`. Its rollback copy is
`/etc/fstab.before-state-bind-20260822151533`. The `prod` KVM disks opened from
the new bind mount after applying the ACL, but the existing two-node cluster did
not complete startup because its SSH handshake reset while the worker remained
off. It was left enabled but cleanly stopped; resolve that cluster-level issue
before treating Minikube as healthy.

## Claude skills

After installing the profile, Home Manager links skills from `~/.agents/skills/`
into `~/.claude/skills/` one directory at a time. This includes locally installed
skills at the next activation. Existing Claude copies and custom links take
precedence. Claude keeps its own synced content.
If a skill shadows a built-in command, rename its link in `~/.claude/skills/`.
Sync recognizes the alias and leaves the original command name free.

These links are created at activation, so they do not appear in `hm-plan`.
To preview the skill changes, run
`python3 nix/scripts/sync-claude-skills.py "$HOME" --dry-run`. The same command
without `--dry-run` refreshes just the skill links. Removing a shared skill
removes only its matching relative link on the next sync.

## T3 Code settings

`nix/data/t3/` holds the tracked T3 Code preferences: `settings.json` for every
host except Cloudtop, `settings-<profile>.json` for host differences, and
`client-settings.json` for the desktop app on the MacBook. Activation only
seeds missing files atomically without overwriting a concurrent T3 write, and
leaves existing files and symlinks untouched. Run `sync-t3-settings` while T3
Code desktop and server are stopped to fill missing keys into existing files.
A value that you change in the app wins, so a later change in Git does not
reach a host that already has the key. Remove the key from the live file (with
T3 Code stopped) to take the Git value. The repository is public: add only
preference keys, and add each one to the allowlist in
`tests/test_t3_settings.py`.

## Rust toolchains

Home Manager installs the pinned Nix `rustup` launcher, not a fixed Nix
`rustc`/`cargo` toolchain. Rustup manages its own toolchains, components, and
cargo-installed binaries as user runtime state; they remain outside Git and are
not deleted by Home Manager rollback.

After the first Home Manager activation, install the desired baseline:

```bash
rustup toolchain install stable
rustup default stable
rustup component add rustfmt clippy rust-analyzer
```

Use a project-specific `rust-toolchain.toml` when a project needs a different
compiler version. Do not run rustup commands from a Home Manager activation,
since they download mutable network state.

## Ongoing maintenance

For any intentional Nix change:

```bash
nix fmt
nix flake check --all-systems --no-build
```

For an intentional dependency update, work on a branch:

```bash
nix flake update
nix fmt
nix flake check --all-systems --no-build
git diff -- flake.nix flake.lock
```

Review package, service, and lockfile changes before committing. Existing
warnings about unavailable foreign build systems must be recorded, not
silently ignored; no activation should rely on a warning being harmless.

GitHub Actions (`.github/workflows/ci.yml`) runs the same gates on every pull
request and push to `main`: pytest, Bash, and Node suites; non-Nix pre-commit
hooks on changed files; `nixfmt --check`; and a full `nix flake check
--impure` build on both supported systems, `x86_64-linux` and `aarch64-darwin`,
which includes the `chezmoi-parity`, `rendered-shells`, and
`home-manager-backup-restore` checks. The Nix jobs restore the previous run's
`/nix/store` from the GitHub Actions cache. CI never activates a configuration.

## Troubleshooting

| Symptom                                        | Safe response                                                                                                          |
| ---------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Existing file blocks Home Manager              | Inspect it with `hm-plan`, then use `hm-apply` so any collision is recorded in the manifest.                           |
| Cloudtop resolves `/nonexistent/cloudtop-home` | You omitted `--impure`, or `$HOME` is unset. Stop and fix the invoking account/environment.                            |
| `sops` cannot decrypt Lenovo secrets           | Confirm the identity path, permissions, recipient in `.sops.yaml`, and encrypted file before switching.                |
| A package collision occurs                     | Do not force activation. Remove the duplicate ownership intentionally; pacman/Nix overlap is not an automatic handoff. |
| Aslan validation fails                         | Do not retire the legacy hook. Restore from the root backup and investigate before another switch.                     |
| A Nix command lacks flake support              | Enable `nix-command flakes` through the installer configuration or use the temporary experimental-features flag above. |
