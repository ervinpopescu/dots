# Herdr plugins and companion tools

`nix/data/herdr-plugins.json` pins plugin source commits. Home Manager activation
compares each pin with Herdr's `plugins.json` and installs only missing or
changed pins, including on `aslan`. It never uninstalls; missing Herdr,
unavailable GitHub, and individual build failures are non-fatal. On `aslan`,
sync runs at Home Manager activation like on other hosts. It uses
`XDG_CONFIG_HOME` (or `~/.config`) and can be previewed with
`sync-herdr-plugins --dry-run nix/data/herdr-plugins.json`.

Bump a pin with `gh api repos/OWNER/REPO/commits/TAG --jq .sha`, then update
that entry's `ref` (for path plugins, keep the same repository commit). Add a
plugin by recording its manifest `id`, install `source`, full commit SHA, and a
short note in the JSON file. The pinned plugin build hooks may download
checksum-verified releases or compile from source; activation supplies their
build tools.

## Plugins

| Plugin                    | Purpose                                           | Key                      |
| ------------------------- | ------------------------------------------------- | ------------------------ |
| herdr-nvim                | Neovim sidebar and file links                     | prefix+e                 |
| reviewr                   | Review agent-written diffs                        | prefix+v                 |
| annotate                  | Terminal annotations and document review          | prefix+n, prefix+shift+n |
| annotate-links            | Optional Ctrl-click Markdown file links           | no key                   |
| memex                     | Search and resume agent sessions                  | prefix+/                 |
| ghzinga                   | Open GitHub issue and PR links                    | Ctrl-click link handler  |
| herdr-bar                 | Fuzzy tab, pane, and agent picker                 | prefix+f                 |
| herdr-auto-title          | Auto-name tabs and panes (keeps manual names)     | no key                   |
| Heeler                    | Pair a mobile device                              | action invocation only   |
| Ovis                      | Browser and phone access to panes, with SSH hosts | no key                   |
| herdr-lazygit             | Open lazygit beside the current work              | prefix+g                 |
| plugin-manager            | Manage Herdr plugins                              | prefix+p                 |
| herdr-spreader            | Apply project layouts                             | prefix+shift+l           |
| pane-orientation-switcher | Toggle side-by-side and stacked two-pane splits   | prefix+o                 |

Ovis has a `herdr-plugin.toml` manifest and supports `herdr plugin install`, so
it is managed by the same pins. It requires Bun 1.4 or newer. Ovis itself will
be tested separately before adding keybindings.

## Standalone tools

- `memex` is installed from Homebrew on macOS at 0.37.0, matching its plugin
  version so the plugin build can reuse the binary. Linux can use the upstream
  installer or Cargo; it is not separately managed there yet.
- `lazygit` is already in the shared Nix developer package set. The Herdr plugin
  also downloads its own checksum-pinned lazygit/fzf runtime for isolation.
- `zoetrope` (Pi provider) and `crabbox` are pinned Nix packages for macbook;
  `gzg` (ghzinga) is pinned for macbook and cloudtop. Zoetrope skips the upstream
  `provider::tests::open_finds_every_file_of_a_fixture_session` test because
  the Nix source archive omits its fixtures; 218 other tests run. `crabbox`
  uses upstream release tarballs with fixed SHA-256 hashes instead of compiling
  its large Go dependency graph locally. First run crabbox with
  `crabbox doctor --provider local-container`, then
  `crabbox doctor --provider ssh`.

## herdr-plugin-quota (own plugin)

Published at <https://github.com/ervinpopescu/herdr-plugin-quota> and pinned in
`nix/data/herdr-plugins.json` at its pinned commit (not the original tag). It never edits `config.toml`: its
config lives in `$HERDR_PLUGIN_CONFIG_DIR/config.toml` and it runs `quota-axi`
from `PATH` (falls back to `npx -y quota-axi`; or set `quota_axi_cmd`). Keys:
`prefix+q` opens the popup and `prefix+shift+q` toggles the split pane. Bump the
pin after each release like the other plugins.
