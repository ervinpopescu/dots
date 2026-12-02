#!/usr/bin/env bash
set -euo pipefail

: "${HM_REAL_RM:?HM_REAL_RM must be set by the Nix wrapper}"
: "${HM_RENAME_NOREPLACE_BIN:?HM_RENAME_NOREPLACE_BIN must be set by the Nix wrapper}"
: "${HM_STORE_DIR:?HM_STORE_DIR must be set by the Nix wrapper}"
: "${HOME:?HOME must be set}"

HM_STORE_DIR=$(readlink -f -- "$HM_STORE_DIR")

force=0
recursive=0
end_of_options=0
operands=()
for argument in "$@"; do
  if ((end_of_options)); then
    operands+=("$argument")
    continue
  fi
  case "$argument" in
    --force | -f) force=1 ;;
    --recursive | -r | -R) recursive=1 ;;
    --verbose | -v) ;;
    --) end_of_options=1 ;;
    -*) exec "$HM_REAL_RM" "$@" ;;
    *) operands+=("$argument") ;;
  esac
done

if ((force || recursive || ${#operands[@]} != 1)); then
  exec "$HM_REAL_RM" "$@"
fi

target=${operands[0]}
case "$target" in
  "$HOME"/*) ;;
  *) exec "$HM_REAL_RM" "$@" ;;
esac

expected_identity=$(stat -c '%d:%i' -- "$target")
expected_source=
if [[ -L $target ]]; then
  expected_source=$(readlink -- "$target")
fi

checkpoint=${HM_REMOVE_TEST_CHECKPOINT_DIR:-}
if [[ -n $checkpoint ]]; then
  : >"$checkpoint/remove-target-observed.ready"
  while [[ ! -e $checkpoint/remove-target-observed.continue ]]; do
    sleep 0.01
  done
fi

dir=$(dirname -- "$target")
base=$(basename -- "$target")
staged=
for attempt in 1 2 3 4 5; do
  candidate="$dir/.${base}.hm-rm-stage-$$-$RANDOM-$attempt"
  if "$HM_RENAME_NOREPLACE_BIN" "$target" "$candidate"; then
    staged=$candidate
    break
  else
    rc=$?
    ((rc == 3)) || exit "$rc"
  fi
done
if [[ -z $staged ]]; then
  echo "could not allocate staging path for managed link removal: $target" >&2
  exit 1
fi

staged_identity=$(stat -c '%d:%i' -- "$staged")
if [[ $staged_identity == "$expected_identity" ]] &&
  [[ -L $staged ]] && [[ $(readlink -- "$staged") == "$expected_source" ]]; then
  case "$expected_source" in
    "$HM_STORE_DIR"/*-home-manager-files/*)
      "$HM_REAL_RM" -- "$staged"
      exit 0
      ;;
  esac
fi

if "$HM_RENAME_NOREPLACE_BIN" "$staged" "$target"; then
  printf 'Refusing to remove path that replaced a managed link: %s\n' "$target" >&2
else
  printf 'Retained changed path at staging path: %s\n' "$staged" >&2
fi
exit 1
