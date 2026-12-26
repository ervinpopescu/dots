#!/usr/bin/env bash
# Ensures DietrichGebert/ponytail and its companion ponytail-* skills are
# installed at user level (${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}).
# Never vendors ponytail into a repository.
#
# When all 6 SKILL.md files already exist and are non-empty, exits 0
# immediately with zero network or git calls. Otherwise shallow-clones
# ${PONYTAIL_REPO_URL:-https://github.com/DietrichGebert/ponytail.git} into a
# temporary directory, verifies skills/ponytail*/SKILL.md exist and no .exe,
# .dll, or symlink payloads are present, copies skills/ponytail* into the user
# skills directory, and cleans up the temporary clone on exit.
#
# Exit codes: 0 already installed or installed cleanly, 1 install/check failed.
# Usage: ensure_ponytail_skill.sh
# Tests: python3 -m unittest -v (in this directory)
set -euo pipefail

SKILLS_DIR="${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}"
if [ "$SKILLS_DIR" != "/" ]; then
  SKILLS_DIR="${SKILLS_DIR%/}"
fi
REPO_URL="${PONYTAIL_REPO_URL:-https://github.com/DietrichGebert/ponytail.git}"

SKILLS=(
  ponytail
  ponytail-review
  ponytail-audit
  ponytail-debt
  ponytail-gain
  ponytail-help
)

all_present=1
for skill in "${SKILLS[@]}"; do
  if [ ! -f "$SKILLS_DIR/$skill/SKILL.md" ] || [ ! -s "$SKILLS_DIR/$skill/SKILL.md" ]; then
    all_present=0
    break
  fi
done

if [ "$all_present" -eq 1 ]; then
  printf 'ponytail skill ok (%s/ponytail/SKILL.md)\n' "$SKILLS_DIR"
  exit 0
fi

if ! command -v git >/dev/null 2>&1; then
  printf 'git is required to install ponytail into %s\n' "$SKILLS_DIR" >&2
  exit 1
fi

tmp_base="${TMPDIR:-/tmp}"
if [ "$tmp_base" != "/" ]; then
  tmp_base="${tmp_base%/}"
fi
tmp_dir="$(mktemp -d "$tmp_base/ponytail-skill.XXXXXX")"
cleanup() {
  if [ -n "${tmp_dir:-}" ]; then
    rm -rf "$tmp_dir"
  fi
}
trap cleanup EXIT

clone_dir="$tmp_dir/repo"
if ! clone_err="$(GIT_TERMINAL_PROMPT=0 git clone --depth 1 "$REPO_URL" "$clone_dir" 2>&1)"; then
  printf 'Failed to clone ponytail repository (%s): %s\n' "$REPO_URL" "$clone_err" >&2
  exit 1
fi

bad_bin="$(find "$clone_dir" -mindepth 1 -name .git -prune -o \( -iname '*.exe' -o -iname '*.dll' \) -print -quit)"
if [ -n "$bad_bin" ]; then
  printf 'Refusing to install ponytail: unexpected .exe/.dll file in %s (%s)\n' \
    "$REPO_URL" "${bad_bin#"$clone_dir"/}" >&2
  exit 1
fi

if [ -L "$clone_dir/skills" ]; then
  printf 'Refusing to install ponytail: skills/ is a symlink in %s\n' "$REPO_URL" >&2
  exit 1
fi

for skill in "${SKILLS[@]}"; do
  if [ ! -f "$clone_dir/skills/$skill/SKILL.md" ] || [ ! -s "$clone_dir/skills/$skill/SKILL.md" ]; then
    printf 'Refusing to install ponytail: missing skills/%s/SKILL.md in %s\n' \
      "$skill" "$REPO_URL" >&2
    exit 1
  fi
done

bad_link="$(find "$clone_dir"/skills/ponytail* -type l -print -quit)"
if [ -n "$bad_link" ]; then
  printf 'Refusing to install ponytail: unexpected symlink in %s (%s)\n' \
    "$REPO_URL" "${bad_link#"$clone_dir"/}" >&2
  exit 1
fi

if ! mkdir -p "$SKILLS_DIR"; then
  printf 'Failed to create user skills directory: %s\n' "$SKILLS_DIR" >&2
  exit 1
fi

for src_dir in "$clone_dir"/skills/ponytail*; do
  [ -d "$src_dir" ] || continue
  skill_name="$(basename "$src_dir")"
  dest_dir="$SKILLS_DIR/$skill_name"
  if ! rm -rf "$dest_dir" 2>/dev/null || ! cp -RP "$src_dir" "$dest_dir"; then
    printf 'Failed to copy %s into %s\n' "$skill_name" "$SKILLS_DIR" >&2
    exit 1
  fi
done

printf 'ponytail skill ok (%s/ponytail/SKILL.md)\n' "$SKILLS_DIR"
