#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
usage: nix run .#bootstrap -- [--flake PATH] [--profile NAME] [--apply]
                              [--content] [--yes] [--impure] [--show-trace]
                              [--rollback] [-v]

Detects this host's profile, builds its configuration, and runs the
path-level plan preview. Nothing is activated unless --apply is given;
activation asks for confirmation unless --yes is also given.

Options:
  --flake PATH    Flake checkout directory (default: DOTS_FLAKE, ., or ~/src/dots)
  --profile NAME  lenovo, cloudtop, hp, aslan, or macbook (default: detect)
  --apply         Activate Home Manager (nix-darwin on the MacBook)
  --content       Show unified text diffs during plan preview
  --yes           Skip confirmation prompts
  --impure        Allow impure Nix evaluation
  --show-trace    Show Nix evaluation traces
  --rollback      Roll back to the previous generation (requires --apply)
  -v              Verbose output (requires --apply)
  -h, --help      Show this help

Set DOTS_FLAKE to use a flake path other than the current directory.
USAGE
}

flake=${DOTS_FLAKE:-}
profile=
do_apply=0
assume_yes=0
show_content=0
impure=0
show_trace=0
rollback=0
verbose=0
while (($#)); do
  case "$1" in
    --flake)
      [[ $# -ge 2 && -n $2 ]] || {
        echo "--flake requires a value" >&2
        exit 2
      }
      flake=$2
      shift 2
      ;;
    --flake=*)
      flake=${1#--flake=}
      [[ -n $flake ]] || {
        echo "--flake requires a value" >&2
        exit 2
      }
      shift
      ;;
    --profile)
      [[ $# -ge 2 && -n $2 ]] || {
        echo "--profile requires a value" >&2
        exit 2
      }
      profile=$2
      shift 2
      ;;
    --profile=*)
      profile=${1#--profile=}
      [[ -n $profile ]] || {
        echo "--profile requires a value" >&2
        exit 2
      }
      shift
      ;;
    --apply)
      do_apply=1
      shift
      ;;
    --content)
      show_content=1
      shift
      ;;
    --yes)
      assume_yes=1
      shift
      ;;
    --impure)
      impure=1
      shift
      ;;
    --show-trace)
      show_trace=1
      shift
      ;;
    --rollback)
      rollback=1
      shift
      ;;
    -v)
      verbose=1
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

if ((rollback && !do_apply)); then
  echo "--rollback requires --apply" >&2
  exit 2
fi
if ((rollback && show_content)); then
  echo "--content cannot be used with --rollback" >&2
  exit 2
fi
if ((verbose && !do_apply)); then
  echo "-v requires --apply" >&2
  exit 2
fi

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
      if [[ $(uname -s) == Linux && ! -f /etc/arch-release && ${USER:-$(id -un)} == ervinadrian ]]; then
        printf 'cloudtop\n'
        return 0
      fi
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

if ((verbose)) && [[ $profile == macbook ]]; then
  echo "-v is only supported for Home Manager profiles, not macbook" >&2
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

case "$profile" in
  macbook) hm_output=ervin@macbook-apple-silicon ;;
  cloudtop) hm_output=ervinadrian@cloudtop ;;
  *) hm_output=ervin@$profile ;;
esac

# hm-plan and hm-apply add --impure for ervinadrian@cloudtop themselves.
if [[ $profile == cloudtop && ! -d $HOME ]]; then
  echo "Cloudtop HOME ($HOME) does not exist" >&2
  exit 1
fi

nix_flags=()
((impure)) && nix_flags+=(--impure)
((show_trace)) && nix_flags+=(--show-trace)

plan_flags=()
((show_content)) && plan_flags+=(--content)
((show_content && assume_yes)) && plan_flags+=(--yes)
plan_flags+=(${nix_flags[@]+"${nix_flags[@]}"})

hm_apply_flags=()
((rollback)) && hm_apply_flags+=(--rollback)
hm_apply_flags+=(${nix_flags[@]+"${nix_flags[@]}"})
((verbose)) && hm_apply_flags+=(-v)

darwin_flags=()
((rollback)) && darwin_flags+=(--rollback)
darwin_flags+=(${nix_flags[@]+"${nix_flags[@]}"})

run_plan() {
  if [[ ${DOTS_BOOTSTRAP_HOST:-0} == 1 ]]; then
    local script_dir
    script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
    HM_FLAKE=$flake HM_PLAN_HOST=1 bash "$script_dir/hm-plan.sh" "$hm_output" ${plan_flags[@]+"${plan_flags[@]}"}
  else
    HM_FLAKE=$flake hm-plan "$hm_output" ${plan_flags[@]+"${plan_flags[@]}"}
  fi
}

run_apply() {
  if [[ ${DOTS_BOOTSTRAP_HOST:-0} == 1 ]]; then
    HM_FLAKE=$flake nix run "$flake#hm-apply" -- "$hm_output" ${hm_apply_flags[@]+"${hm_apply_flags[@]}"}
  else
    HM_FLAKE=$flake hm-apply "$hm_output" ${hm_apply_flags[@]+"${hm_apply_flags[@]}"}
  fi
}

echo "==> Profile: $profile (flake: $flake)"
if ((!rollback)); then
  echo "==> Plan for $hm_output (build only, no activation)"
  run_plan

  if [[ $profile == macbook ]]; then
    echo "==> Building nix-darwin system macbook-apple-silicon"
    nix build --no-link ${nix_flags[@]+"${nix_flags[@]}"} \
      "$flake#darwinConfigurations.macbook-apple-silicon.system"
  fi
fi

if ((do_apply)); then
  if [[ $profile == macbook ]]; then
    if ((rollback)); then
      darwin_prompt="Roll back nix-darwin macbook-apple-silicon?"
    else
      darwin_prompt="Activate nix-darwin macbook-apple-silicon?"
    fi
    if confirm "$darwin_prompt"; then
      if command -v darwin-apply >/dev/null 2>&1; then
        darwin-apply --flake "$flake#macbook-apple-silicon" ${darwin_flags[@]+"${darwin_flags[@]}"}
      else
        # First activation: resolve nix explicitly and pass experimental
        # features because sudo strips NIX_CONFIG and may reset PATH.
        nix_bin=$(command -v nix)
        sudo "$nix_bin" --extra-experimental-features "nix-command flakes" \
          run --inputs-from "$flake" nix-darwin#darwin-rebuild -- \
          switch --flake "$flake#macbook-apple-silicon" ${darwin_flags[@]+"${darwin_flags[@]}"}
      fi
    fi
  else
    if ((rollback)); then
      hm_prompt="Roll back Home Manager $hm_output?"
    else
      hm_prompt="Activate Home Manager $hm_output?"
    fi
    if confirm "$hm_prompt"; then
      run_apply
    fi
  fi
fi

if ((!do_apply)); then
  echo
  echo "Dry run complete; nothing was activated."
  if [[ -n ${DOTS_APPLY_CMD:-} ]]; then
    if [[ $flake == . || $flake == "$PWD" ]]; then
      echo "Activate with: $DOTS_APPLY_CMD $profile"
    else
      echo "Activate with: $DOTS_APPLY_CMD $profile --flake $flake"
    fi
  elif [[ -n ${DOTS_BOOTSTRAP_CMD:-} && $DOTS_BOOTSTRAP_CMD != *"|"* ]]; then
    echo "Activate with: $DOTS_BOOTSTRAP_CMD --profile $profile --apply"
  elif [[ ${DOTS_BOOTSTRAP_HOST:-0} == 1 ]]; then
    if [[ $flake == . ]]; then
      echo "Activate with: just apply $profile"
    else
      echo "Activate with: bash $flake/nix/bootstrap.sh --profile $profile --apply"
    fi
  else
    echo "Activate with: nix run $flake#bootstrap -- --flake $flake --profile $profile --apply"
  fi
fi
