#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: sync-writable-json [--dry-run] [--seed-only] [--seed-missing] [--merge] [--fill] [--preserve KEY]... TARGET_FILE DEFAULTS_JSON_FILE" >&2
  exit 2
}

dry_run=0
seed_only=0
seed_missing=0
merge=0
fill=0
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
    --seed-missing)
      seed_missing=1
      shift
      ;;
    --merge)
      merge=1
      shift
      ;;
    --fill)
      fill=1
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

# Match a T3 Code desktop app or server command line from stdin.
# Returns 0 if matched, 1 if not matched, >=2 on awk error.
match_t3_process() {
  awk '
    /^(\/[^[:space:]]*\/)?(sh|bash|zsh|grep|egrep|fgrep|rg|awk|sed|python[0-9.]*)[[:space:]]/ { next }
    /^\/.*\/T3 Code[^\/]*\.app\/Contents\/MacOS\/T3 Code/ { found = 1 }
    /^([^[:space:]=]*\/)?t3([[:space:]]|$)/ { found = 1 }
    /^([^[:space:]=]*\/)?node([[:space:]]+-[^[:space:]]+)*[[:space:]]+([^[:space:]=]*\/)?node_modules\/\.bin\/t3([[:space:]]|$)/ { found = 1 }
    /^([^[:space:]=]*\/)?t3-?code([[:space:]]|$)/ { found = 1 }
    /(^|[[:space:]])\/[^=[:space:]]*\/apps\/server\/dist\/bin\.mjs([[:space:]]|$)/ { found = 1 }
    END { exit (found ? 0 : 1) }
  '
}

# Return 0 if a T3 Code desktop app or server appears to be running.
t3_is_running() {
  local dir=$1
  local runtime_file="$dir/server-runtime.json"
  local runtime_pid ps_cmd runtime_args ps_out rc

  if ps_cmd=$(command -v ps 2>/dev/null); then
    :
  elif [[ -x /bin/ps ]]; then
    ps_cmd=/bin/ps
  else
    # Fail closed if process status cannot be checked.
    echo "sync-writable-json: ps unavailable; assuming T3 Code may be running" >&2
    return 0
  fi

  if [[ -f $runtime_file ]]; then
    runtime_pid=$(jq -r '(.pid | select(type == "number" and floor == . and . > 0)) // empty' "$runtime_file" 2>/dev/null || true)
    if [[ -n $runtime_pid ]] && kill -0 "$runtime_pid" 2>/dev/null; then
      if ! runtime_args=$("$ps_cmd" -p "$runtime_pid" -o args= 2>/dev/null); then
        if kill -0 "$runtime_pid" 2>/dev/null; then
          echo "sync-writable-json: unable to verify server-runtime.json PID $runtime_pid; assuming T3 Code may be running" >&2
          return 0
        fi
      else
        rc=0
        printf '%s\n' "$runtime_args" | match_t3_process || rc=$?
        if ((rc == 0)); then
          return 0
        elif ((rc != 1)); then
          echo "sync-writable-json: process check failed; assuming T3 Code may be running" >&2
          return 0
        fi
      fi
    fi
  fi

  if ! ps_out=$("$ps_cmd" -axo args= 2>/dev/null); then
    echo "sync-writable-json: process check failed; assuming T3 Code may be running" >&2
    return 0
  fi

  rc=0
  printf '%s\n' "$ps_out" | match_t3_process || rc=$?
  if ((rc == 0)); then
    return 0
  elif ((rc == 1)); then
    return 1
  fi
  echo "sync-writable-json: process check failed; assuming T3 Code may be running" >&2
  return 0
}

# Atomically seed a missing file without overwriting or following a concurrent symlink.
seed_missing_file() {
  local target_dir=$1
  local target_base=$2
  tmp=

  mkdir -p -- "$target_dir"
  tmp=$(mktemp "$target_dir/.${target_base}.fill.XXXXXX")
  chmod 0600 "$tmp"
  jq -S '.' "$defaults_file" >"$tmp"
  # GNU ln -T uses link(2) without following a symlink-to-directory target.
  if ln -T -- "$tmp" "$target_file" 2>/dev/null; then
    rm -f -- "$tmp"
    tmp=
    return 0
  fi
  rm -f -- "$tmp"
  tmp=
  if [[ -e $target_file || -L $target_file ]]; then
    echo "sync-writable-json: target appeared concurrently; leaving it untouched: $target_file" >&2
    return 0
  fi
  echo "sync-writable-json: failed to seed file: $target_file" >&2
  return 1
}

if ((seed_missing)); then
  if [[ -L $target_file ]]; then
    echo "sync-writable-json: refusing to seed symlink: $target_file" >&2
    exit 0
  fi
  if [[ -f $target_file ]]; then
    exit 0
  fi
  if [[ -e $target_file ]]; then
    echo "sync-writable-json: refusing to seed non-regular path: $target_file" >&2
    exit 0
  fi
  if ((dry_run)); then
    echo "Would sync writable JSON settings at $target_file"
    exit 0
  fi
  tmp=
  trap 'rm -f -- "${tmp:-}"' EXIT
  seed_missing_file "$(dirname -- "$target_file")" "$(basename -- "$target_file")"
  exit $?
fi

if ((fill)); then
  if [[ -L $target_file ]]; then
    echo "sync-writable-json: refusing to fill symlink: $target_file" >&2
    exit 0
  fi
  if [[ -e $target_file && ! -f $target_file ]]; then
    echo "sync-writable-json: refusing to fill non-regular path: $target_file" >&2
    exit 0
  fi
  if ((dry_run)); then
    echo "Would sync writable JSON settings at $target_file"
    exit 0
  fi

  target_dir=$(dirname -- "$target_file")
  target_base=$(basename -- "$target_file")
  tmp=
  trap 'rm -f -- "${tmp:-}"' EXIT

  if [[ ! -e $target_file ]]; then
    seed_missing_file "$target_dir" "$target_base"
    exit $?
  fi

  if t3_is_running "$target_dir"; then
    echo "sync-writable-json: T3 Code is running; skipping fill of existing file: $target_file" >&2
    exit 0
  fi
  if ! jq -e -s 'length == 1 and (.[0] | type == "object")' "$target_file" >/dev/null 2>&1; then
    echo "sync-writable-json: refusing to fill non-object JSON: $target_file" >&2
    exit 0
  fi
  tmp=$(mktemp "$target_dir/.${target_base}.fill.XXXXXX")
  chmod 0600 "$tmp"
  if ! jq -S -s --slurpfile defaults "$defaults_file" '$defaults[0] + .[0]' "$target_file" >"$tmp" 2>/dev/null; then
    echo "sync-writable-json: unable to fill JSON; leaving it untouched: $target_file" >&2
    exit 0
  fi
  if jq -e -s --slurpfile desired "$tmp" 'length == 1 and .[0] == $desired[0]' "$target_file" >/dev/null 2>&1; then
    rm -f -- "$tmp"
    tmp=
    exit 0
  fi
  if [[ -L $target_file || -d $target_file ]]; then
    echo "sync-writable-json: refusing to replace non-regular path: $target_file" >&2
    exit 0
  fi
  mv -f -- "$tmp" "$target_file"
  tmp=
  exit 0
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
      echo "sync-writable-json: auth file is locked; leaving it untouched" >&2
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
    if ! jq -S -s --slurpfile defaults "$defaults_file" '.[0] + $defaults[0]' "$target_file" >"$merged_tmp" 2>/dev/null; then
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
