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

    print -- "---PLAN---"
    words=(just plan "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---PLAN-HM---"
    words=(just plan ervin@lenovo "")
    CURRENT=4
    PREFIX=""
    _just

    print -- "---APPLY---"
    words=(just apply "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---APPLY-HM---"
    words=(just apply ervin@lenovo "")
    CURRENT=4
    PREFIX=""
    _just

    print -- "---DARWIN-APPLY---"
    words=(just darwin-apply "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---FMT---"
    words=(just fmt "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---PREFLIGHT---"
    words=(just preflight "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---PREFLIGHT-HM---"
    words=(just preflight ervin@lenovo "")
    CURRENT=4
    PREFIX=""
    _just

    print -- "---BOOTSTRAP---"
    words=(just bootstrap "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---SWITCH---"
    words=(just switch "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---SWITCH-HM---"
    words=(just switch ervin@lenovo "")
    CURRENT=4
    PREFIX=""
    _just

    print -- "---DARWIN-SWITCH---"
    words=(just darwin-switch "")
    CURRENT=3
    PREFIX=""
    _just

    print -- "---ROLLBACK---"
    words=(just rollback "")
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
grep -q '^  plan:Preview host changes (bootstrap) or a specific Home Manager profile (\*args) \[alias: preflight\]$' <<<"$out"
grep -q '^  apply:Activate host configuration (prompts unless --yes) or a Home Manager profile (\*args) \[alias: switch\]$' <<<"$out"
grep -q '^  darwin-plan:Build the Apple Silicon nix-darwin system without activating \[alias: darwin-build\]$' <<<"$out"
grep -q '^  darwin-apply:Activate or roll back nix-darwin (uses darwin-apply once installed, else pinned CLI) (\*args) \[alias: darwin-switch\]$' <<<"$out"
grep -q '^GROUP\[recipes-check\] recipes (check)$' <<<"$out"
grep -q '^  validate:Validate flake evaluation and Nix lints without building$' <<<"$out"
grep -q '^  fmt:Format tracked \.nix files with pinned nixfmt (pass --check to verify) (\*args)$' <<<"$out"
grep -q '^GROUP\[recipes-setup\] recipes (setup)$' <<<"$out"
grep -q '^  init:Create or update the local Python test virtualenv from tests/requirements\.txt \[alias: venv\]$' <<<"$out"
grep -q '^  upgrade:Update flake\.lock (all inputs, or pass specific input names) (\*inputs) \[alias: flake-update\]$' <<<"$out"
grep -q '^  chezmoi-plan:Preview legacy chezmoi dotfiles and system changes safely \[alias: chezmoi-dry\]$' <<<"$out"
grep -q '^GROUP\[options\] just options$' <<<"$out"
grep -q '^  --list:' <<<"$out"
grep -q '^ARGS\[plan@2\]: 1:profile:(ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon lenovo cloudtop hp aslan macbook) .*--profile=\[host profile\]:profile:(lenovo cloudtop hp aslan macbook) --content\[print unified text diffs' <<<"$out"
grep -q '^ARGS\[plan@3\]: --flake=\[flake checkout directory\]:path:_directories --content\[print unified text diffs.*--show-trace\[show evaluation traces\] .*--help\[show help\]$' <<<"$out"
grep -q '^ARGS\[apply@2\]: 1:profile:(ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon lenovo cloudtop hp aslan macbook) .*--profile=\[host profile\]:profile:(lenovo cloudtop hp aslan macbook) --yes\[skip confirmation prompts\] --rollback\[' <<<"$out"
grep -q '^ARGS\[apply@3\]: --flake=\[flake checkout directory\]:path:_directories --rollback\[roll back to the previous generation\].*-v\[verbose output\]$' <<<"$out"
grep -q '^ARGS\[rollback@2\]: 1:profile:(ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon) --flake=\[flake checkout directory\]:path:_directories ' <<<"$out"
grep -q '^ARGS\[darwin-apply@2\]: --rollback\[.*--switch-generation\[switch to a specific generation\]:generation:' <<<"$out"
grep -q '^ARGS\[fmt@2\]: --check\[' <<<"$out"
grep -q '^ARGS\[preflight@2\]: 1:profile:(ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon lenovo cloudtop hp aslan macbook) .*--profile=\[host profile\]:profile:(lenovo cloudtop hp aslan macbook)' <<<"$out"
grep -q '^ARGS\[preflight@3\]: --flake=\[flake checkout directory\]:path:_directories --content\[print unified text diffs.*--show-trace\[show evaluation traces\] .*--help\[show help\]$' <<<"$out"
grep -q '^ARGS\[bootstrap@2\]: .*--profile=\[host profile\]:profile:(lenovo cloudtop hp aslan macbook) --apply\[activate Home Manager or nix-darwin\] --content\[' <<<"$out"
grep -q '^ARGS\[switch@2\]: 1:profile:(ervin@lenovo ervinadrian@cloudtop ervin@hp ervin@aslan ervin@macbook-apple-silicon lenovo cloudtop hp aslan macbook) .*--profile=\[host profile\]:profile:(lenovo cloudtop hp aslan macbook)' <<<"$out"
grep -q '^ARGS\[switch@3\]: --flake=\[flake checkout directory\]:path:_directories --rollback\[roll back to the previous generation\].*-v\[verbose output\]$' <<<"$out"
grep -q '^ARGS\[darwin-switch@2\]: --rollback\[.*--switch-generation\[switch to a specific generation\]:generation:' <<<"$out"
grep -q '^FILES$' <<<"$out"
grep -q '^DIRS$' <<<"$out"

if grep -q '^  bootstrap:' <<<"$out"; then
  echo "FAIL: private bootstrap recipe leaked into recipe completion" >&2
  exit 1
fi

if grep -q '^  AGENTS.md$' <<<"$out"; then
  echo "FAIL: recipe completion leaked working-directory files" >&2
  exit 1
fi

echo "PASS: _just completion"
