#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: seed-herdr-machines [--dry-run] ENDPOINTS_FILE SEED_JSON_FILE" >&2
  exit 2
}

dry_run=0
if [[ ${1:-} == --dry-run ]]; then
  dry_run=1
  shift
fi

[[ $# -eq 2 ]] || usage
endpoints_file=$1
seed_file=$2

[[ -f $seed_file ]] || {
  echo "seed-herdr-machines: seed file not found: $seed_file" >&2
  exit 1
}

if ! jq -e 'type == "array"' "$seed_file" >/dev/null 2>&1; then
  echo "seed-herdr-machines: invalid seed JSON array: $seed_file" >&2
  exit 1
fi

if [[ $(jq 'length' "$seed_file") -eq 0 ]]; then
  exit 0
fi

if [[ -L $endpoints_file ]] || { [[ -e $endpoints_file ]] && [[ ! -f $endpoints_file ]]; }; then
  echo "seed-herdr-machines: refusing to modify non-regular path: $endpoints_file" >&2
  exit 0
fi

tmp=
cleanup() {
  rm -f -- "${tmp:-}"
}
trap cleanup EXIT

# shellcheck disable=SC2016
merge_filter='
  def matches($entry):
    (type == "object") and (
      ((.id // "") == $entry.id) or
      ((.target // "") == $entry.target and (.session // null) == ($entry.session // null))
    );

  reduce $seed[0][] as $entry (
    {changed: false, catalog: .};
    if (.catalog.ssh | any(matches($entry))) then
      .
    else
      .changed = true | .catalog.ssh += [$entry]
    end
  )
'

if [[ ! -e $endpoints_file ]]; then
  if ((dry_run)); then
    echo "Would initialize Herdr SSH machines at $endpoints_file"
    exit 0
  fi
  endpoints_dir=$(dirname -- "$endpoints_file")
  mkdir -p -- "$endpoints_dir"
  tmp=$(mktemp "$endpoints_dir/.endpoints.json.XXXXXX")
  jq '{version: 1, ssh: .}' "$seed_file" >"$tmp"
  chmod 0600 "$tmp"
  mv -f -- "$tmp" "$endpoints_file"
  tmp=
  exit 0
fi

if ! jq -e 'type == "object" and .version == 1 and (.ssh | type == "array")' \
  "$endpoints_file" >/dev/null 2>&1; then
  echo "seed-herdr-machines: skipping $endpoints_file (unsupported or invalid catalog)" >&2
  exit 0
fi

merged=$(jq --slurpfile seed "$seed_file" "$merge_filter" "$endpoints_file")
changed=$(jq -r '.changed' <<<"$merged")

if [[ $changed != true ]]; then
  exit 0
fi

if ((dry_run)); then
  echo "Would seed missing Herdr SSH machines into $endpoints_file"
  exit 0
fi

endpoints_dir=$(dirname -- "$endpoints_file")
tmp=$(mktemp "$endpoints_dir/.endpoints.json.XXXXXX")
jq '.catalog' <<<"$merged" >"$tmp"
chmod 0600 "$tmp"
mv -f -- "$tmp" "$endpoints_file"
tmp=
