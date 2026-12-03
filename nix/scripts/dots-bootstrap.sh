#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
usage: nix run .#bootstrap -- [--flake PATH] [--profile NAME] [--switch] [--system] [--yes]

Detects this host's profile, builds its configuration, and runs the
path-level preflight. Nothing is activated unless --switch or --system is
given; each activation asks for confirmation unless --yes is also given.

Options:
  --flake PATH    Flake checkout directory (default: DOTS_FLAKE, ., or ~/src/dots)
  --profile NAME  lenovo, cloudtop, hp, aslan, or macbook (default: detect)
  --switch        Activate Home Manager (nix-darwin on the MacBook)
  --system        Aslan only: activate System Manager (/etc)
  --yes           Skip confirmation prompts
  -h, --help      Show this help

Set DOTS_FLAKE to use a flake path other than the current directory.
USAGE
}

flake=${DOTS_FLAKE:-}
profile=
do_switch=0
do_system=0
assume_yes=0
while (($#)); do
  case "$1" in
    --flake)
      [[ $# -ge 2 ]] || {
        echo "--flake requires a value" >&2
        exit 2
      }
      flake=$2
      shift 2
      ;;
    --flake=*)
      flake=${1#--flake=}
      shift
      ;;
    --profile)
      [[ $# -ge 2 ]] || {
        echo "--profile requires a value" >&2
        exit 2
      }
      profile=$2
      shift 2
      ;;
    --profile=*)
      profile=${1#--profile=}
      shift
      ;;
    --switch)
      do_switch=1
      shift
      ;;
    --system)
      do_system=1
      shift
      ;;
    --yes)
      assume_yes=1
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

: "${HOME:?HOME must be set}"
if [[ -z $flake ]]; then
  if [[ -f ./flake.nix ]]; then
    flake=.
  elif [[ -f $HOME/src/dots/flake.nix ]]; then
    flake=$HOME/src/dots
  else
    flake=.
  fi
fi
if [[ ! -f "$flake/flake.nix" ]]; then
  echo "no flake.nix in $flake; run from the dots checkout, pass --flake, or set DOTS_FLAKE" >&2
  exit 1
fi

normalize_profile() {
  case "$1" in
    lenovo | cloudtop | hp | aslan | macbook) printf '%s\n' "$1" ;;
    hetzner) printf 'aslan\n' ;;
    *) return 1 ;;
  esac
}

detect_profile() {
  local kernel machine config host
  kernel=$(uname -s)
  if [[ $kernel == Darwin ]]; then
    machine=$(uname -m)
    if [[ $machine != arm64 ]]; then
      echo "only Apple Silicon MacBooks are supported (found $machine)" >&2
      return 1
    fi
    printf 'macbook\n'
    return
  fi

  # Reuse the profile chosen during the existing chezmoi setup when present.
  config=${XDG_CONFIG_HOME:-$HOME/.config}/chezmoi/chezmoi.toml
  if [[ -r $config ]]; then
    machine=$(sed -nE 's/^[[:space:]]*machine[[:space:]]*=[[:space:]]*"([a-z]+)".*/\1/p' "$config" | head -n 1)
    if [[ -n $machine ]] && normalize_profile "$machine"; then
      return
    fi
  fi

  host=$(uname -n)
  case "$host" in
    cloudtop | cloudtop.*) printf 'cloudtop\n' ;;
    lenovo | lenovo.*) printf 'lenovo\n' ;;
    hp | hp.*) printf 'hp\n' ;;
    aslan | aslan.*) printf 'aslan\n' ;;
    *)
      echo "cannot detect the profile for host '$host'; pass --profile" >&2
      return 1
      ;;
  esac
}

if [[ -n $profile ]]; then
  profile=$(normalize_profile "$profile") || {
    echo "unknown profile; expected lenovo, cloudtop, hp, aslan, or macbook" >&2
    exit 2
  }
else
  profile=$(detect_profile)
fi

if ((do_system)) && [[ $profile != aslan ]]; then
  echo "--system only applies to aslan (profile is $profile)" >&2
  exit 2
fi

confirm() {
  ((assume_yes)) && return 0
  if [[ ! -t 0 ]]; then
    echo "$1 needs an interactive terminal or --yes" >&2
    exit 1
  fi
  local answer
  printf '%s [y/N] ' "$1"
  read -r answer
  case "$answer" in
    y | Y | yes | YES) return 0 ;;
    *)
      echo "Skipped."
      return 1
      ;;
  esac
}

if [[ $profile == macbook ]]; then
  hm_output=ervin@macbook-apple-silicon
else
  hm_output=ervin@$profile
fi

# hm-preflight and hm-switch add --impure for ervin@cloudtop themselves.
if [[ $profile == cloudtop && ! -d $HOME ]]; then
  echo "Cloudtop HOME ($HOME) does not exist" >&2
  exit 1
fi

echo "==> Profile: $profile (flake: $flake)"
echo "==> Preflight for $hm_output (build only, no activation)"
HM_FLAKE=$flake hm-preflight "$hm_output"

if [[ $profile == macbook ]]; then
  echo "==> Building nix-darwin system macbook-apple-silicon"
  nix build --no-link "$flake#darwinConfigurations.macbook-apple-silicon.system"
fi
if ((do_system)); then
  echo "==> Building System Manager configuration for aslan"
  nix build --no-link "$flake#systemConfigs.aslan"
fi

if ((do_switch)); then
  if [[ $profile == macbook ]]; then
    if confirm "Activate nix-darwin macbook-apple-silicon?"; then
      if command -v darwin-switch >/dev/null 2>&1; then
        darwin-switch --flake "$flake#macbook-apple-silicon"
      else
        # First activation: resolve nix explicitly and pass experimental
        # features because sudo strips NIX_CONFIG and may reset PATH.
        nix_bin=$(command -v nix)
        sudo "$nix_bin" --extra-experimental-features "nix-command flakes" \
          run --inputs-from "$flake" nix-darwin#darwin-rebuild -- \
          switch --flake "$flake#macbook-apple-silicon"
      fi
    fi
  elif confirm "Activate Home Manager $hm_output?"; then
    HM_FLAKE=$flake hm-switch "$hm_output"
  fi
fi

if ((do_system)); then
  echo "System Manager has no rollback: keep root backups of every affected path."
  if confirm "Activate System Manager on aslan (/etc)?"; then
    nix run --inputs-from "$flake" system-manager -- switch --flake "$flake" --sudo
    echo "==> Validate now:"
    echo "    sudo fail2ban-client -t && sudo sshd -t"
    echo "    sudo promtool check config /etc/prometheus/prometheus.yml"
    echo "    sudo systemctl status fail2ban calibre-server --no-pager"
  fi
fi

if ((!do_switch && !do_system)); then
  echo
  echo "Dry run complete; nothing was activated."
  echo "Activate with: nix run $flake#bootstrap -- --flake $flake --profile $profile --switch"
  if [[ $profile == aslan ]]; then
    echo "System files:  nix run $flake#bootstrap -- --flake $flake --profile aslan --system"
  fi
fi
