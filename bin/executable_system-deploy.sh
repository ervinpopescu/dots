#!/bin/bash
# SYSTEM_DEPLOY_CAPABILITIES: dry-run,unified-diff
set -euo pipefail

# Standalone system configuration deployment helper for Linux hosts.
# Supports -n / --dry-run to preview unified diffs without modifying files.
# On macOS, /etc is managed by nix-darwin; on aslan, /etc is owned by archnet-cfg.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR=""
source_arg_set=0
DEST_ROOT="${SYSTEM_TARGET_DIR:-}"
while [[ "$DEST_ROOT" == */ && "$DEST_ROOT" != "/" ]]; do
  DEST_ROOT="${DEST_ROOT%/}"
done
if [ "$DEST_ROOT" = "/" ]; then
  DEST_ROOT=""
fi
changed_files=0

dry_run=0
if [ "${DRY_RUN:-0}" = "1" ] || [ "${SYSTEM_DEPLOY_DRY_RUN:-0}" = "1" ] || [ "${CHEZMOI_DRY_RUN:-0}" = "1" ]; then
  dry_run=1
fi

while [ $# -gt 0 ]; do
  case "$1" in
    -n | --dry-run)
      dry_run=1
      shift
      ;;
    -S | --source)
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "Error: $1 requires a non-empty directory path" >&2
        exit 1
      fi
      SOURCE_DIR="$2"
      source_arg_set=1
      shift 2
      ;;
    --source=*)
      SOURCE_DIR="${1#*=}"
      if [ -z "$SOURCE_DIR" ]; then
        echo "Error: --source requires a non-empty directory path" >&2
        exit 1
      fi
      source_arg_set=1
      shift
      ;;
    -h | --help)
      echo "Usage: system-deploy.sh [OPTIONS]"
      echo ""
      echo "Deploy system-level configurations to /etc, /usr, etc."
      echo ""
      echo "Options:"
      echo "  -n, --dry-run        Preview system changes and unified diffs without modifying files"
      echo "  -S, --source PATH    Use specified dots source directory"
      echo "  -h, --help           Show this help message"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      echo "Usage: system-deploy.sh [-n|--dry-run] [-S|--source PATH] [-h|--help]" >&2
      exit 1
      ;;
  esac
done

os_name="$(uname -s)"
case "$os_name" in
  Darwin)
    echo "Skipping system deployment on macOS: system-level configuration is managed by nix-darwin."
    exit 0
    ;;
  Linux) ;;
  *)
    echo "System deployment is not configured for platform: $os_name"
    exit 0
    ;;
esac

# aslan system-level /etc and system units are owned by archnet-cfg; dots is user-only there.
host_name="$(uname -n | tr '[:upper:]' '[:lower:]')"
case "$host_name" in
  aslan | aslan.*)
    echo "Skipping system deployment on aslan: system-level /etc and system units are owned by archnet-cfg."
    exit 0
    ;;
esac

is_dots_repo() {
  [ -f "$1/flake.nix" ] && [ -f "$1/nix/lib/profiles.nix" ] && [ -f "$1/system/etc/zsh/zshenv" ]
}

if [ "$source_arg_set" -eq 0 ] && [ "${SYSTEM_SOURCE_DIR+x}" = "x" ]; then
  SOURCE_DIR="$SYSTEM_SOURCE_DIR"
  source_arg_set=1
fi

if [ "$source_arg_set" -eq 1 ]; then
  if [ -z "$SOURCE_DIR" ]; then
    echo "Error: source directory must not be empty" >&2
    exit 1
  fi
  if [ ! -d "$SOURCE_DIR" ]; then
    echo "Error: source directory does not exist: $SOURCE_DIR" >&2
    exit 1
  fi
  SOURCE_DIR="$(cd "$SOURCE_DIR" && pwd)"
else
  git_worktree="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  if [ -n "$git_worktree" ] && is_dots_repo "$git_worktree"; then
    SOURCE_DIR="$(cd "$git_worktree" && pwd)"
  elif is_dots_repo "$SCRIPT_DIR/.."; then
    SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
  fi
fi

if [ -z "$SOURCE_DIR" ] || [ ! -d "$SOURCE_DIR/system" ]; then
  echo "Error: could not locate system source directory (pass -S/--source, set SYSTEM_SOURCE_DIR, or run from a dots checkout)" >&2
  exit 1
fi

SYSTEM_DIR="$SOURCE_DIR/system"
ARCH_DIR="$SYSTEM_DIR/arch"
MAC_SYSTEM_DIR="$SYSTEM_DIR/macos"

is_arch_linux() {
  local os_release="${SYSTEM_DEPLOY_OS_RELEASE:-/etc/os-release}"
  if [ -r "$os_release" ]; then
    grep -qE "^ID=(arch|\"arch\"|'arch')$" "$os_release"
    return $?
  fi
  if [ -n "${SYSTEM_DEPLOY_OS_RELEASE:-}" ]; then
    return 1
  fi
  [ -f /etc/arch-release ]
}

target_test() {
  local flag="$1" target="$2"
  test "$flag" "$target" || { [ -z "$DEST_ROOT" ] && sudo -n test "$flag" "$target" 2>/dev/null; }
}

target_exists() {
  target_test -e "$1" || target_test -L "$1"
}

check_dir_component() {
  if target_test -L "$1"; then
    echo "ERROR: refusing to traverse symlinked $2: $1" >&2
    return 1
  elif target_exists "$1" && ! target_test -d "$1"; then
    echo "ERROR: $2 is not a directory: $1" >&2
    return 1
  fi
}

validate_dest_root() {
  [ -n "$DEST_ROOT" ] || return 0
  local -a parts=()
  local cur="" rest="${DEST_ROOT#/}" part
  [[ "$DEST_ROOT" == /* ]] && cur="/"
  IFS='/' read -r -a parts <<< "$rest"
  for part in "${parts[@]}"; do
    [ -n "$part" ] || continue
    cur="${cur%/}/$part"
    [[ "$DEST_ROOT" == /* ]] || cur="${cur#/}"
    check_dir_component "$cur" "target root" || return 1
  done
}

validate_target_path() {
  local rel_dest="$1"
  local rel_trimmed="${rel_dest#/}"
  if [ -z "$rel_trimmed" ]; then
    echo "ERROR: empty target path" >&2
    return 1
  fi
  local -a parts=()
  IFS='/' read -r -a parts <<< "$rel_trimmed"
  local cur="$DEST_ROOT" last_idx=$((${#parts[@]} - 1)) i part
  for ((i = 0; i <= last_idx; i++)); do
    part="${parts[i]}"
    if [ -z "$part" ] || [ "$part" = "." ] || [ "$part" = ".." ]; then
      echo "ERROR: invalid target path component in $rel_dest" >&2
      return 1
    fi
    cur="$cur/$part"
    if [ "$i" -lt "$last_idx" ]; then
      check_dir_component "$cur" "parent directory" || return 1
    else
      if target_test -L "$cur"; then
        echo "ERROR: refusing to operate on symlink target: $rel_dest" >&2
        return 1
      fi
      if target_exists "$cur" && ! target_test -f "$cur"; then
        echo "ERROR: refusing to operate on non-regular target: $rel_dest" >&2
        return 1
      fi
    fi
  done
}

content_matches() {
  local src="$1" dest="$2"
  if [ -r "$dest" ]; then
    cmp -s "$src" "$dest" 2>/dev/null
    return $?
  fi
  if [ -z "$DEST_ROOT" ] && sudo -n test -r "$dest" 2>/dev/null; then
    sudo -n cmp -s "$src" "$dest" 2>/dev/null
    return $?
  fi
  return 2
}

get_metadata() {
  local target="$1"
  if [ -n "$DEST_ROOT" ]; then
    stat -c "%a %U %G" "$target" 2>/dev/null || echo ""
  else
    stat -c "%a %U %G" "$target" 2>/dev/null || sudo -n stat -c "%a %U %G" "$target" 2>/dev/null || echo ""
  fi
}

print_diff() {
  local src="$1" dest="$2" display_path="$3" is_new="$4"
  local -a diff_cmd=(diff -u)
  if diff --color=auto /dev/null /dev/null 2>/dev/null; then
    diff_cmd+=(--color=auto)
  fi

  if [ "$is_new" -eq 1 ]; then
    "${diff_cmd[@]}" --label /dev/null --label "b$display_path" /dev/null "$src" || true
  else
    if [ -r "$dest" ]; then
      "${diff_cmd[@]}" --label "a$display_path" --label "b$display_path" "$dest" "$src" || true
    elif [ -z "$DEST_ROOT" ] && sudo -n test -r "$dest" 2>/dev/null; then
      sudo -n "${diff_cmd[@]}" --label "a$display_path" --label "b$display_path" "$dest" "$src" || true
    else
      echo "WARN: cannot read $display_path without elevated permissions; diff unavailable"
    fi
  fi
}

install_file() {
  local src="$1" rel_dest="$2" mode=644 owner=root group=root
  local dest="$DEST_ROOT$rel_dest"
  local display_path="$rel_dest"

  validate_target_path "$rel_dest" || return 1

  local is_new=0
  if ! target_exists "$dest"; then
    is_new=1
  fi

  local content_differs=0 content_unverified=0
  if [ "$is_new" -eq 1 ]; then
    content_differs=1
  else
    local match_rc=0
    content_matches "$src" "$dest" || match_rc=$?
    if [ "$match_rc" -eq 1 ]; then
      content_differs=1
    elif [ "$match_rc" -eq 2 ]; then
      if [ "$dry_run" -eq 0 ] && [ -z "$DEST_ROOT" ]; then
        if ! sudo cmp -s "$src" "$dest" 2>/dev/null; then
          content_differs=1
        fi
      elif [ "$dry_run" -eq 0 ]; then
        content_differs=1
      else
        content_unverified=1
      fi
    fi
  fi

  local meta_differs=0
  local cur_mode="" cur_owner="" cur_group=""
  if [ "$is_new" -eq 0 ]; then
    local meta
    meta="$(get_metadata "$dest")"
    if [ -n "$meta" ]; then
      read -r cur_mode cur_owner cur_group <<< "$meta"
      if [[ "$cur_mode" =~ ^[0-7]+$ ]] && [ "$((8#$cur_mode))" -ne "$((8#$mode))" ]; then
        meta_differs=1
      fi
      if [ -z "$DEST_ROOT" ]; then
        if [ "$cur_owner" != "$owner" ] || [ "$cur_group" != "$group" ]; then
          meta_differs=1
        fi
      fi
    fi
  fi

  if [ "$dry_run" -eq 1 ]; then
    if [ "$is_new" -eq 1 ]; then
      echo "diff --git a$display_path b$display_path"
      echo "new file mode 100$mode ($owner:$group)"
      print_diff "$src" "$dest" "$display_path" 1
      changed_files=$((changed_files + 1))
    elif [ "$content_differs" -eq 1 ] || [ "$meta_differs" -eq 1 ]; then
      echo "diff --git a$display_path b$display_path"
      if [ "$meta_differs" -eq 1 ]; then
        if [[ "$cur_mode" =~ ^[0-7]+$ ]] && [ "$((8#$cur_mode))" -ne "$((8#$mode))" ]; then
          echo "mode: $cur_mode -> $mode"
        fi
        if [ -z "$DEST_ROOT" ] && { [ "$cur_owner" != "$owner" ] || [ "$cur_group" != "$group" ]; }; then
          echo "owner: $cur_owner:$cur_group -> $owner:$group"
        fi
      fi
      if [ "$content_differs" -eq 1 ]; then
        print_diff "$src" "$dest" "$display_path" 0
      elif [ "$content_unverified" -eq 1 ]; then
        echo "unverified (needs sudo)"
      else
        echo "(contents unchanged)"
      fi
      changed_files=$((changed_files + 1))
    elif [ "$content_unverified" -eq 1 ]; then
      echo "WARN: $display_path: unverified (needs sudo)"
    fi
  else
    if [ "$content_differs" -eq 1 ]; then
      echo "System file changed: $display_path"
      local dest_dir
      dest_dir="$(dirname "$dest")"
      local -a install_cmd=(install -T -m "$mode" -o "$owner" -g "$group" "$src" "$dest")
      local install_ok=0
      if [ -n "$DEST_ROOT" ]; then
        if [ "$(id -u)" -ne 0 ]; then
          install_cmd=(install -T -m "$mode" "$src" "$dest")
        fi
        if mkdir -p "$dest_dir" && "${install_cmd[@]}"; then
          install_ok=1
        fi
      else
        if sudo mkdir -p "$dest_dir" && sudo "${install_cmd[@]}"; then
          install_ok=1
        fi
      fi

      if [ "$install_ok" -ne 1 ]; then
        echo "ERROR: failed to install $display_path" >&2
        return 1
      fi
    elif [ "$meta_differs" -eq 1 ]; then
      local -a run_as=()
      [ -z "$DEST_ROOT" ] && run_as=(sudo)
      if ! ${run_as[@]+"${run_as[@]}"} chmod "$mode" "$dest" 2>/dev/null; then
        echo "ERROR: failed to chmod $display_path" >&2
        return 1
      fi
      if { [ -z "$DEST_ROOT" ] || [ "$(id -u)" -eq 0 ]; } && ! ${run_as[@]+"${run_as[@]}"} chown "$owner:$group" "$dest" 2>/dev/null; then
        echo "ERROR: failed to chown $display_path" >&2
        return 1
      fi
    fi
  fi
}

deploy_tree() {
  local source_root="$1"
  shift
  local -a find_args=("$source_root" -type f)
  local excluded
  for excluded in "$@"; do
    if [ -n "$excluded" ]; then
      find_args+=(! -path "$excluded/*")
    fi
  done

  local list_tmp
  list_tmp="$(mktemp)"
  if ! find "${find_args[@]}" -print0 > "$list_tmp" || ! LC_ALL=C sort -z -o "$list_tmp" "$list_tmp"; then
    rm -f "$list_tmp"
    echo "ERROR: failed to enumerate or sort system files under $source_root" >&2
    return 1
  fi

  local -a files=()
  local src
  while IFS= read -r -d '' src; do
    files+=("$src")
  done < "$list_tmp"
  rm -f "$list_tmp"

  for src in ${files[@]+"${files[@]}"}; do
    install_file "$src" "${src#"$source_root"}" || return 1
  done
}

validate_dest_root
# Common system files are always deployed. Subtrees for arch and macos are
# excluded from this pass.
deploy_tree "$SYSTEM_DIR" "$ARCH_DIR" "$MAC_SYSTEM_DIR"

if is_arch_linux && [ -d "$ARCH_DIR" ]; then
  deploy_tree "$ARCH_DIR"
fi

if [ "$dry_run" -eq 1 ]; then
  if [ "$changed_files" -eq 0 ]; then
    echo "No system file changes detected."
  else
    echo ""
    echo "[dry-run] $changed_files system file(s) would be changed. No system changes applied."
  fi
fi
