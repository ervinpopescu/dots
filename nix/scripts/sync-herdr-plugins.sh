#!/usr/bin/env bash
set -euo pipefail

usage() {
	echo "usage: sync-herdr-plugins [--dry-run] PLUGINS_JSON" >&2
	exit 2
}

log() {
	printf 'sync-herdr-plugins: %s\n' "$*" >&2
}

dry_run=0
if [[ ${1:-} == --dry-run ]]; then
	dry_run=1
	shift
fi
[[ $# -eq 1 ]] || usage
pins_file=$1

if [[ ! -f $pins_file ]] || ! jq -e 'type == "array" and all(.[]; type == "object" and (.id | type == "string" and length > 0) and (.source | type == "string" and length > 0) and (.ref | type == "string" and test("^[0-9a-f]{40}$")))' "$pins_file" >/dev/null 2>&1; then
	log "invalid pins file: $pins_file; skipping plugin sync"
	exit 0
fi
if ! jq -e '([.[].id] | length == (unique | length)) and ([.[].source] | length == (unique | length))' "$pins_file" >/dev/null 2>&1; then
	log "duplicate plugin id or source in pins file: $pins_file; skipping plugin sync"
	exit 0
fi

herdr_bin=${HERDR_BIN:-$(command -v herdr || true)}
if [[ ! -x $herdr_bin ]]; then
	log "herdr is unavailable; skipping plugin sync"
	exit 0
fi
if ! pin_rows_output=$(jq -er '.[] | [.id, .source, .ref] | @tsv' "$pins_file" 2>/dev/null); then
	log "could not read pins file: $pins_file; skipping plugin sync"
	exit 0
fi
pin_rows=()
if [[ -n $pin_rows_output ]]; then
	mapfile -t pin_rows <<<"$pin_rows_output"
fi

config_dir=${HERDR_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/herdr}
plugins_file="$config_dir/plugins.json"
if [[ -L $plugins_file ]] || { [[ -e $plugins_file ]] && [[ ! -f $plugins_file ]]; }; then
	log "refusing non-regular plugin catalog: $plugins_file"
	exit 0
fi
if [[ -f $plugins_file ]] && ! jq -e 'type == "array" or type == "object"' "$plugins_file" >/dev/null 2>&1; then
	log "invalid plugin catalog; skipping: $plugins_file"
	exit 0
fi

if ((dry_run)); then
	network_available=1
else
	network_available=0
	if command -v curl >/dev/null 2>&1 && curl -fsSI --connect-timeout 3 --max-time 8 https://github.com/ >/dev/null 2>&1; then
		network_available=1
	fi
fi
if ((! network_available)); then
	log "GitHub is unavailable; skipping plugin sync"
	exit 0
fi

for row in "${pin_rows[@]}"; do
	IFS=$'\t' read -r plugin_id source ref <<<"$row"
	installed_ref=
	installed_kind=
	if [[ -f $plugins_file ]]; then
		plugin_entry=$(jq -c --arg id "$plugin_id" \
			'[if type == "array" then .[] else (.plugins[]?, .result.plugins[]?) end] | .[] | select((.plugin_id // .id) == $id)' \
			"$plugins_file" 2>/dev/null | head -n 1 || true)
		if [[ -n $plugin_entry ]]; then
			installed_ref=$(jq -r '.source.resolved_commit // .resolved_commit // empty' <<<"$plugin_entry")
			installed_kind=$(jq -r '.source.kind // empty' <<<"$plugin_entry")
		fi
	fi
	if [[ $installed_kind == local ]]; then
		log "$plugin_id is linked locally, not replacing; unlink to migrate"
		continue
	fi
	if [[ $installed_ref == "$ref" ]]; then
		continue
	fi
	if ((dry_run)); then
		printf 'Would install %s at %s (%s)\n' "$plugin_id" "$ref" "$source"
		continue
	fi
	log "installing $plugin_id at $ref"
	if ! "$herdr_bin" plugin install "$source" --ref "$ref" --yes </dev/null; then
		log "installation failed for $plugin_id; continuing"
	fi
done
