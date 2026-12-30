set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

# List available recipes
default:
    @just --list --unsorted

# --- Nix lifecycle ---

# Preview host changes (bootstrap) or a specific Home Manager profile
[group('nix')]
plan *args:
    @just _dispatch plan ${@+"$@"}

# Activate host configuration (prompts unless --yes) or a Home Manager profile
[group('nix')]
apply *args:
    @just _dispatch apply ${@+"$@"}

# Roll back a Home Manager profile and restore backed-up collisions
[group('nix')]
rollback profile *args:
    @profile="$1"; shift; just _nix run .#hm-apply -- "$profile" --rollback ${@+"$@"}

# Build the Apple Silicon nix-darwin system without activating
[group('nix')]
darwin-plan:
    @just _nix build --no-link .#darwinConfigurations.macbook-apple-silicon.system

# Activate or roll back nix-darwin (uses darwin-apply once installed, else pinned CLI)
[group('nix')]
darwin-apply *args:
    #!/usr/bin/env bash
    set -euo pipefail
    if command -v darwin-apply >/dev/null 2>&1; then
        exec darwin-apply --flake .#macbook-apple-silicon ${@+"$@"}
    fi
    exec just _with-nix bash -euo pipefail -c '
        nix_bin=$(command -v nix)
        exec sudo "$nix_bin" --extra-experimental-features "nix-command flakes" run \
            --inputs-from . nix-darwin#darwin-rebuild -- switch --flake .#macbook-apple-silicon ${@+"$@"}
    ' _ ${@+"$@"}

# --- Checks, tests & formatting ---

# Run the fast local gate: hygiene, unit suites, and Nix validation
[group('check')]
check: hygiene test validate

# Validate flake evaluation and Nix lints without building
[group('check')]
validate: nix-eval nix-lint

# Format tracked .nix files with pinned nixfmt (pass --check to verify)
[group('check')]
fmt *args:
    @git ls-files -z '*.nix' | xargs -0 just _nix fmt -- ${@+"$@"}

# Run pytest, Bash, and Node test suites
[group('check')]
test: pytest test-bash test-node

# Run Python tests using .venv
[group('check')]
pytest *args: init
    #!/usr/bin/env bash
    set -euo pipefail
    PATH="$PWD/.venv/bin:$PATH" exec .venv/bin/pytest ${@+"$@"}

# Run all Bash test suites
[group('check')]
test-bash: init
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
    @just fmt --check
    @just _nix run --inputs-from . nixpkgs#statix -- check .
    @just _nix run --inputs-from . nixpkgs#deadnix -- --fail .

# --- Setup & legacy ---

# Create or update the local Python test virtualenv from tests/requirements.txt
[group('setup')]
init:
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ -x .venv/bin/pytest && -f .venv/.stamp && ! tests/requirements.txt -nt .venv/.stamp ]]; then
        exit 0
    fi
    if command -v uv >/dev/null 2>&1; then
        uv venv --python 3.13 --clear .venv
        uv pip install --python .venv/bin/python -r tests/requirements.txt
    else
        python3 -m venv .venv
        .venv/bin/pip install --upgrade pip
        .venv/bin/pip install -r tests/requirements.txt
    fi
    touch .venv/.stamp

# Update flake.lock (all inputs, or pass specific input names)
[group('setup')]
upgrade *inputs:
    @just _nix flake update ${@+"$@"}

# Pin Pi extensions to their latest npm versions and git commits
[group('setup')]
pi-ext-update:
    python3 nix/scripts/pi-ext-update.py
    @git diff --stat -- nix/home/profiles/agents.nix dot_pi/private_agent/settings.json.tmpl

# Preview legacy chezmoi dotfiles and system changes safely
[group('setup')]
chezmoi-plan:
    ./bin/executable_chezmoi-dry-apply

# --- Backward-compatible aliases ---

alias preflight := plan
alias switch := apply
alias darwin-build := darwin-plan
alias darwin-switch := darwin-apply
alias venv := init
alias flake-update := upgrade
alias chezmoi-dry := chezmoi-plan

[private]
_dispatch mode *args:
    #!/usr/bin/env bash
    set -euo pipefail
    mode="$1"
    shift
    if [[ "$mode" == plan ]]; then
        for arg in ${@+"$@"}; do
            case "$arg" in
                --switch|--apply)
                    echo "plan is preview-only; use 'just apply' to activate" >&2
                    exit 2
                    ;;
            esac
        done
    fi
    target=""
    rest=()
    skip_next=0
    for arg in ${@+"$@"}; do
        if ((skip_next)); then
            rest+=("$arg")
            skip_next=0
            continue
        fi
        case "$arg" in
            --flake|--profile)
                rest+=("$arg")
                skip_next=1
                ;;
            -*)
                rest+=("$arg")
                ;;
            *)
                if [[ -z "$target" ]]; then
                    target="$arg"
                else
                    rest+=("$arg")
                fi
                ;;
        esac
    done
    case "$target" in
        *@*)
            if [[ "$mode" == plan ]]; then
                exec just _with-nix env HM_PLAN_HOST=1 bash nix/scripts/hm-plan.sh "$target" ${rest[@]+"${rest[@]}"}
            fi
            exec just _nix run .#hm-apply -- "$target" ${rest[@]+"${rest[@]}"}
            ;;
        lenovo|cloudtop|hp|aslan|macbook|hetzner)
            if [[ "$mode" == plan ]]; then
                exec env DOTS_APPLY_CMD="just apply" just bootstrap --profile "$target" ${rest[@]+"${rest[@]}"}
            fi
            exec just bootstrap --profile "$target" --apply ${rest[@]+"${rest[@]}"}
            ;;
        *)
            if [[ "$mode" == plan ]]; then
                exec env DOTS_APPLY_CMD="just apply" just bootstrap ${@+"$@"}
            fi
            exec just bootstrap --apply ${@+"$@"}
            ;;
    esac

[private]
bootstrap *args:
    @DOTS_BOOTSTRAP_CMD="just bootstrap" bash nix/bootstrap.sh ${@+"$@"}

[private]
_with-nix *cmd:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! command -v nix >/dev/null 2>&1; then
        for _nix_env in \
            "${NIX_STATE_DIR:-/nix/var/nix}/profiles/default/etc/profile.d/nix-daemon.sh" \
            "$HOME/.nix-profile/etc/profile.d/nix.sh" \
            "${XDG_DATA_HOME:-$HOME/.local/share}/nix-rootless/env.sh"; do
            if [[ -r "$_nix_env" ]]; then
                set +u
                # shellcheck disable=SC1090
                . "$_nix_env" || true
                set -u
                if command -v nix >/dev/null 2>&1; then
                    break
                fi
            fi
        done
    fi
    exec ${@+"$@"}

[private]
_nix *args:
    @just _with-nix nix ${@+"$@"}
