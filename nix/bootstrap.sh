#!/usr/bin/env bash
# Bootstrap a fresh machine: install Nix (interactively prompting root vs
# rootless when missing, or via --root / --rootless / NIX_INSTALL_MODE), enable
# flakes, clone the dots repository, then hand off to `nix run .#bootstrap`
# (or host-mode dots-bootstrap.sh on a rootless chroot store).
#
#   curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- --root
#   curl -fsSL .../nix/bootstrap.sh | bash -s -- --root --apply
#
# Every option not listed below is forwarded to `nix run .#bootstrap`
# (--profile NAME, --apply, --yes). Without --apply the handoff
# only builds and previews; nothing is activated.
set -euo pipefail

usage() {
  printf 'Usage: %s [options]\n\n' "$invoke_cmd"
  cat <<'USAGE'
Options:
  --dir PATH             Checkout location (default: ~/src/dots, or the
                         checkout containing this script)
  --branch NAME          Branch to clone (default: main)
  --repo URL             Repository URL (default: GitHub HTTPS)
  --root                 Install persistent multi-user /nix via the official
                         installer when Nix is missing (or upgrade for --apply)
  --rootless             Install rootless Nix CLI into
                         ~/.local/share/nix-rootless when Nix is missing
                         (Linux only; no sudo)
  --install-mode MODE    Install mode when Nix is missing: root or rootless

Environment:
  NIX_INSTALL_MODE       Fallback install mode (root or rootless); CLI flags
                         take precedence.
  NIX_FIRST_BUILD_UID,   Override Linux multi-user build UID base and GID
  NIX_BUILD_GROUP_ID     (auto-selected when unset)

When Nix (root or rootless) is already present, bootstrap proceeds without
prompts. When Nix is missing, an interactive terminal prompts for root vs
rootless; non-interactive runs require --root, --rootless, --install-mode, or
NIX_INSTALL_MODE. With --apply on a rootless chroot store, upgrading to
persistent multi-user /nix requires --root or interactive confirmation (unless
HM_ALLOW_CHROOT_STORE=1).

Bootstrap options forwarded to `nix run .#bootstrap`:
  --profile NAME, --apply, --yes
USAGE
}

log() { printf '==> %s\n' "$*"; }
die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

set_cli_install_mode() {
  local mode=$1 flag=$2
  case "$mode" in
    root | rootless) ;;
    *) die "invalid install mode '$mode' for $flag (expected 'root' or 'rootless')" ;;
  esac
  if [[ -n $cli_install_mode && $cli_install_mode != "$mode" ]]; then
    die "conflicting install mode options (--$cli_install_mode vs $flag)"
  fi
  cli_install_mode=$mode
}

strip_path_dir() {
  local target=${1%/} entry new_path=""
  local -a parts=()
  IFS=':' read -ra parts <<<"${PATH:-}"
  for entry in ${parts[@]+"${parts[@]}"}; do
    [[ ${entry%/} == "$target" ]] && continue
    new_path=${new_path:+$new_path:}$entry
  done
  PATH=$new_path
  export PATH
  hash -r 2>/dev/null || true
}

load_nix_profile() {
  local host_only=0 script
  if [[ ${1:-} == --host-only ]]; then
    host_only=1
  fi
  local -a candidates=(
    "${NIX_STATE_DIR:-/nix/var/nix}/profiles/default/etc/profile.d/nix-daemon.sh"
    "$HOME/.nix-profile/etc/profile.d/nix.sh"
  )
  if ((!host_only)); then
    candidates+=("${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh")
  fi
  for script in "${candidates[@]}"; do
    if [[ -r $script ]]; then
      set +u
      # shellcheck disable=SC1090
      . "$script" || true
      set -u
      if command -v nix >/dev/null 2>&1; then
        return 0
      fi
    fi
  done
  return 1
}

maybe_init_host_store() {
  local store=${1:-}
  # Only the default store lives in /nix/store; a chroot or remote store
  # (e.g. rootless `store = ~/nix-root`) must not trigger a root init.
  if [[ $store == auto || $store == daemon ]] && [[ ! -d /nix/store ]] && [[ $(uname -s) == Linux ]]; then
    # Arch's pacman `nix` package ships without an initialized store.
    log "Initializing the Nix store and daemon"
    sudo nix-store --init
    sudo systemctl enable --now nix-daemon.service
  fi
}

configure_linux_build_ids() {
  local user_count=${NIX_USER_COUNT:-32}
  if [[ ! $user_count =~ ^[1-9][0-9]*$ ]]; then
    return 0
  fi

  if [[ -z ${NIX_BUILD_GROUP_ID:-} ]]; then
    local existing_group existing_gid
    existing_group=$(getent group nixbld 2>/dev/null || true)
    if [[ -n $existing_group ]]; then
      existing_gid=$(awk -F: 'NR==1 {print $3}' <<<"$existing_group")
      if [[ $existing_gid =~ ^[0-9]+$ ]] && ((10#$existing_gid != 30000)); then
        export NIX_BUILD_GROUP_ID=$existing_gid
        log "Reusing existing nixbld group (NIX_BUILD_GROUP_ID=$existing_gid)"
      fi
    else
      local gid=30000
      while ((gid <= 59999)); do
        if ! getent group "$gid" >/dev/null 2>&1; then
          if ((gid != 30000)); then
            export NIX_BUILD_GROUP_ID=$gid
            log "Default Nix build GID 30000 is in use; using NIX_BUILD_GROUP_ID=$gid"
          fi
          break
        fi
        gid=$((gid + 1))
      done
      if ((gid > 59999)); then
        die "No free Nix build GID found in 30000-59999; set NIX_BUILD_GROUP_ID explicitly"
      fi
    fi
  fi

  if [[ -z ${NIX_FIRST_BUILD_UID:-} ]]; then
    local existing_entry existing_base
    existing_entry=$(getent passwd nixbld1 2>/dev/null || true)
    if [[ -n $existing_entry ]]; then
      existing_base=$(awk -F: 'NR==1 {print $3}' <<<"$existing_entry")
      if [[ ! $existing_base =~ ^[0-9]+$ ]]; then
        die "Unexpected UID '$existing_base' for existing nixbld1 user; set NIX_FIRST_BUILD_UID explicitly"
      fi
      local i uid entry entry_name
      for ((i = 1; i <= user_count; i++)); do
        uid=$((10#$existing_base + i - 1))
        entry=$(getent passwd "$uid" 2>/dev/null || true)
        if [[ -n $entry ]]; then
          entry_name=${entry%%:*}
          if [[ $entry_name != "nixbld$i" ]]; then
            die "Existing nixbld1 (UID $existing_base) conflicts with UID $uid ($entry_name); remove partial nixbld* users (userdel) and re-run so bootstrap can pick a free UID range, or pass NIX_FIRST_BUILD_UID"
          fi
        fi
      done
      if ((10#$existing_base != 30001)); then
        export NIX_FIRST_BUILD_UID=$existing_base
        log "Reusing existing nixbld1 UID range (NIX_FIRST_BUILD_UID=$existing_base)"
      fi
    else
      local base=30001 max_base=$((59999 - user_count + 1)) offset conflict found=0
      while ((base <= max_base)); do
        conflict=0
        for ((offset = 0; offset < user_count; offset++)); do
          if getent passwd "$((base + offset))" >/dev/null 2>&1; then
            base=$((base + offset + 1))
            conflict=1
            break
          fi
        done
        if ((!conflict)); then
          found=1
          break
        fi
      done
      if ((!found)); then
        die "No contiguous block of $user_count free UIDs found in 30001-59999; set NIX_FIRST_BUILD_UID explicitly"
      fi
      if ((base != 30001)); then
        export NIX_FIRST_BUILD_UID=$base
        log "Default Nix build UID range 30001-$((30001 + user_count - 1)) has collisions; using NIX_FIRST_BUILD_UID=$base"
      fi
    fi
  fi
}

run_multiuser_installer() {
  if [[ $(uname -s) == Linux ]] && command -v getent >/dev/null 2>&1; then
    configure_linux_build_ids
  fi
  log "Installing Nix (official multi-user installer)"
  local rc=0
  _nix_installer=$(mktemp)
  cleanup_installer() {
    if [[ -n ${_nix_installer:-} ]]; then
      rm -f -- "$_nix_installer"
    fi
  }
  trap cleanup_installer EXIT
  curl -fsSL https://nixos.org/nix/install -o "$_nix_installer"
  if (: </dev/tty) 2>/dev/null; then
    sh "$_nix_installer" --daemon </dev/tty || rc=$?
  else
    sh "$_nix_installer" --daemon || rc=$?
  fi
  rm -f -- "$_nix_installer"
  _nix_installer=
  trap - EXIT
  ((rc == 0)) || exit "$rc"
  load_nix_profile --host-only || die "Nix installed, but its shell profile was not found; open a new shell and rerun"
  command -v nix >/dev/null 2>&1 || die "nix is still not on PATH; open a new shell and rerun"
}

run_rootless_installer() {
  local kernel machine nix_arch rootless_dir bin_dir store_dir nix_job meta_url metadata meta_flat build_id expected_sha256 actual_sha256 url nix_version
  kernel=$(uname -s)
  if [[ $kernel != Linux ]]; then
    die "Rootless Nix is only supported on Linux; use --root on macOS"
  fi

  machine=$(uname -m)
  case "$machine" in
    x86_64 | amd64) nix_arch=x86_64 ;;
    aarch64 | arm64) nix_arch=aarch64 ;;
    *) die "Unsupported architecture for rootless Nix: $machine" ;;
  esac

  rootless_dir="${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless"
  bin_dir="$rootless_dir/bin"
  store_dir="${XDG_DATA_HOME:-$HOME/.local/share}/nix-root"
  nix_job=${NIX_ROOTLESS_JOB:-maintenance-2.36}

  if [[ -z ${NIX_ROOTLESS_URL:-} ]]; then
    meta_url="https://hydra.nixos.org/job/nix/${nix_job}/buildStatic.nix-cli.${nix_arch}-linux/latest"
    log "Resolving latest rootless Nix ($nix_job, $nix_arch)"
    metadata=$(curl -fsSL -H 'Accept: application/json' "$meta_url") ||
      die "Failed to fetch Hydra build metadata from $meta_url"
    meta_flat=$(printf '%s' "$metadata" | tr '\n' ' ')
    build_id=$(printf '%s\n' "$meta_flat" | grep -oE '"id"[[:space:]]*:[[:space:]]*[0-9]+' | head -n 1 | sed -nE 's/.*:[[:space:]]*([0-9]+).*/\1/p')
    expected_sha256=$(
      printf '%s\n' "$meta_flat" |
        tr '{}' '\n\n' |
        awk '/"name"[[:space:]]*:[[:space:]]*"nix"/ && /"sha256hash"[[:space:]]*:/' |
        sed -nE 's/.*"sha256hash"[[:space:]]*:[[:space:]]*"([0-9a-fA-F]{64})".*/\1/p' |
        head -n 1
    )
    if [[ ! $build_id =~ ^[0-9]+$ ]] || [[ ! $expected_sha256 =~ ^[0-9a-fA-F]{64}$ ]]; then
      die "Failed to parse Hydra build metadata from $meta_url"
    fi
    url="https://hydra.nixos.org/build/${build_id}/download/1/nix"
  else
    url=$NIX_ROOTLESS_URL
    expected_sha256=${NIX_ROOTLESS_SHA256:-}
  fi

  mkdir -p "$bin_dir" "$store_dir"
  _nix_rootless_tmp=$(mktemp "$bin_dir/.nix.tmp.XXXXXX")
  cleanup_rootless_tmp() {
    if [[ -n ${_nix_rootless_tmp:-} ]]; then
      rm -f -- "$_nix_rootless_tmp"
    fi
  }
  trap cleanup_rootless_tmp EXIT
  log "Installing rootless Nix into $rootless_dir"
  curl -fsSL "$url" -o "$_nix_rootless_tmp"

  if [[ -n $expected_sha256 ]]; then
    expected_sha256=$(printf '%s' "$expected_sha256" | tr '[:upper:]' '[:lower:]')
    if [[ ! $expected_sha256 =~ ^[0-9a-f]{64}$ ]]; then
      die "Invalid expected SHA-256 digest '$expected_sha256'"
    fi
    if command -v sha256sum >/dev/null 2>&1; then
      actual_sha256=$(sha256sum "$_nix_rootless_tmp" | awk '{print $1}')
    elif command -v shasum >/dev/null 2>&1; then
      actual_sha256=$(shasum -a 256 "$_nix_rootless_tmp" | awk '{print $1}')
    else
      die "Cannot verify rootless Nix SHA-256 checksum (neither sha256sum nor shasum found)"
    fi
    actual_sha256=$(printf '%s' "$actual_sha256" | tr '[:upper:]' '[:lower:]')
    if [[ $actual_sha256 != "$expected_sha256" ]]; then
      die "Rootless Nix SHA-256 verification failed for $url (expected $expected_sha256, got $actual_sha256)"
    fi
  fi

  chmod 0755 "$_nix_rootless_tmp"
  nix_version=$("$_nix_rootless_tmp" --version 2>/dev/null) ||
    die "Downloaded rootless Nix binary failed verification ($url)"
  mv -f "$_nix_rootless_tmp" "$bin_dir/nix"
  _nix_rootless_tmp=
  trap - EXIT

  cat >"$rootless_dir/env.sh" <<'EOF'
export PATH="${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/bin:$PATH"
export NIX_CONFIG="store = local://${XDG_DATA_HOME:-$HOME/.local/share}/nix-root
extra-experimental-features = nix-command flakes"
EOF

  load_nix_profile || die "Rootless Nix installed into $bin_dir, but its shell environment failed to load"
  command -v nix >/dev/null 2>&1 || die "nix is still not on PATH after rootless installation"
  log "Installed rootless Nix: $nix_version"
}

install_nix() {
  local store choice
  if command -v nix >/dev/null 2>&1 || load_nix_profile; then
    store=$(nix --extra-experimental-features nix-command config show store 2>/dev/null || true)
    maybe_init_host_store "$store"
    log "Nix already installed: $(nix --version)"
    return
  fi

  if [[ -z $install_mode ]]; then
    if [[ -t 0 ]]; then
      printf '%s\n' \
        "Nix is not installed. Choose an install mode:" \
        "  1) Root (multi-user /nix via official installer; requires sudo, supports --apply)" \
        "  2) Rootless (~/.local/share/nix-rootless; no sudo, Linux previews/CLI)" >&2
      printf 'Selection [1/2]: ' >&2
      choice=
      if ! IFS= read -r choice; then
        die "No selection received; re-run with '$invoke_cmd --root' or '$invoke_cmd --rootless'"
      fi
      case "$choice" in
        1 | root) install_mode=root ;;
        2 | rootless) install_mode=rootless ;;
        *) die "Invalid selection '$choice'; re-run with '$invoke_cmd --root' or '$invoke_cmd --rootless'" ;;
      esac
    else
      die "Nix is not installed and stdin is not interactive; re-run with '$invoke_cmd --root' (multi-user /nix) or '$invoke_cmd --rootless' (~/.local/share/nix-rootless)"
    fi
  fi

  case "$install_mode" in
    root) run_multiuser_installer ;;
    rootless) run_rootless_installer ;;
  esac
}

enable_flakes() {
  # Append extra-experimental-features so later lines win without clobbering
  # any features the user already enabled in NIX_CONFIG or nix.conf.
  export NIX_CONFIG="${NIX_CONFIG:+$NIX_CONFIG
}extra-experimental-features = nix-command flakes"
  local existing
  existing=$(env -u NIX_CONFIG nix --extra-experimental-features nix-command \
    config show experimental-features 2>/dev/null || true)
  if grep -qw nix-command <<<"$existing" && grep -qw flakes <<<"$existing"; then
    return
  fi
  local conf=${XDG_CONFIG_HOME:-$HOME/.config}/nix/nix.conf
  log "Enabling nix-command and flakes in $conf"
  mkdir -p "$(dirname "$conf")"
  touch "$conf"
  if ! grep -qE '^[[:space:]]*extra-experimental-features[[:space:]]*=.*nix-command.*flakes' "$conf"; then
    printf 'extra-experimental-features = nix-command flakes\n' >>"$conf"
  fi
}

has_real_git() {
  local git_bin
  git_bin=$(command -v git 2>/dev/null) || return 1
  if [[ $(uname -s) == Darwin && $git_bin == /usr/bin/git ]]; then
    # Apple's /usr/bin/git shim opens an interactive Xcode CLT prompt when CLT
    # is absent; fall back to nixpkgs#git unless CLT is already installed.
    xcode-select -p >/dev/null 2>&1 || return 1
  fi
  return 0
}

clone_repo() {
  if [[ -d $dots_dir ]]; then
    [[ -f $dots_dir/flake.nix ]] || die "$dots_dir exists but has no flake.nix (pass --dir or check out a branch with the Nix configuration)"
    log "Using existing checkout $dots_dir"
    if ((branch_given)); then
      local current
      current=$(git -C "$dots_dir" branch --show-current 2>/dev/null || true)
      [[ $current == "$branch" ]] || log "note: $dots_dir is on '${current:-detached}', not '$branch'; leaving it untouched"
    fi
    return
  fi
  log "Cloning $repo_url ($branch) into $dots_dir"
  mkdir -p "$(dirname "$dots_dir")"
  if has_real_git; then
    git clone --branch "$branch" "$repo_url" "$dots_dir"
  else
    nix shell nixpkgs#git --command git clone --branch "$branch" "$repo_url" "$dots_dir"
  fi
  [[ -f $dots_dir/flake.nix ]] || die "branch '$branch' has no flake.nix; pass --branch with the Nix configuration"
}

main() {
  # BASH_SOURCE[0] inside a function falls back to $0 (e.g. /bin/bash) when
  # reading from stdin (`curl ... | bash -s --`); BASH_SOURCE[1] is only set
  # when the script itself is a file on disk.
  local script_source=
  if [[ -n ${BASH_SOURCE[1]:-} && -n ${BASH_SOURCE[0]:-} && -f ${BASH_SOURCE[0]} ]]; then
    script_source=${BASH_SOURCE[0]}
  fi

  invoke_cmd=${DOTS_BOOTSTRAP_CMD:-}
  if [[ -z $invoke_cmd ]]; then
    if [[ -n $script_source ]]; then
      invoke_cmd="bash $script_source"
    else
      invoke_cmd="curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s --"
    fi
  fi

  repo_url=${DOTS_REPO_URL:-https://github.com/ervinpopescu/dots.git}
  branch=${DOTS_BRANCH:-main}
  branch_given=0
  dots_dir=${DOTS_DIR:-}
  want_apply=0
  cli_install_mode=
  forward=()

  while (($#)); do
    case "$1" in
      --dir)
        dots_dir=${2:?--dir requires a value}
        shift 2
        ;;
      --branch)
        branch=${2:?--branch requires a value}
        branch_given=1
        shift 2
        ;;
      --repo)
        repo_url=${2:?--repo requires a value}
        shift 2
        ;;
      --root)
        set_cli_install_mode root "$1"
        shift
        ;;
      --rootless)
        set_cli_install_mode rootless "$1"
        shift
        ;;
      --install-mode)
        [[ $# -ge 2 ]] || die "--install-mode requires a value (root or rootless)"
        set_cli_install_mode "$2" "$1"
        shift 2
        ;;
      --install-mode=*)
        set_cli_install_mode "${1#--install-mode=}" "--install-mode"
        shift
        ;;
      --allow-cloudtop-install)
        shift
        ;;
      -h | --help)
        usage
        exit 0
        ;;
      --)
        shift
        while (($#)); do
          if [[ $1 == --apply ]]; then
            want_apply=1
          fi
          forward+=("$1")
          shift
        done
        ;;
      *)
        if [[ $1 == --apply ]]; then
          want_apply=1
        fi
        forward+=("$1")
        shift
        ;;
    esac
  done

  install_mode=${cli_install_mode:-${NIX_INSTALL_MODE:-}}
  if [[ -n $install_mode && $install_mode != root && $install_mode != rootless ]]; then
    die "invalid NIX_INSTALL_MODE '$install_mode' (expected 'root' or 'rootless')"
  fi
  if [[ $install_mode == rootless ]] && ((want_apply)) && [[ ${HM_ALLOW_CHROOT_STORE:-0} != 1 ]]; then
    die "--rootless cannot be combined with --apply (Home Manager activation requires persistent /nix; run '$invoke_cmd --root --apply', omit --apply for a rootless preview, or set HM_ALLOW_CHROOT_STORE=1 inside nix-user-chroot)"
  fi

  : "${HOME:?HOME must be set}"

  # When run from a checkout (./nix/bootstrap.sh), use that checkout.
  local script_root
  if [[ -z $dots_dir && -n $script_source ]]; then
    script_root=$(cd "$(dirname "$script_source")/.." && pwd)
    if [[ -f $script_root/flake.nix ]]; then
      dots_dir=$script_root
    fi
  fi
  dots_dir=${dots_dir:-$HOME/src/dots}

  install_nix
  enable_flakes
  clone_repo

  # Canonicalize before cd so relative --dir / DOTS_DIR paths still resolve.
  dots_dir=$(cd -- "$dots_dir" && pwd)

  if [[ -r $dots_dir/nix/scripts/lib-chroot-store.sh ]]; then
    # shellcheck disable=SC1091
    . "$dots_dir/nix/scripts/lib-chroot-store.sh"
  fi

  local store rootless_bin switched_existing chroot_actions chroot_msg switch_answer
  local -a handoff_cmd=()
  store=$(nix --extra-experimental-features nix-command config show store 2>/dev/null || true)
  if ((want_apply)) && [[ ${HM_ALLOW_CHROOT_STORE:-0} != 1 ]] &&
    declare -F is_chroot_store >/dev/null 2>&1 && is_chroot_store "$store"; then
    rootless_bin=${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/bin
    strip_path_dir "$rootless_bin"
    unset NIX_CONFIG
    switched_existing=0
    if command -v nix >/dev/null 2>&1 || load_nix_profile --host-only; then
      switched_existing=1
    else
      chroot_actions="Run '$invoke_cmd' for dry-run preview, '$invoke_cmd --root --apply' to install persistent multi-user Nix and activate, or set HM_ALLOW_CHROOT_STORE=1 inside nix-user-chroot."
      chroot_msg="Home Manager --apply requires persistent /nix: on a bare chroot store ($store), symlinks created in \$HOME pointing to /nix/store/... dangle outside Nix's mount namespace. $chroot_actions"
      if [[ $install_mode == root ]]; then
        log "Upgrading from rootless chroot store ($store) to persistent multi-user Nix"
        run_multiuser_installer
      elif [[ -t 0 ]]; then
        printf '%s\n' "$chroot_msg" >&2
        printf 'Install persistent multi-user Nix (/nix, requires sudo) now? [y/N]: ' >&2
        switch_answer=
        IFS= read -r switch_answer || switch_answer=
        case "$switch_answer" in
          y | Y | yes | YES)
            run_multiuser_installer
            ;;
          *)
            die "Aborted --apply on chroot store ($store). $chroot_actions"
            ;;
        esac
      else
        die "$chroot_msg"
      fi
    fi

    store=$(nix --extra-experimental-features nix-command config show store 2>/dev/null || true)
    if is_chroot_store "$store"; then
      die "Nix is still configured to use a chroot store ($store); remove any persistent 'store =' setting from nix.conf (e.g. ${XDG_CONFIG_HOME:-$HOME/.config}/nix/nix.conf or /etc/nix/nix.conf) or set HM_ALLOW_CHROOT_STORE=1"
    fi
    if ((switched_existing)); then
      log "Switched to existing host Nix: $(nix --version)"
    fi
    maybe_init_host_store "$store"
    enable_flakes
  fi

  cd "$dots_dir"
  if [[ -f "$dots_dir/nix/scripts/dots-bootstrap.sh" ]] &&
    declare -F is_chroot_store >/dev/null 2>&1 && is_chroot_store "$store"; then
    log "Handing off to host-mode bootstrap ($dots_dir/nix/scripts/dots-bootstrap.sh)"
    export DOTS_BOOTSTRAP_HOST=1
    handoff_cmd=(bash "$dots_dir/nix/scripts/dots-bootstrap.sh")
  else
    log "Handing off to nix run $dots_dir#bootstrap"
    handoff_cmd=(nix run "$dots_dir#bootstrap" --)
  fi

  export DOTS_FLAKE=$dots_dir
  export DOTS_BOOTSTRAP_CMD=$invoke_cmd
  # When invoked as `curl ... | bash`, reconnect stdin to /dev/tty only when a
  # controlling terminal can actually be opened (on headless runners `/dev/tty`
  # passes `-r` yet fails to open with ENXIO).
  # ${forward[@]+...} keeps empty arrays safe under `set -u` on macOS bash 3.2.
  if [[ ! -t 0 ]] && (: </dev/tty) 2>/dev/null; then
    exec "${handoff_cmd[@]}" ${forward[@]+"${forward[@]}"} </dev/tty
  fi
  exec "${handoff_cmd[@]}" ${forward[@]+"${forward[@]}"}
}

main "$@"
