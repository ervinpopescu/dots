#!/usr/bin/env bash
set -uo pipefail

if (($# == 0)); then
  exit 0
fi

launchctl_bin=${LAUNCHCTL_BIN:-/bin/launchctl}
uid=${RELOAD_UID:-$(id -u)}
domain="gui/${uid}"
agents_dir=${LAUNCH_AGENTS_DIR:-"$HOME/Library/LaunchAgents"}
state_dir=${LAUNCH_AGENT_STATE_DIR:-"${XDG_STATE_HOME:-$HOME/.local/state}/dots/launch-agents"}
new_gen=${NEW_GEN_PATH:-}
bootout_retries=${BOOTOUT_RETRIES:-50}
dry_run=0
if [[ -n "${DRY_RUN+x}" ]]; then
  dry_run=1
fi

hash_file() {
  local out
  if command -v sha256sum >/dev/null 2>&1; then
    out=$(sha256sum "$1" 2>/dev/null | awk '{print $1}') || return 1
  elif [[ -x /usr/bin/shasum ]]; then
    out=$(/usr/bin/shasum -a 256 "$1" 2>/dev/null | awk '{print $1}') || return 1
  else
    return 1
  fi
  [[ "$out" =~ ^[0-9a-fA-F]{64}$ ]] || return 1
  printf '%s\n' "$out"
}

validate_installed_plist() {
  local dst="$1"
  local expected_label="$2"
  local expected_hash="$3"
  local actual_hash actual_label
  if [[ ! -r "$dst" ]]; then
    echo "reloadLaunchAgents: ${expected_label}: installed plist missing at ${dst}; skipping" >&2
    return 1
  fi
  if ! actual_hash=$(hash_file "$dst") || [[ -z "$actual_hash" ]]; then
    echo "reloadLaunchAgents: ${expected_label}: failed to hash ${dst}; skipping" >&2
    return 1
  fi
  if [[ "$actual_hash" != "$expected_hash" ]]; then
    echo "reloadLaunchAgents: ${expected_label}: installed plist hash mismatch at ${dst}; skipping" >&2
    return 1
  fi
  if ! actual_label=$(plist_label "$dst") || [[ "$actual_label" != "$expected_label" ]]; then
    echo "reloadLaunchAgents: ${expected_label}: expected Label '${expected_label}' in ${dst}, got '${actual_label:-<unreadable>}'; skipping" >&2
    return 1
  fi
}

plist_label() {
  local file="$1"
  if [[ -x /usr/libexec/PlistBuddy ]]; then
    /usr/libexec/PlistBuddy -c 'Print :Label' "$file" 2>/dev/null
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c 'import plistlib, sys; data = plistlib.load(open(sys.argv[1], "rb")); print(data.get("Label", ""))' "$file" 2>/dev/null
  else
    return 1
  fi
}

save_state() {
  local file="$1"
  local value="$2"
  local tmp
  if ((dry_run)); then
    return 0
  fi
  if ! mkdir -p "$state_dir" 2>/dev/null; then
    echo "reloadLaunchAgents: cannot create state directory ${state_dir}" >&2
    return 1
  fi
  tmp="${file}.tmp.$$"
  if printf '%s\n' "$value" >"$tmp" 2>/dev/null && mv -f "$tmp" "$file" 2>/dev/null; then
    return 0
  fi
  rm -f "$tmp" 2>/dev/null || true
  echo "reloadLaunchAgents: cannot write state file ${file}" >&2
  return 1
}

has_gui=1
if ! "$launchctl_bin" print "$domain" >/dev/null 2>&1; then
  has_gui=0
  echo "reloadLaunchAgents: no GUI session at ${domain}; skipping reload" >&2
fi

for label in "$@"; do
  state_file="${state_dir}/${label}.sha256"
  pending_file="${state_dir}/${label}.pending"
  if [[ -n "$new_gen" ]]; then
    new_plist="${new_gen}/home-files/Library/LaunchAgents/${label}.plist"
  else
    new_plist="${agents_dir}/${label}.plist"
  fi
  if [[ ! -r "$new_plist" ]]; then
    echo "reloadLaunchAgents: ${label}: plist missing at ${new_plist}; skipping" >&2
    continue
  fi

  if ! new_hash=$(hash_file "$new_plist") || [[ -z "$new_hash" ]]; then
    echo "reloadLaunchAgents: ${label}: failed to hash ${new_plist}; skipping" >&2
    continue
  fi
  old_hash=""
  if [[ -r "$state_file" ]]; then
    old_hash=$(<"$state_file")
  fi
  is_pending=0
  if [[ -e "$pending_file" ]]; then
    is_pending=1
  fi

  if ((is_pending == 0)) && [[ -n "$old_hash" && "$old_hash" == "$new_hash" ]]; then
    continue
  fi

  if ((has_gui == 0)); then
    continue
  fi

  is_loaded=0
  if "$launchctl_bin" print "${domain}/${label}" >/dev/null 2>&1; then
    is_loaded=1
  fi

  if ((is_loaded == 0 && is_pending == 0)); then
    # Keep on-demand agents stopped; record the new hash for the next manual load.
    save_state "$state_file" "$new_hash" || true
    continue
  fi

  if ((is_loaded == 1 && is_pending == 1)) && [[ -n "$old_hash" && "$old_hash" == "$new_hash" ]]; then
    ((dry_run)) || rm -f "$pending_file"
    continue
  fi

  dst_plist="${agents_dir}/${label}.plist"
  if ! validate_installed_plist "$dst_plist" "$label" "$new_hash"; then
    continue
  fi

  if ((dry_run)); then
    if ((is_loaded)); then
      echo "reloadLaunchAgents: would reload ${domain}/${label}"
    else
      echo "reloadLaunchAgents: would bootstrap ${domain}/${label}"
    fi
    continue
  fi

  if ((is_loaded)); then
    # Mark pending before bootout; refuse to bootout if the marker cannot be saved.
    if ! save_state "$pending_file" "1"; then
      echo "reloadLaunchAgents: ${label}: cannot persist pending marker; skipping reload" >&2
      continue
    fi
    bootout_err=$("$launchctl_bin" bootout "${domain}/${label}" 2>&1)
    bootout_rc=$?
    retries=$bootout_retries
    while "$launchctl_bin" print "${domain}/${label}" >/dev/null 2>&1; do
      if ((retries <= 0)); then
        break
      fi
      sleep 0.1
      ((retries -= 1))
    done

    if "$launchctl_bin" print "${domain}/${label}" >/dev/null 2>&1; then
      # Keep .pending on timeout so a late unload retries bootstrap next run.
      echo "reloadLaunchAgents: failed to bootout ${domain}/${label} (exit ${bootout_rc}): ${bootout_err}" >&2
      continue
    fi

    # Re-validate after bootout in case the installed path changed in flight.
    if ! validate_installed_plist "$dst_plist" "$label" "$new_hash"; then
      continue
    fi
  fi

  if bootstrap_err=$("$launchctl_bin" bootstrap "$domain" "$dst_plist" 2>&1); then
    if "$launchctl_bin" print "${domain}/${label}" >/dev/null 2>&1; then
      echo "reloadLaunchAgents: reloaded ${domain}/${label}"
      save_state "$state_file" "$new_hash" || true
      rm -f "$pending_file"
    else
      echo "reloadLaunchAgents: bootstrap succeeded but did not load ${domain}/${label}" >&2
    fi
  else
    echo "reloadLaunchAgents: failed to bootstrap ${domain}/${label}: ${bootstrap_err}" >&2
  fi
done

exit 0
