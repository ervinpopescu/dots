#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
usage: hm-plan PROFILE [--flake PATH] [--content] [--yes] [--generation PATH] [NIX_BUILD_OPTION...]

Shows path-level additions, changes, collisions, and removals without activation.
--content prints unified text diffs and may reveal local secrets; it requires an
interactive confirmation unless --yes is also supplied.
--generation PATH diffs an already-built activation package instead of running
nix build (cannot be combined with extra NIX_BUILD_OPTION arguments).

Set HM_FLAKE to use a flake path other than the current directory.
USAGE
  exit 2
}

if ! declare -F is_chroot_store >/dev/null 2>&1; then
  # shellcheck disable=SC1091
  . "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib-chroot-store.sh"
fi

flake=${HM_FLAKE:-.}
profile=
show_content=0
assume_yes=0
prebuilt_generation=
has_generation=0
nix_options=()

while (($#)); do
  case "$1" in
    -h | --help)
      usage
      ;;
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
    --content)
      show_content=1
      shift
      ;;
    --yes)
      assume_yes=1
      shift
      ;;
    --generation)
      [[ $# -ge 2 && -n $2 ]] || {
        echo "--generation requires a non-empty path" >&2
        exit 2
      }
      prebuilt_generation=$2
      has_generation=1
      shift 2
      ;;
    --generation=*)
      prebuilt_generation=${1#--generation=}
      if [[ -z $prebuilt_generation ]]; then
        echo "--generation requires a non-empty path" >&2
        exit 2
      fi
      has_generation=1
      shift
      ;;
    --impure | --show-trace)
      nix_options+=("$1")
      shift
      ;;
    *)
      if [[ -z $profile ]]; then
        profile=$1
      else
        nix_options+=("$1")
      fi
      shift
      ;;
  esac
done

[[ -n $profile ]] || usage

case "$profile" in
  -* | *[!A-Za-z0-9@._-]* | "")
    echo "invalid Home Manager profile: $profile" >&2
    exit 1
    ;;
esac

if ((has_generation && ${#nix_options[@]} > 0)); then
  echo "--generation cannot be combined with extra nix build options: ${nix_options[*]}" >&2
  exit 2
fi

if ((show_content && !assume_yes)); then
  if [[ ! -t 0 ]]; then
    echo "--content requires an interactive terminal or --yes" >&2
    exit 1
  fi
  printf 'Content diffs may print secrets from existing files. Continue? [y/N] '
  read -r confirmation
  case "$confirmation" in
    y | Y | yes | YES) ;;
    *)
      echo "Cancelled."
      exit 1
      ;;
  esac
fi

if [[ ${HM_PLAN_HOST:-0} == 1 ]]; then
  nix_bin=${NIX_BIN:-nix}
  forward_flags=()
  if ((show_content)); then
    forward_flags+=(--content --yes)
  elif ((assume_yes)); then
    forward_flags+=(--yes)
  fi
  if ((has_generation)); then
    exec env -u HM_PLAN_HOST "$nix_bin" run "$flake#hm-plan" -- \
      "$profile" --generation "$prebuilt_generation" \
      ${forward_flags[@]+"${forward_flags[@]}"}
  fi
  attribute="$flake#homeConfigurations.\"$profile\".activationPackage"
  build_options=(build --no-link --print-out-paths)
  case "$profile" in
    *@cloudtop) build_options+=(--impure) ;;
  esac
  build_options+=(${nix_options[@]+"${nix_options[@]}"} "$attribute")
  generation=$("$nix_bin" "${build_options[@]}")
  if [[ -z $generation || $generation == *$'\n'* ]]; then
    echo "expected a single activation package path from nix build, got: ${generation:-<empty>}" >&2
    exit 1
  fi
  exec env -u HM_PLAN_HOST "$nix_bin" run "$flake#hm-plan" -- \
    "$profile" --generation "$generation" \
    ${forward_flags[@]+"${forward_flags[@]}"}
fi

: "${HM_STORE_DIR:?HM_STORE_DIR must be set by the Nix wrapper}"
: "${HOME:?HOME must be set}"

if ((has_generation)); then
  generation=$prebuilt_generation
else
  : "${NIX_BIN:?NIX_BIN must be set by the Nix wrapper}"
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  generation="$work/generation"
  attribute="$flake#homeConfigurations.\"$profile\".activationPackage"

  build_options=(build "$attribute" --out-link "$generation")
  case "$profile" in
    *@cloudtop) build_options+=(--impure) ;;
  esac
  build_options+=(${nix_options[@]+"${nix_options[@]}"})
  rc=0
  "$NIX_BIN" "${build_options[@]}" || rc=$?
  if ((rc != 0)); then
    nix_store=$("$NIX_BIN" --extra-experimental-features nix-command config show store 2>/dev/null || true)
    if is_chroot_store "$nix_store"; then
      impure_flag=
      case "$profile" in
        *@cloudtop) impure_flag=' --impure' ;;
      esac
      cat >&2 <<EOF
hm-plan: hint: if nix build failed with a diverted-store kernel namespace error
for chroot store ($nix_store), pre-build outside nix run instead:
  just plan $profile
  just plan
Or build in the outer namespace and pass --generation:
  gen=\$(nix build --no-link --print-out-paths$impure_flag '$attribute')
  nix run '$flake#hm-plan' -- '$profile' --generation "\$gen"
EOF
    fi
    exit "$rc"
  fi
fi

if [[ ! -d "$generation/home-files" ]]; then
  echo "activation package has no home-files tree: $generation" >&2
  exit 1
fi
new_files=$(readlink -e -- "$generation/home-files")

print_content_diff() {
  local status=$1 target=$2 generated=$3
  ((show_content)) || return 0

  case "$status" in
    ADD)
      if [[ -f "$generated" ]] &&
        { grep -Iq . "$generated" || [[ ! -s "$generated" ]]; }; then
        diff -u --label /dev/null --label "generated:$target" /dev/null "$generated" || true
      else
        echo "Binary or non-file content omitted: $target"
      fi
      ;;
    CHANGE | COLLISION)
      if [[ -f "$target" && -f "$generated" ]] &&
        { grep -Iq . "$target" || [[ ! -s "$target" ]]; } &&
        { grep -Iq . "$generated" || [[ ! -s "$generated" ]]; }; then
        diff -u --label "current:$target" --label "generated:$target" "$target" "$generated" || true
      else
        echo "Binary or non-file content omitted: $target"
      fi
      ;;
  esac
}

change_count=0
while IFS= read -r -d '' generated; do
  relative=${generated#"$new_files"/}
  target="$HOME/$relative"
  status=

  if [[ ! -e "$target" && ! -L "$target" ]]; then
    status=ADD
  elif [[ -L "$target" ]]; then
    current_source=$(readlink -- "$target")
    if [[ $current_source == "$generated" ]]; then
      continue
    fi
    case "$current_source" in
      "$HM_STORE_DIR"/*-home-manager-files/*)
        current_resolved=$(readlink -e -- "$target" 2>/dev/null || true)
        generated_resolved=$(readlink -e -- "$generated" 2>/dev/null || true)
        if [[ -n $current_resolved && $current_resolved == "$generated_resolved" ]]; then
          continue
        fi
        status=CHANGE
        ;;
      *) status=COLLISION ;;
    esac
  else
    status=COLLISION
  fi

  printf '%-9s %s\n' "$status" "$target"
  print_content_diff "$status" "$target" "$generated"
  ((change_count += 1))
done < <(find -H "$new_files" \( -type f -o -type l \) -print0 | sort -z)

case "$profile" in
  *@lenovo | *@cloudtop | *@hp)
    runtime_settings="${XDG_CONFIG_HOME:-$HOME/.config}/VSCodium/User/settings.json"
    if [[ ! -e "$runtime_settings" && ! -L "$runtime_settings" ]]; then
      printf '%-9s %s\n' INITIALIZE "$runtime_settings"
      ((change_count += 1))
    fi
    ;;
esac

state_home=${XDG_STATE_HOME:-"$HOME/.local/state"}
nix_state_dir=${NIX_STATE_DIR:-/nix/var/nix}
current_user=${USER:-$(id -un)}
current_profile=
if [[ -e "$state_home/nix/profiles/home-manager" ]]; then
  current_profile="$state_home/nix/profiles/home-manager"
elif [[ -e "$nix_state_dir/profiles/per-user/$current_user/home-manager" ]]; then
  current_profile="$nix_state_dir/profiles/per-user/$current_user/home-manager"
elif [[ -f "$state_home/home-manager/collision-backups/active-managed-generation" ]]; then
  IFS= read -r -d '' current_profile \
    <"$state_home/home-manager/collision-backups/active-managed-generation" || true
fi

if [[ -n "$current_profile" && -d "$current_profile/home-files" ]]; then
  current_files="$current_profile/home-files"
  while IFS= read -r -d '' current; do
    relative=${current#"$current_files"/}
    if [[ ! -e "$new_files/$relative" && ! -L "$new_files/$relative" ]]; then
      target="$HOME/$relative"
      printf '%-9s %s\n' REMOVE "$target"
      if ((show_content)) && [[ -f "$current" ]] &&
        { grep -Iq . "$current" || [[ ! -s "$current" ]]; }; then
        diff -u --label "current-generation:$target" --label /dev/null "$current" /dev/null || true
      fi
      ((change_count += 1))
    fi
  done < <(find -H "$current_files" \( -type f -o -type l \) -print0 | sort -z)
fi

if [[ -n "$current_profile" ]]; then
  current_store_path=$(readlink -e -- "$current_profile" 2>/dev/null || true)
  generation_store_path=$(readlink -e -- "$generation" 2>/dev/null || true)
  hm_store_resolved=$(readlink -e -- "$HM_STORE_DIR" 2>/dev/null || printf '%s' "$HM_STORE_DIR")
  nix_diff_bin=${NIX_BIN:-nix}
  if [[ -n "$current_store_path" && -n "$generation_store_path" &&
    "$current_store_path" == "$hm_store_resolved"/* &&
    "$generation_store_path" == "$hm_store_resolved"/* ]]; then
    if [[ "$current_store_path" == "$generation_store_path" ]]; then
      printf '\nNo package closure changes.\n'
    elif command -v "$nix_diff_bin" >/dev/null 2>&1; then
      if package_diff=$("$nix_diff_bin" --extra-experimental-features nix-command \
        store diff-closures "$current_store_path" "$generation_store_path" 2>/dev/null); then
        if [[ -n "$package_diff" ]]; then
          printf '\nPackage closure changes:\n%s\n' "$package_diff"
        else
          printf '\nNix reported no package version/size changes.\n'
        fi
      else
        echo "hm-plan: warning: package closure diff failed; skipping package summary" >&2
      fi
    else
      echo "hm-plan: warning: package closure diff failed; skipping package summary" >&2
    fi
  fi
fi

printf '\n%d managed path change(s); no files were activated.\n' "$change_count"
if ((!show_content)); then
  echo "Run again with --content to request unified text diffs."
fi
