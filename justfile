set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

# List available recipes
default:
    @just --list --unsorted

# --- Nix activation & preview ---

# Host-aware preview (pass --switch or --system to activate)
[group('nix')]
bootstrap *args:
    @just _nix run .#bootstrap -- ${@+"$@"}

# Preview Home Manager path-level changes without activating (e.g. ervin@lenovo)
[group('nix')]
preflight profile *args:
    @just _nix run .#hm-preflight -- ${@+"$@"}

# Activate a Home Manager profile with manifest-backed collision backups
[group('nix')]
switch profile *args:
    @just _nix run .#hm-switch -- ${@+"$@"}

# Roll back a Home Manager profile and restore backed-up collisions
[group('nix')]
rollback profile *args:
    @profile="$1"; shift; just _nix run .#hm-switch -- "$profile" --rollback ${@+"$@"}

# Build the Apple Silicon nix-darwin system without activating
[group('nix')]
darwin-build:
    @just _nix build --no-link .#darwinConfigurations.macbook-apple-silicon.system

# Activate or roll back nix-darwin (uses darwin-switch once installed, else pinned CLI)
[group('nix')]
darwin-switch *args:
    #!/usr/bin/env bash
    set -euo pipefail
    if command -v darwin-switch >/dev/null 2>&1; then
        exec darwin-switch --flake .#macbook-apple-silicon ${@+"$@"}
    fi
    if ! command -v nix >/dev/null 2>&1 && [[ -r "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh" ]]; then
        # shellcheck disable=SC1091
        . "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh"
    fi
    nix_bin=$(command -v nix)
    exec sudo "$nix_bin" --extra-experimental-features "nix-command flakes" run \
        --inputs-from . nix-darwin#darwin-rebuild -- switch --flake .#macbook-apple-silicon ${@+"$@"}

# Build the Aslan System Manager config without activating
[group('nix')]
aslan-build:
    @just _nix build --no-link .#systemConfigs.aslan

# Activate the Aslan System Manager config (run on Aslan only)
[group('nix')]
aslan-switch:
    @just _nix run --inputs-from . system-manager -- switch --flake . --sudo

# --- Checks, tests & formatting ---

# Run the fast local gate: hygiene, unit suites, Nix eval, and Nix linters
[group('check')]
check: hygiene test nix-eval nix-lint

# Run pytest, Bash, and Node test suites
[group('check')]
test: pytest test-bash test-node

# Run Python tests using .venv
[group('check')]
pytest *args: venv
    #!/usr/bin/env bash
    set -euo pipefail
    PATH="$PWD/.venv/bin:$PATH" exec .venv/bin/pytest ${@+"$@"}

# Run all Bash test suites
[group('check')]
test-bash: venv
    #!/usr/bin/env bash
    set -euo pipefail
    export PATH="$PWD/.venv/bin:$PATH"
    for suite in tests/*.sh; do
        echo "=== $suite ==="
        bash "$suite"
    done

# Run all Node test suites
[group('check')]
test-node:
    node --test tests/*.test.mjs

# Run public repository hygiene checks across tracked files, identity, and commits
[group('check')]
hygiene base="origin/main":
    #!/usr/bin/env bash
    set -euo pipefail
    base="$1"
    if git rev-parse --verify "${base}^{commit}" >/dev/null 2>&1; then
        exec python3 tests/check_public_hygiene.py --all --check-git-ident --check-commits "${base}..HEAD"
    fi
    exec python3 tests/check_public_hygiene.py --all --check-git-ident

# Run non-Nix pre-commit hooks on all files
[group('check')]
lint *args:
    #!/usr/bin/env bash
    set -euo pipefail
    has_scope=false
    for arg in ${@+"$@"}; do
        case "$arg" in
            --files|--files=*|--all-files|-a)
                has_scope=true
                break
                ;;
        esac
    done
    if [[ "$has_scope" == false ]]; then
        set -- --all-files ${@+"$@"}
    fi
    exec env SKIP=nixfmt,nix-flake-check,home-manager-backup-restore-test,rendered-shellcheck pre-commit run ${@+"$@"}

# Fast cross-platform flake evaluation (no builds)
[group('check')]
nix-eval *args:
    @just _nix flake check --impure --all-systems --no-build ${@+"$@"}

# Full platform build and flake checks (parity, shells, backup/restore, outputs)
[group('check')]
nix-check *args:
    @just _nix flake check --impure -L ${@+"$@"}

# Check Nix formatting, statix, and deadnix using pinned flake inputs
[group('check')]
nix-lint:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! command -v nix >/dev/null 2>&1 && [[ -r "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh" ]]; then
        # shellcheck disable=SC1091
        . "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh"
    fi
    git ls-files -z '*.nix' | xargs -0 nix fmt -- --check
    nix run --inputs-from . nixpkgs#statix -- check .
    nix run --inputs-from . nixpkgs#deadnix -- --fail .

# Format all tracked .nix files with the flake's pinned nixfmt
[group('check')]
fmt:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! command -v nix >/dev/null 2>&1 && [[ -r "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh" ]]; then
        # shellcheck disable=SC1091
        . "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh"
    fi
    git ls-files -z '*.nix' | xargs -0 nix fmt --

# --- Setup & legacy ---

# Create or update the local Python test virtualenv from tests/requirements.txt
[group('setup')]
venv:
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ -x .venv/bin/pytest && -f .venv/.stamp && ! tests/requirements.txt -nt .venv/.stamp ]]; then
        exit 0
    fi
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install -r tests/requirements.txt
    touch .venv/.stamp

# Update flake.lock (all inputs, or pass specific input names)
[group('setup')]
flake-update *inputs:
    @just _nix flake update ${@+"$@"}

# Preview legacy chezmoi dotfiles and system changes safely
[group('setup')]
chezmoi-dry:
    chezmoi-dry-apply

[private]
_nix *args:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! command -v nix >/dev/null 2>&1 && [[ -r "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh" ]]; then
        # shellcheck disable=SC1091
        . "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh"
    fi
    exec nix ${@+"$@"}
