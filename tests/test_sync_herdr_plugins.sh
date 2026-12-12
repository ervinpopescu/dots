#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
mkdir -p "$repo_root/tmp"
tmp_dir=$(mktemp -d "${repo_root}/tmp/herdr-plugin-test.XXXXXX")
trap 'rm -rf "$tmp_dir"' EXIT
mkdir -p "$tmp_dir/bin" "$tmp_dir/config"
cat >"$tmp_dir/bin/herdr" <<'EOF'
#!/usr/bin/env bash
exit 99
EOF
chmod +x "$tmp_dir/bin/herdr"
printf '[]\n' >"$tmp_dir/config/plugins.json"

run_dry_run() {
  PATH="$tmp_dir/bin:$PATH" HERDR_CONFIG_DIR="$tmp_dir/config" \
    "$repo_root/nix/scripts/sync-herdr-plugins.sh" --dry-run \
    "$repo_root/nix/data/herdr-plugins.json"
}
pin_count=$(jq length "$repo_root/nix/data/herdr-plugins.json")
output=$(run_dry_run)
[[ $(grep -c '^Would install ' <<<"$output") -eq $pin_count ]]
grep -q 'annotate-links' <<<"$output"
grep -q 'dutifuldev.ghzinga' <<<"$output"
grep -q 'sf1tzp.herdr-pane-orientation-switcher' <<<"$output"

pinned_ref=$(jq -r '.[] | select(.id == "chmarax.herdr-nvim") | .ref' \
  "$repo_root/nix/data/herdr-plugins.json")
jq --arg ref "$pinned_ref" \
  '[{plugin_id: "chmarax.herdr-nvim", source: {resolved_commit: $ref}}]' \
  "$tmp_dir/config/plugins.json" >"$tmp_dir/catalog.json"
mv "$tmp_dir/catalog.json" "$tmp_dir/config/plugins.json"
output=$(run_dry_run)
[[ $(grep -c '^Would install ' <<<"$output") -eq $((pin_count - 1)) ]]
if grep -q 'chmarax.herdr-nvim' <<<"$output"; then
  echo "already-current plugin would be installed" >&2
  exit 1
fi
[[ $(jq -r '.[0].source.resolved_commit' "$tmp_dir/config/plugins.json") == "$pinned_ref" ]]

jq --arg ref "$pinned_ref" \
  '[{plugin_id: "chmarax.herdr-nvim", source: {kind: "local"}}]' \
  "$tmp_dir/config/plugins.json" >"$tmp_dir/catalog.json"
mv "$tmp_dir/catalog.json" "$tmp_dir/config/plugins.json"
output=$(run_dry_run 2>&1)
grep -q 'chmarax.herdr-nvim is linked locally, not replacing; unlink to migrate' <<<"$output"
if grep -q '^Would install chmarax.herdr-nvim ' <<<"$output"; then
  echo "linked plugin would be installed" >&2
  exit 1
fi

cat >"$tmp_dir/bin/herdr" <<'EOF'
#!/usr/bin/env bash
read -r input || true
printf '%s\n' "$*" >>"$HERDR_INVOCATIONS"
[[ $* != *"plugin-fails"* ]]
EOF
cat >"$tmp_dir/bin/curl" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
chmod +x "$tmp_dir/bin/herdr" "$tmp_dir/bin/curl"
printf '[{"id":"first","source":"owner/plugin-fails","ref":"1111111111111111111111111111111111111111"},{"id":"second","source":"owner/plugin-works","ref":"2222222222222222222222222222222222222222"}]\n' >"$tmp_dir/pins.json"
export HERDR_INVOCATIONS="$tmp_dir/invocations"
PATH="$tmp_dir/bin:$PATH" HERDR_BIN="$tmp_dir/bin/herdr" HERDR_CONFIG_DIR="$tmp_dir/config" \
  "$repo_root/nix/scripts/sync-herdr-plugins.sh" "$tmp_dir/pins.json"
[[ $(wc -l <"$HERDR_INVOCATIONS") -eq 2 ]]
grep -q 'plugin install owner/plugin-works' "$HERDR_INVOCATIONS"
printf 'sync-herdr-plugins tests passed\n'
