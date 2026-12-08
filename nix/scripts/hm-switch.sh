#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
usage: hm-switch PROFILE [HOME_MANAGER_OPTION...]

Examples:
  hm-switch ervin@lenovo
  hm-switch ervinadrian@cloudtop --impure

Set HM_FLAKE to use a flake path other than the current directory.
USAGE
  exit 2
}

[[ $# -ge 1 ]] || usage
case "$1" in
  -h | --help)
    usage
    ;;
esac
profile=$1
shift

case "$profile" in
  -* | *[!A-Za-z0-9@._-]* | "")
    echo "invalid Home Manager profile: $profile" >&2
    exit 1
    ;;
esac

: "${HOME_MANAGER_BIN:?HOME_MANAGER_BIN must be set by the Nix wrapper}"
: "${HM_BACKUP_COMMAND:?HM_BACKUP_COMMAND must be set by the Nix wrapper}"
: "${HM_RESTORE_COMMAND:?HM_RESTORE_COMMAND must be set by the Nix wrapper}"
: "${NIX_BIN:?NIX_BIN must be set by the Nix wrapper}"
: "${HOME:?HOME must be set}"

is_chroot_store() {
  local store=${1:-}
  local path query param root_val
  local -a params=()

  [[ -n $store ]] || return 1

  case "$store" in
    /*)
      path=${store%%\?*}
      [[ $path != / ]] && return 0
      ;;
    local:///*)
      path=${store#local://}
      path=${path%%\?*}
      [[ $path != / ]] && return 0
      ;;
    local\?* | local://\?*) ;;
    *)
      return 1
      ;;
  esac

  if [[ $store == *\?* ]]; then
    query=${store#*\?}
    if [[ -n $query ]]; then
      IFS='&' read -ra params <<<"$query" || true
      for param in "${params[@]}"; do
        if [[ $param == root=* ]]; then
          root_val=${param#root=}
          if [[ -n $root_val && $root_val != / && $root_val != %2F && $root_val != %2f ]]; then
            return 0
          fi
        fi
      done
    fi
  fi

  return 1
}

ensure_profile_dir() {
  local state_home nix_state_dir current_user user_profiles_dir global_profiles_dir
  state_home=${XDG_STATE_HOME:-"$HOME/.local/state"}
  nix_state_dir=${NIX_STATE_DIR:-/nix/var/nix}
  current_user=${USER:-$(id -un)}
  user_profiles_dir="$state_home/nix/profiles"
  global_profiles_dir="$nix_state_dir/profiles/per-user/$current_user"

  if [[ ! -d $user_profiles_dir && ! -d $global_profiles_dir ]]; then
    mkdir -p -- "$user_profiles_dir"
  fi
}

if [[ ${HM_ALLOW_CHROOT_STORE:-0} != 1 ]]; then
  nix_store=$("$NIX_BIN" --extra-experimental-features nix-command config show store 2>/dev/null || true)
  if is_chroot_store "$nix_store"; then
    cat >&2 <<EOF
hm-switch: refusing activation with Nix chroot store: $nix_store
Home Manager creates symlinks in \$HOME targeting /nix/store/..., which only
exists inside nix's temporary mount namespace and becomes dangling once nix exits.
Dry-run preview (just bootstrap / hm-preflight) works with a chroot store;
activation requires a persistent host /nix installation (or set
HM_ALLOW_CHROOT_STORE=1 if /nix/store is persistently mounted on the host).
EOF
    exit 1
  fi
fi

ensure_profile_dir

current_generation() {
  local candidate
  for candidate in \
    "${XDG_STATE_HOME:-$HOME/.local/state}/home-manager/gcroots/current-home" \
    "$HOME/.local/share/home-manager/gcroots/current-home"; do
    if [[ -e $candidate ]]; then
      readlink -e -- "$candidate"
      return
    fi
  done
}

flake=${HM_FLAKE:-.}
state_root=${XDG_STATE_HOME:-"$HOME/.local/state"}/home-manager/collision-backups

old_umask=$(umask)
umask 077
mkdir -p -- "$state_root"
session=$(mktemp -d "$state_root/hm-before-nix-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
backup_id=${session##*/}
: >"$session/manifest"
printf 'pending\n' >"$session/status"
printf 'profile=%s\nflake=%s\ncreated=%s\n' \
  "$profile" "$flake" "$(date -u +%FT%TZ)" >"$session/metadata"
umask "$old_umask"

export HM_BACKUP_ID=$backup_id
export HM_BACKUP_SESSION=$session

restore_mode=--forward
for option in "$@"; do
  if [[ $option == --rollback ]]; then
    restore_mode=--rollback
  fi
done

hm_options=()
case "$profile" in
  *@cloudtop)
    hm_options+=(--impure)
    ;;
esac
hm_options+=("$@")
old_generation=$(current_generation || true)

if "$HOME_MANAGER_BIN" -B "$HM_BACKUP_COMMAND" switch \
  "${hm_options[@]}" --flake "$flake#$profile"; then
  new_generation=$(current_generation || true)
  if [[ -n $new_generation ]]; then
    "$HM_RESTORE_COMMAND" "$restore_mode" "$old_generation" "$new_generation" "$new_generation"
  fi
  if [[ -s "$session/manifest" ]]; then
    session_status=$(<"$session/status")
    if [[ $restore_mode != --rollback && $session_status != restored ]]; then
      printf 'active\n' >"$session/status"
      ln -sfn -- "$backup_id" "$state_root/latest"
    fi
    printf 'Backup manifest: %s\n' "$session/manifest"
  else
    rm -rf -- "$session"
    printf 'No unmanaged collisions required backup.\n'
  fi
else
  printf 'failed\n' >"$session/status"
  echo "Home Manager activation failed; retained manifest: $session/manifest" >&2
  exit 1
fi
