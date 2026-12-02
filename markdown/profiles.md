# Machine Profiles

The repository uses one chezmoi source tree with five profiles. The profile is
stored in `.machine`; it is separate from the hostname in some cases.

## Profile matrix

| Profile    | Hostname   | Platform   | Linux | Server | Wayland | Battery | Desktop behavior                         |
| ---------- | ---------- | ---------- | ----- | ------ | ------- | ------- | ---------------------------------------- |
| `lenovo`   | `lenovo`   | Arch Linux | yes   | no     | yes     | yes     | Qtile Wayland, standard DPI, 24px cursor |
| `cloudtop` | `cloudtop` | Arch Linux | yes   | no     | no      | no      | Qtile X11 / Wayland, HiDPI, 48px cursor  |
| `macbook`  | prompted   | macOS      | no    | no     | no      | yes     | Native macOS tools and Homebrew paths    |
| `hp`       | `hp`       | Linux      | yes   | no     | no      | yes     | Qtile X11, 48px cursor                   |
| `hetzner`  | `aslan`    | Arch Linux | yes   | yes    | no      | no      | Headless server configuration            |

`is_arch` is derived from the host operating system, not hardcoded to a
profile. On `aslan` (`hetzner` profile), `dots` is user-only (user dotfiles
and user systemd units under `~/.config/systemd/user/*`), and
`run_after_system-deploy.sh.tmpl` skips all system deployment because
`archnet-cfg` owns all `aslan` system-level `/etc` files and system units.
The `system/` and `system/arch/` (`pacman.conf`, `reflector.conf`,
`zsh/zprofile`) trees continue to be applied on `lenovo`, `hp`, and `cloudtop`
(with `system/arch/` gated by `is_arch`), and `system/macos/` is applied on
`macbook`.

> **Merge hold & branch conflict:** Do not merge or apply the `aslan` user-only
> split until `archnet-cfg` consolidates `aslan` system files and runs
> `sudo ./deploy.sh --bootstrap`. The unmerged `migration/nix-home-manager`
> branch still contains `nix/system/aslan.nix` and conflicts with this boundary.

## Detection

Known hostnames are mapped automatically in `.chezmoi.toml.tmpl`:

- `lenovo` → `lenovo`
- `cloudtop` → `cloudtop`
- `hp` → `hp`
- `aslan` → `hetzner`

`macbook` has no automatic hostname mapping and is selected by the profile
prompt. Unknown hostnames also prompt for a profile. The prompt accepts:

```text
lenovo, cloudtop, macbook, hp, hetzner
```

## Capability flags

Templates can use these common data flags:

| Flag                       | Enabled for                    |
| -------------------------- | ------------------------------ |
| `is_lenovo`                | `lenovo`                       |
| `is_cloudtop`              | `cloudtop`                     |
| `is_macbook`               | `macbook`                      |
| `is_hp`                    | `hp`                           |
| `is_hetzner` / `is_server` | `hetzner`                      |
| `is_linux`                 | every profile except `macbook` |
| `has_wayland`              | `lenovo`                       |
| `has_battery`              | `lenovo`, `macbook`, `hp`      |

Use the narrowest flag that describes the behavior. For example, use
`has_battery` for status-bar modules and `is_server` for server-only files;
do not infer server behavior from `is_linux`.

## Profile-specific exclusions

- A unified Qtile config under `.config/qtile/` handles both X11 and Wayland.
- `.chrome-remote-desktop-session` is included only for `cloudtop`.
- GUI-heavy desktop configuration is excluded for `macbook` and `hetzner`.
- Cloudtop receives the HiDPI/X11 settings and Apigee-related Neovim LSP setup.
- Aslan (`hetzner`) receives user dotfiles and user systemd units
  (`~/.config/systemd/user/*`) only; `archnet-cfg` owns its `/etc` and system
  units.
