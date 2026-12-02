# Host configuration ownership

This repository owns the user dotfiles and host policy that it tracks. The
ownership boundary is about source and deployment responsibility; it does not
make package defaults, runtime state, or an unverified duplicate authoritative.

## Change and deployment workflow

1. Make a change in a dedicated dots worktree and feature branch.
2. Review the source diff and run the relevant repository checks.
3. Preview both user and system changes with `chezmoi-dry-apply` or preview
   system changes with `system-deploy.sh --dry-run`.
4. Deploy only the reviewed source through the approved chezmoi/system-deploy
   path.

Do not edit rendered files under `$HOME`, `/etc`, or `/usr` directly. Do not
apply an unreviewed worktree. Keep secrets in the existing age-encrypted or
host-environment boundaries; never add raw environment values, credentials, or
private host metadata to this public repository.

## Ownership boundaries

### Dots-owned policy

- **`lenovo`, `hp`, `cloudtop`, and `macbook`**: this repository owns both user
  dotfiles and its tracked `system/` policy (`system/`, `system/arch/`, and
  `system/macos/`).
- **`aslan` (`hetzner` profile)**: this repository owns only user dotfiles
  (`~/.config`, shell dotfiles, `~/bin`) and user systemd units under
  `~/.config/systemd/user/*`. `run_after_system-deploy.sh.tmpl` skips all
  system deployment when `.is_hetzner` is true.

### Aslan system configuration and web serving (`archnet-cfg`)

`archnet-cfg` is the single reviewed deployment owner for all `aslan`
system-level configuration under `/etc`, system systemd units under
`/etc/systemd/system/*`, host Nginx under `/etc/nginx`, and static pages under
`/www/data`. This repository must not deploy `/etc` files or system units on
`aslan`, and application repositories must not install host Nginx or `/etc`
policy as part of their normal Aslan deployment.

> **Merge hold & branch conflict:** This `dots` user-only-on-`aslan` change
> must NOT be merged or applied until `archnet-cfg` has consolidated `aslan`
> system files and completed `sudo ./deploy.sh --bootstrap` on `aslan`. In
> addition, the unmerged `migration/nix-home-manager` branch still carries
> `nix/system/aslan.nix` (and `system/hetzner/`) and conflicts with this
> `archnet-cfg` system-ownership split; reconcile that branch before merging or
> applying it on `aslan`.

Application repositories may own application code, static artifact promotion,
or service definitions when their own deployment contract and tests establish
that ownership. Their Nginx examples and include fragments remain proposals or
standalone examples unless a separate host-owner decision says otherwise.

### Explicit generated exception

Until a reviewed handoff, Laura's development Cloudflare CIDR refresh service
and timer may maintain the generated include
`/etc/nginx/snippets/laura-gallery-dev-cloudflare-ips.conf`. This is the one
explicit generated exception to the host-file writer boundary; it does not
transfer installed Nginx ownership from `archnet-cfg`.

The existing updater guards are part of that exception: validate both CIDR
lists, reject empty or implausibly small results, write atomically, run
`nginx -t`, reload only after a successful test, and restore the previous
include after a failed test. Do not weaken or duplicate those guards here.

## Historical runbooks

`markdown/solux-migration.md` and similar feature documents preserve historical
migration context and standalone examples. Their manual Nginx commands are not
the active deployment method on Aslan. Current Aslan host Nginx changes belong
in the reviewed `archnet-cfg` deployment path.
