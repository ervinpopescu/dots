#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: sync-writable-json [--dry-run] [--seed-only] [--merge] [--fill] [--preserve KEY]... TARGET_FILE DEFAULTS_JSON_FILE" >&2
  exit 2
}

dry_run=0
seed_only=0
merge=0
# --merge: top-level merge, the defaults win over the existing file.
# --fill: top-level merge, the existing file wins; only missing keys are added.
# shellcheck disable=SC2016
merge_filter='.[0] + $defaults[0]'
preserve_keys=()
while (($#)); do
  case "$1" in
    --dry-run)
      dry_run=1
      shift
      ;;
    --seed-only)
      seed_only=1
      shift
      ;;
    --merge)
      merge=1
      shift
      ;;
    --fill)
      merge=1
      # shellcheck disable=SC2016
      merge_filter='$defaults[0] + .[0]'
      shift
      ;;
    --preserve)
      [[ $# -ge 2 ]] || usage
      preserve_keys+=("$2")
      shift 2
      ;;
    --)
      shift
      break
      ;;
    -*)
      usage
      ;;
    *)
      break
      ;;
  esac
done

[[ $# -eq 2 ]] || usage
target_file=$1
defaults_file=$2

[[ -f $defaults_file ]] || {
  echo "sync-writable-json: defaults file not found: $defaults_file" >&2
  exit 1
}

if ! jq -e 'type == "object"' "$defaults_file" >/dev/null 2>&1; then
  echo "sync-writable-json: invalid defaults JSON object: $defaults_file" >&2
  exit 1
fi

if ((merge)) && { [[ -L $target_file && ! -f $target_file ]] || [[ -e $target_file && ! -f $target_file ]]; }; then
  echo "sync-writable-json: refusing to merge into non-regular path" >&2
  exit 0
fi
if [[ ! -L $target_file && -e $target_file && ! -f $target_file ]]; then
  echo "sync-writable-json: refusing to modify non-regular path: $target_file" >&2
  exit 0
fi

if ((merge && dry_run)); then
  echo "Would sync writable JSON settings at $target_file"
  exit 0
fi

# In seed-only mode, preserve any existing regular file untouched; still
# replace a read-only Nix store symlink with a writable regular copy.
if ((seed_only)) && [[ ! -L $target_file && -f $target_file ]]; then
  exit 0
fi

if ((seed_only)); then
  if [[ -f $target_file ]] && jq -e 'type == "object"' "$target_file" >/dev/null 2>&1; then
    desired=$(jq -S '.' "$target_file")
  else
    desired=$(jq -S '.' "$defaults_file")
  fi
elif ((merge)); then
  target_dir=$(dirname -- "$target_file")
  target_base=$(basename -- "$target_file")
  mkdir -p -- "$target_dir"
  if [[ -e $target_file ]]; then
    lock_target=$(realpath -- "$target_file")
  else
    lock_target="$target_dir/$target_base"
  fi
  # Same mkdir lock as Pi's proper-lockfile (<realpath>.lock), so Pi auth writes cannot race us.
  lock_dir="${lock_target}.lock"
  lock_wait=0
  until mkdir -- "$lock_dir" 2>/dev/null; do
    if ((lock_wait >= 300)); then
      echo "sync-writable-json: target file is locked; leaving it untouched" >&2
      exit 0
    fi
    sleep 0.1
    ((lock_wait += 1))
  done
  trap 'rm -f -- "${merged_tmp:-}"; rmdir -- "${lock_dir:-}" 2>/dev/null || true' EXIT

  merged_tmp=$(mktemp "$target_dir/.${target_base}.merge.XXXXXX")
  chmod 0600 "$merged_tmp"
  if [[ -f $target_file ]]; then
    if ! jq -e -s 'length == 1 and (.[0] | type == "object")' "$target_file" >/dev/null 2>&1; then
      echo "sync-writable-json: refusing to merge into non-object JSON" >&2
      exit 0
    fi
    if ! jq -S -s --slurpfile defaults "$defaults_file" "$merge_filter" "$target_file" >"$merged_tmp" 2>/dev/null; then
      echo "sync-writable-json: unable to merge JSON; leaving it untouched" >&2
      exit 0
    fi
  else
    jq -S '.' "$defaults_file" >"$merged_tmp"
  fi
elif ((${#preserve_keys[@]} > 0)) && [[ -f $target_file ]] &&
  jq -e 'type == "object"' "$target_file" >/dev/null 2>&1; then
  keys_json=$(printf '%s\n' "${preserve_keys[@]}" | jq -R . | jq -s .)
  # shellcheck disable=SC2016
  desired=$(jq -S \
    --slurpfile defaults "$defaults_file" \
    --argjson keys "$keys_json" \
    '$defaults[0] + with_entries(select(.key as $k | $keys | index($k)))' \
    "$target_file")
else
  desired=$(jq -S '.' "$defaults_file")
fi

# Skip writing if already an up-to-date regular file (still replace symlinks).
if ((merge)); then
  if [[ ! -L $target_file && -f $target_file ]] &&
    jq -e -s --slurpfile desired "$merged_tmp" 'length == 1 and .[0] == $desired[0]' \
      "$target_file" >/dev/null 2>&1; then
    chmod 0600 "$target_file"
    rm -f -- "$merged_tmp"
    exit 0
  fi
  if [[ -d $target_file ]]; then
    echo "sync-writable-json: refusing to replace directory destination" >&2
    exit 0
  fi
  mv -f -- "$merged_tmp" "$target_file"
  exit 0
fi
if [[ ! -L $target_file && -f $target_file ]] &&
  jq -e --argjson desired "$desired" '. == $desired' "$target_file" >/dev/null 2>&1; then
  exit 0
fi

if ((dry_run)); then
  echo "Would sync writable JSON settings at $target_file"
  exit 0
fi

tmp=
cleanup() {
  rm -f -- "${tmp:-}"
}
trap cleanup EXIT

target_dir=$(dirname -- "$target_file")
target_base=$(basename -- "$target_file")
mkdir -p -- "$target_dir"
tmp=$(mktemp "$target_dir/.${target_base}.XXXXXX")
printf '%s\n' "$desired" >"$tmp"
chmod 0600 "$tmp"
mv -f -- "$tmp" "$target_file"
tmp=
