# Nix secrets

Encrypted YAML files in this directory are managed with `sops-nix` and may be
committed. Plaintext files, decrypted output, age private keys, and runtime
state must never be committed.

## Lenovo Transmission secret

Create the encrypted file after installing `sops` and placing the age identity
at `~/.config/sops/age/keys.txt`:

```bash
sops secrets/lenovo.yaml
```

Add this field in the editor:

```yaml
transmission:
  rpc-password: replace-me
```

Stage or commit the encrypted file before evaluating the local flake so Git
includes it in the flake source:

```bash
git add secrets/lenovo.yaml
```

The Lenovo Home Manager profile enables the user Transmission service only
when `secrets/lenovo.yaml` exists. Its `ExecStartPre` renders a mode `0600`
`settings.json` via `jq` after `sops-nix.service` decrypts the password, so
JSON escaping is always valid and `transmission-daemon`'s own shutdown writes
never clobber a Home Manager symlink. The password is never written to the Nix
store or repository in plaintext. Follow the deliberate-cutover and verification
steps in the [Nix operations runbook](../markdown/nix-operations.md).

## Zsh environment secrets

Zsh (`~/.config/zsh/env/vars.zsh`) never embeds credentials in the Nix store.
Instead, it sources two optional runtime files if readable:

- `~/.config/zsh/env/secrets.zsh`
- `~/.config/zsh/env/secrets.local.zsh`

You can manage these either with `sops-nix` or as local mode `0600` files:

### Option A: `sops-nix` (recommended)

Create `secrets/zsh.yaml` for shared credentials:

```bash
sops secrets/zsh.yaml
```

```yaml
zsh:
  opensubtitles-username: replace-me
  opensubtitles-password: replace-me
  opensubtitles-api-key: replace-me
  tstruct-token: replace-me
  openweather-api-key: replace-me
```

For Cloudtop's `FACT_TABLE` default used by `fact_fields`, optionally create
`secrets/cloudtop.yaml`:

```bash
sops secrets/cloudtop.yaml
```

```yaml
cloudtop:
  fact-table: project_id:dataset.table
```

Private Cloudtop-only shell helpers (`~/.config/zsh/env/cloudtop.zsh`, sourced
by `.zshenv` when present) and private Cloudtop-only agent rules
(`dot_agents/cloudtop.md.age`, appended to `~/.agents/AGENTS.md`) are
decrypted at Home Manager activation with the chezmoi age identity
(`~/.config/chezmoi/key.txt`) and written straight into `$HOME`; the plaintext
never enters `/nix/store`. Without the identity, activation warns and keeps
the existing files (or installs the public `AGENTS.md`).

Stage or commit the encrypted file(s) before evaluating the flake. When present,
`nix/home/profiles/zsh.nix` decrypts each key to a mode `0400` file via
`sops-nix` and generates `~/.config/zsh/env/secrets.zsh` (and
`secrets.local.zsh` on Cloudtop) to read those files with zsh's builtin `$(< ...)`
so secret values never enter `/nix/store`.

### Option B: Local runtime file (no sops-nix required)

If `secrets/zsh.yaml` (or `secrets/cloudtop.yaml`) does not exist in the flake,
Home Manager leaves `~/.config/zsh/env/secrets.zsh` and `secrets.local.zsh`
unmanaged so you can create them manually with `chmod 600`:

```zsh
export OPENSUBTITLES_USERNAME='...'
export OPENSUBTITLES_PASSWORD='...'
export OPENSUBTITLES_API_KEY='...'
export TSTRUCT_TOKEN='...'
export OPENWEATHER_API_KEY='...'
export FACT_TABLE='project_id:dataset.table'
```

## Qtile GitHub token

Qtile's GitHub notifications widget reads `~/.config/qtile/github_token`
(while `OPENWEATHER_API_KEY` falls back to the environment variable exported
by `~/.config/zsh/env/secrets.zsh`).

- **With `sops-nix`**: create `secrets/qtile.yaml` with `qtile.github-token`
  and stage/commit it; `nix/home/profiles/desktop.nix` links
  `~/.config/qtile/github_token` via an out-of-store symlink to the decrypted
  mode `0400` file.
- **Without `sops-nix`**: leave `secrets/qtile.yaml` absent and place the token
  manually in `~/.config/qtile/github_token` (`chmod 600`).

## Aslan alert credentials

`~/bin/notify-alert.sh` sources `~/.config/notify/config.env` (managed by
`nix/home/profiles/aslan.nix` with non-secret defaults) and then sources
`~/.config/notify/config.local.env` if present.

- **With `sops-nix`**: create `secrets/aslan.yaml` containing a
  `notify.config-local-env` multiline string with your `NTFY_TOKEN`,
  `NTFY_USER`/`NTFY_PASS`, or `SMTP_PASS` exports and stage/commit it;
  `nix/home/profiles/aslan.nix` links `~/.config/notify/config.local.env` to
  the mode `0400` decrypted file.
- **Without `sops-nix`**: leave `secrets/aslan.yaml` absent and keep your
  credentials in a local mode `0600` `~/.config/notify/config.local.env`.
