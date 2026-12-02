#!/usr/bin/env bash
# Bootstrap a fresh machine: install Nix (if missing), enable flakes, clone
# the dots repository, then hand off to `nix run .#bootstrap`.
#
#   curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash
#   curl -fsSL .../nix/bootstrap.sh | bash -s -- --switch
#
# Every option not listed below is forwarded to `nix run .#bootstrap`
# (--profile NAME, --switch, --system, --yes). Without --switch the handoff
# only builds and previews; nothing is activated.
set -euo pipefail

usage() {
  cat <<'USAGE'
usage: bootstrap.sh [--dir PATH] [--branch NAME] [--repo URL]
                    [--allow-cloudtop-install] [BOOTSTRAP_OPTION...]

  --dir PATH                Checkout location (default: ~/src/dots, or the
                            checkout containing this script)
  --branch NAME             Branch to clone (default: main)
  --repo URL                Repository URL (default: GitHub HTTPS)
  --allow-cloudtop-install  Permit the system-wide Nix installer on Cloudtop
                            (requires administrator approval)

Bootstrap options forwarded to `nix run .#bootstrap`:
  --profile NAME, --switch, --system, --yes
USAGE
}

repo_url=${DOTS_REPO_URL:-https://github.com/ervinpopescu/dots.git}
branch=${DOTS_BRANCH:-main}
branch_given=0
dots_dir=${DOTS_DIR:-}
allow_cloudtop_install=0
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
    --allow-cloudtop-install)
      allow_cloudtop_install=1
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      forward+=("$1")
      shift
      ;;
  esac
done

log() { printf '==> %s\n' "$*"; }
die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

: "${HOME:?HOME must be set}"

# When run from a checkout (./nix/bootstrap.sh), use that checkout.
if [[ -z $dots_dir && -n ${BASH_SOURCE[0]:-} && -f ${BASH_SOURCE[0]} ]]; then
  script_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
  if [[ -f $script_root/flake.nix ]]; then
    dots_dir=$script_root
  fi
fi
dots_dir=${dots_dir:-$HOME/src/dots}

is_cloudtop() {
  local config machine i
  case "$(uname -n)" in
    cloudtop | cloudtop.*) return 0 ;;
  esac
  if [[ ${DOTS_PROFILE:-} == cloudtop ]]; then
    return 0
  fi
  for ((i = 0; i < ${#forward[@]}; i++)); do
    case "${forward[$i]}" in
      --profile=cloudtop) return 0 ;;
      --profile)
        if ((i + 1 < ${#forward[@]})) && [[ ${forward[$((i + 1))]} == cloudtop ]]; then
          return 0
        fi
        ;;
    esac
  done
  config=${XDG_CONFIG_HOME:-$HOME/.config}/chezmoi/chezmoi.toml
  if [[ -r $config ]]; then
    machine=$(sed -nE 's/^[[:space:]]*machine[[:space:]]*=[[:space:]]*"([a-z]+)".*/\1/p' "$config" | head -n 1)
    if [[ $machine == cloudtop ]]; then
      return 0
    fi
  fi
  return 1
}

load_nix_profile() {
  local script rc=0
  for script in \
    /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh \
    "$HOME/.nix-profile/etc/profile.d/nix.sh"; do
    if [[ -r $script ]]; then
      set +u
      # shellcheck disable=SC1090
      . "$script" || rc=$?
      set -u
      return "$rc"
    fi
  done
  return 1
}

install_nix() {
  if command -v nix >/dev/null 2>&1 || { load_nix_profile && command -v nix >/dev/null 2>&1; }; then
    local store
    store=$(nix --extra-experimental-features nix-command config show store 2>/dev/null || true)
    # Only the default store lives in /nix/store; a chroot or remote store
    # (e.g. rootless `store = ~/nix-root`) must not trigger a root init.
    if [[ $store == auto || $store == daemon ]] && [[ ! -d /nix/store ]] && [[ $(uname -s) == Linux ]]; then
      # Arch's pacman `nix` package ships without an initialized store.
      log "Initializing the Nix store and daemon"
      sudo nix-store --init
      sudo systemctl enable --now nix-daemon.service
    fi
    log "Nix already installed: $(nix --version)"
    return
  fi

  if is_cloudtop && ((!allow_cloudtop_install)); then
    die "refusing the system-wide Nix installer on Cloudtop without administrator approval; rerun with --allow-cloudtop-install once approved"
  fi

  log "Installing Nix (official multi-user installer)"
  local installer rc=0
  installer=$(mktemp)
  cleanup_installer() { rm -f -- "${installer:-}"; }
  trap cleanup_installer EXIT
  curl -fsSL https://nixos.org/nix/install -o "$installer"
  if (: </dev/tty) 2>/dev/null; then
    sh "$installer" --daemon </dev/tty || rc=$?
  else
    sh "$installer" --daemon || rc=$?
  fi
  rm -f -- "$installer"
  trap - EXIT
  ((rc == 0)) || exit "$rc"
  load_nix_profile || die "Nix installed, but its shell profile was not found; open a new shell and rerun"
  command -v nix >/dev/null 2>&1 || die "nix is still not on PATH; open a new shell and rerun"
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

install_nix
enable_flakes
clone_repo

# Canonicalize before cd so relative --dir / DOTS_DIR paths still resolve.
dots_dir=$(cd -- "$dots_dir" && pwd)

log "Handing off to nix run $dots_dir#bootstrap"
cd "$dots_dir"
# When invoked as `curl ... | bash`, reconnect stdin to /dev/tty only when a
# controlling terminal can actually be opened (on headless runners `/dev/tty`
# passes `-r` yet fails to open with ENXIO).
if [[ ! -t 0 ]] && (: </dev/tty) 2>/dev/null; then
  # ${forward[@]+...} keeps empty arrays safe under `set -u` on macOS bash 3.2.
  DOTS_FLAKE=$dots_dir exec nix run "$dots_dir#bootstrap" -- ${forward[@]+"${forward[@]}"} </dev/tty
fi
DOTS_FLAKE=$dots_dir exec nix run "$dots_dir#bootstrap" -- ${forward[@]+"${forward[@]}"}
