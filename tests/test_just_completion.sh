#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMP_FILE="$REPO_ROOT/private_dot_local/private_share/zsh/completions/_just"

if ! command -v zsh >/dev/null 2>&1 || ! command -v just >/dev/null 2>&1; then
  echo "SKIP: zsh or just not available"
  exit 0
fi

zsh -n "$COMP_FILE"

out=$(
  cd "$REPO_ROOT"
  zsh -f -c '
    source "$1"
    _describe() {
      local tag="" label="" arr=""
      while [[ $1 == -* ]]; do
        case "$1" in
          -t) tag="$2"; shift 2 ;;
          *) shift ;;
        esac
      done
      label="$1"; arr="$2"
      print -- "GROUP[$tag] $label"
      for item in "${(@P)arr}"; do
        print -- "  $item"
      done
    }
    _files() { print -- "FILES"; }
    _directories() { print -- "DIRS"; }
    _arguments() {
      print -- "ARGS[$words[1]@$CURRENT]: $*"
    }

    words=(just "")
    CURRENT=2
    PREFIX=""
    _just

    print -- "---FLAGS---"
    words=(just "--")
    CURRENT=2
    PREFIX="--"
    _just

    print -- "---PREFLIGHT---"
    words=(just preflight "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---BOOTSTRAP---"
    words=(just bootstrap "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---ARGS---"
    words=(just pytest "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---DIR---"
    words=(just -d "")
    CURRENT=3
    PREFIX=""
    _just
  ' _ "$COMP_FILE"
)

grep -q '^GROUP\[recipes-nix\] recipes (nix)$' <<<"$out"
grep -q '^  bootstrap:Host-aware preview: installs Nix if missing, preflights (pass --switch to activate) (\*args)$' <<<"$out"
grep -q '^GROUP\[options\] just options$' <<<"$out"
grep -q '^  --list:' <<<"$out"
grep -q '^ARGS\[preflight@2\]: 1:profile:(ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon)' <<<"$out"
grep -q '^ARGS\[bootstrap@2\]: .*--profile=\[host profile\]:profile:(lenovo cloudtop hp aslan macbook)' <<<"$out"
grep -q '^FILES$' <<<"$out"
grep -q '^DIRS$' <<<"$out"

if grep -q '^  AGENTS.md$' <<<"$out"; then
  echo "FAIL: recipe completion leaked working-directory files" >&2
  exit 1
fi

echo "PASS: _just completion"
