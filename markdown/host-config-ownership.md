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

The tracked user configuration and `system/` policy remain owned here. This
includes the Aslan-specific Grafana, SSH, Prometheus, Fail2ban, Calibre, and
systemd policy already present in the source. Duplicate or transitional data
in another source is not a reason to migrate, delete, or change either copy;
that requires a separate reviewed ownership decision.

### Installed host web serving

`archnet-cfg` owns the installed host Nginx configuration under `/etc/nginx`
and the static pages under `/www/data`. It is the reviewed deployment owner
for those paths. This repository must not add host Nginx vhosts/fragments or
`/www/data` pages, and application repositories must not install those files
as part of their normal Aslan deployment.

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
