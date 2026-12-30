#!/usr/bin/env bash
set -euo pipefail

# Dispatch tests for justfile recipes using a stubbed `nix` binary.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if ! command -v just >/dev/null 2>&1; then
  echo "SKIP: just not available"
  exit 0
fi

passes=0
failures=0

pass() {
  echo "  PASS: $1"
  passes=$((passes + 1))
}

fail() {
  echo "  FAIL: $1"
  [[ -n ${2:-} ]] && echo "    Detail: $2"
  failures=$((failures + 1))
}

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

stubs="$work/stubs"
mkdir -p "$stubs" "$work/home"
calls="$work/nix-calls"
env_log="$work/nix-env"

cat >"$stubs/nix" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf 'nix' >>"$NIX_CALLS"
for arg in "$@"; do
  printf ' %s' "$arg" >>"$NIX_CALLS"
done
printf '\n' >>"$NIX_CALLS"
if [[ -n ${NIX_ENV_LOG:-} ]]; then
  printf 'DOTS_APPLY_CMD=%s\n' "${DOTS_APPLY_CMD-<unset>}" >>"$NIX_ENV_LOG"
fi
if [[ " $* " == *" config show store "* ]]; then
  printf '%s\n' "${FAKE_NIX_STORE:-unix:///nix/var/nix/daemon-socket/socket}"
elif [[ " $* " == *" config show experimental-features "* ]]; then
  printf 'nix-command flakes\n'
elif [[ " $* " == *" --print-out-paths "* ]]; then
  printf '%s\n' "${FAKE_NIX_OUT_PATH:-/nix/store/fake-just-gen}"
elif [[ " $* " == *" --version "* ]]; then
  printf 'nix (Nix) 2.24.0\n'
fi
EOF
chmod +x "$stubs/nix"

run_just() {
  : >"$calls"
  : >"$env_log"
  (
    cd "$REPO_ROOT"
    HOME="$work/home" NIX_STATE_DIR="$work/nix-state" PATH="$stubs:$PATH" NIX_CALLS="$calls" NIX_ENV_LOG="$env_log" just "$@"
  )
}

echo "Running justfile dispatch tests..."

if run_just plan; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap --"* ]]; then
    pass "just plan dispatches to .#bootstrap"
  else
    fail "just plan dispatches to .#bootstrap" "$log"
  fi
else
  fail "just plan exits 0"
fi

if run_just plan lenovo --content; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --profile lenovo --content"* ]]; then
    pass "just plan lenovo --content dispatches to .#bootstrap --profile lenovo --content"
  else
    fail "just plan lenovo --content dispatches to .#bootstrap --profile lenovo --content" "$log"
  fi
else
  fail "just plan lenovo --content exits 0"
fi

if run_just plan ervin@lenovo --content --yes; then
  log=$(<"$calls")
  if [[ $log == *'nix build --no-link --print-out-paths .#homeConfigurations."ervin@lenovo".activationPackage'* ]] &&
    [[ $log == *"nix run .#hm-plan -- ervin@lenovo --generation /nix/store/fake-just-gen --content --yes"* ]]; then
    pass "just plan ervin@lenovo --content --yes runs host-mode hm-plan"
  else
    fail "just plan ervin@lenovo --content --yes runs host-mode hm-plan" "$log"
  fi
else
  fail "just plan ervin@lenovo --content --yes exits 0"
fi

for bad_flag in --apply --switch; do
  : >"$calls"
  if err=$(cd "$REPO_ROOT" && HOME="$work/home" PATH="$stubs:$PATH" NIX_CALLS="$calls" just plan "$bad_flag" 2>&1); then
    fail "just plan $bad_flag fails without calling nix" "$err"
  elif [[ ! -s $calls && $err == *"plan is preview-only; use 'just apply' to activate"* ]]; then
    pass "just plan $bad_flag fails fast without calling nix"
  else
    fail "just plan $bad_flag fails fast without calling nix" "err=$err calls=$(cat "$calls")"
  fi
done

if run_just preflight ervin@lenovo; then
  log=$(<"$calls")
  if [[ $log == *"nix run .#hm-plan -- ervin@lenovo --generation /nix/store/fake-just-gen"* ]]; then
    pass "just preflight ervin@lenovo aliases plan -> host-mode .#hm-plan"
  else
    fail "just preflight ervin@lenovo aliases plan -> host-mode .#hm-plan" "$log"
  fi
else
  fail "just preflight ervin@lenovo exits 0"
fi

if run_just apply; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --apply"* ]]; then
    pass "just apply dispatches to .#bootstrap -- --apply"
  else
    fail "just apply dispatches to .#bootstrap -- --apply" "$log"
  fi
else
  fail "just apply exits 0"
fi

if run_just apply lenovo --yes; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --profile lenovo --apply --yes"* ]]; then
    pass "just apply lenovo --yes dispatches to .#bootstrap -- --profile lenovo --apply --yes"
  else
    fail "just apply lenovo --yes dispatches to .#bootstrap -- --profile lenovo --apply --yes" "$log"
  fi
else
  fail "just apply lenovo --yes exits 0"
fi

if run_just apply ervin@lenovo; then
  log=$(<"$calls")
  if [[ $log == "nix run .#hm-apply -- ervin@lenovo" ]]; then
    pass "just apply ervin@lenovo dispatches to .#hm-apply"
  else
    fail "just apply ervin@lenovo dispatches to .#hm-apply" "$log"
  fi
else
  fail "just apply ervin@lenovo exits 0"
fi

if run_just switch ervin@lenovo; then
  log=$(<"$calls")
  if [[ $log == "nix run .#hm-apply -- ervin@lenovo" ]]; then
    pass "just switch ervin@lenovo aliases apply -> .#hm-apply"
  else
    fail "just switch ervin@lenovo aliases apply -> .#hm-apply" "$log"
  fi
else
  fail "just switch ervin@lenovo exits 0"
fi

if run_just rollback ervin@lenovo; then
  log=$(<"$calls")
  if [[ $log == "nix run .#hm-apply -- ervin@lenovo --rollback" ]]; then
    pass "just rollback ervin@lenovo dispatches to .#hm-apply -- ervin@lenovo --rollback"
  else
    fail "just rollback ervin@lenovo dispatches to .#hm-apply -- ervin@lenovo --rollback" "$log"
  fi
else
  fail "just rollback ervin@lenovo exits 0"
fi

if run_just bootstrap --apply; then
  log=$(<"$calls")
  env_out=$(<"$env_log")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --apply"* ]]; then
    pass "just bootstrap --apply dispatches to .#bootstrap -- --apply"
  else
    fail "just bootstrap --apply dispatches to .#bootstrap -- --apply" "$log"
  fi
  if [[ $env_out == *"DOTS_APPLY_CMD=<unset>"* && $env_out != *"DOTS_APPLY_CMD=just apply"* ]]; then
    pass "just bootstrap --apply leaves DOTS_APPLY_CMD unset"
  else
    fail "just bootstrap --apply leaves DOTS_APPLY_CMD unset" "$env_out"
  fi
else
  fail "just bootstrap --apply exits 0"
fi

if run_just bootstrap; then
  log=$(<"$calls")
  env_out=$(<"$env_log")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap --"* ]]; then
    pass "just bootstrap dispatches to .#bootstrap"
  else
    fail "just bootstrap dispatches to .#bootstrap" "$log"
  fi
  if [[ $env_out == *"DOTS_APPLY_CMD=<unset>"* && $env_out != *"DOTS_APPLY_CMD=just apply"* ]]; then
    pass "just bootstrap leaves DOTS_APPLY_CMD unset"
  else
    fail "just bootstrap leaves DOTS_APPLY_CMD unset" "$env_out"
  fi
else
  fail "just bootstrap exits 0"
fi

if run_just plan; then
  env_out=$(<"$env_log")
  if [[ $env_out == *"DOTS_APPLY_CMD=just apply"* && $env_out != *"DOTS_APPLY_CMD=<unset>"* ]]; then
    pass "just plan sets DOTS_APPLY_CMD=just apply for bootstrap"
  else
    fail "just plan sets DOTS_APPLY_CMD=just apply for bootstrap" "$env_out"
  fi
else
  fail "just plan (env check) exits 0"
fi

if run_just plan lenovo; then
  env_out=$(<"$env_log")
  if [[ $env_out == *"DOTS_APPLY_CMD=just apply"* && $env_out != *"DOTS_APPLY_CMD=<unset>"* ]]; then
    pass "just plan lenovo sets DOTS_APPLY_CMD=just apply for bootstrap"
  else
    fail "just plan lenovo sets DOTS_APPLY_CMD=just apply for bootstrap" "$env_out"
  fi
else
  fail "just plan lenovo (env check) exits 0"
fi

if run_just fmt --check; then
  log=$(<"$calls")
  if [[ $log == "nix fmt -- --check "* && $log == *"flake.nix"* ]]; then
    pass "just fmt --check passes --check and tracked .nix files to nix fmt"
  else
    fail "just fmt --check passes --check and tracked .nix files to nix fmt" "$log"
  fi
else
  fail "just fmt --check exits 0"
fi

if run_just fmt; then
  log=$(<"$calls")
  if [[ $log == "nix fmt -- "* && $log == *"flake.nix"* && $log != *"--check"* ]]; then
    pass "just fmt (without --check) formats tracked .nix files"
  else
    fail "just fmt (without --check) formats tracked .nix files" "$log"
  fi
else
  fail "just fmt exits 0"
fi

# Flag-before-profile routing
if run_just plan --content --yes ervin@lenovo; then
  log=$(<"$calls")
  if [[ $log == *"nix run .#hm-plan -- ervin@lenovo --generation /nix/store/fake-just-gen --content --yes"* ]]; then
    pass "just plan --content --yes ervin@lenovo routes to host-mode .#hm-plan"
  else
    fail "just plan --content --yes ervin@lenovo routes to host-mode .#hm-plan" "$log"
  fi
else
  fail "just plan --content --yes ervin@lenovo exits 0"
fi

if run_just apply --yes lenovo; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --profile lenovo --apply --yes"* ]]; then
    pass "just apply --yes lenovo routes to .#bootstrap -- --profile lenovo --apply --yes"
  else
    fail "just apply --yes lenovo routes to .#bootstrap -- --profile lenovo --apply --yes" "$log"
  fi
else
  fail "just apply --yes lenovo exits 0"
fi

if run_just apply --rollback ervin@lenovo; then
  log=$(<"$calls")
  if [[ $log == "nix run .#hm-apply -- ervin@lenovo --rollback" ]]; then
    pass "just apply --rollback ervin@lenovo routes to .#hm-apply"
  else
    fail "just apply --rollback ervin@lenovo routes to .#hm-apply" "$log"
  fi
else
  fail "just apply --rollback ervin@lenovo exits 0"
fi

if run_just plan --flake /tmp/dots lenovo; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --profile lenovo --flake /tmp/dots"* ]]; then
    pass "just plan --flake /tmp/dots lenovo routes to .#bootstrap with --profile lenovo"
  else
    fail "just plan --flake /tmp/dots lenovo routes to .#bootstrap with --profile lenovo" "$log"
  fi
else
  fail "just plan --flake /tmp/dots lenovo exits 0"
fi

# hetzner alias normalization at bootstrap dispatch
if run_just plan hetzner; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --profile hetzner"* ]]; then
    pass "just plan hetzner dispatches to .#bootstrap -- --profile hetzner"
  else
    fail "just plan hetzner dispatches to .#bootstrap -- --profile hetzner" "$log"
  fi
else
  fail "just plan hetzner exits 0"
fi

if run_just apply hetzner; then
  log=$(<"$calls")
  if [[ $log == *"nix run $REPO_ROOT#bootstrap -- --profile hetzner --apply"* ]]; then
    pass "just apply hetzner dispatches to .#bootstrap -- --profile hetzner --apply"
  else
    fail "just apply hetzner dispatches to .#bootstrap -- --profile hetzner --apply" "$log"
  fi
else
  fail "just apply hetzner exits 0"
fi

# darwin-plan / darwin-build
for darwin_recipe in darwin-plan darwin-build; do
  if run_just "$darwin_recipe"; then
    log=$(<"$calls")
    if [[ $log == "nix build --no-link .#darwinConfigurations.macbook-apple-silicon.system" ]]; then
      pass "just $darwin_recipe builds macbook-apple-silicon"
    else
      fail "just $darwin_recipe builds macbook-apple-silicon" "$log"
    fi
  else
    fail "just $darwin_recipe exits 0"
  fi
done

# darwin-apply / darwin-switch with stub darwin-apply on PATH
cat >"$stubs/darwin-apply" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf 'darwin-apply' >>"$NIX_CALLS"
for arg in "$@"; do
  printf ' %s' "$arg" >>"$NIX_CALLS"
done
printf '\n' >>"$NIX_CALLS"
EOF
chmod +x "$stubs/darwin-apply"

if run_just darwin-apply --rollback; then
  log=$(<"$calls")
  if [[ $log == "darwin-apply --flake .#macbook-apple-silicon --rollback" ]]; then
    pass "just darwin-apply --rollback invokes darwin-apply"
  else
    fail "just darwin-apply --rollback invokes darwin-apply" "$log"
  fi
else
  fail "just darwin-apply --rollback exits 0"
fi

if run_just darwin-switch -G 42; then
  log=$(<"$calls")
  if [[ $log == "darwin-apply --flake .#macbook-apple-silicon -G 42" ]]; then
    pass "just darwin-switch -G 42 aliases darwin-apply"
  else
    fail "just darwin-switch -G 42 aliases darwin-apply" "$log"
  fi
else
  fail "just darwin-switch -G 42 exits 0"
fi
rm -f "$stubs/darwin-apply"

# upgrade / flake-update
if run_just upgrade nixpkgs; then
  log=$(<"$calls")
  if [[ $log == "nix flake update nixpkgs" ]]; then
    pass "just upgrade nixpkgs runs nix flake update nixpkgs"
  else
    fail "just upgrade nixpkgs runs nix flake update nixpkgs" "$log"
  fi
else
  fail "just upgrade nixpkgs exits 0"
fi

if run_just flake-update; then
  log=$(<"$calls")
  if [[ $log == "nix flake update" ]]; then
    pass "just flake-update aliases upgrade"
  else
    fail "just flake-update aliases upgrade" "$log"
  fi
else
  fail "just flake-update exits 0"
fi

# chezmoi-plan / chezmoi-dry invoke ./bin/executable_chezmoi-dry-apply directly (ignoring PATH)
printf '#!/usr/bin/env bash\necho UNEXPECTED_PATH_WRAPPER >&2; exit 99\n' >"$stubs/chezmoi-dry-apply"
printf '#!/usr/bin/env bash\nprintf "chezmoi %%s\\n" "$*" >>"$NIX_CALLS"\n' >"$stubs/chezmoi"
printf '#!/usr/bin/env bash\nprintf "system-deploy %%s\\n" "$*" >>"$NIX_CALLS"\n' >"$stubs/system-deploy-stub"
chmod +x "$stubs/chezmoi-dry-apply" "$stubs/chezmoi" "$stubs/system-deploy-stub"

for chezmoi_recipe in chezmoi-plan chezmoi-dry; do
  if SYSTEM_DEPLOY_BIN="$stubs/system-deploy-stub" run_just "$chezmoi_recipe"; then
    log=$(<"$calls")
    if [[ $log == *"chezmoi -S $REPO_ROOT apply --dry-run --verbose"* && $log == *"system-deploy --dry-run -S $REPO_ROOT"* ]]; then
      pass "just $chezmoi_recipe invokes ./bin/executable_chezmoi-dry-apply"
    else
      fail "just $chezmoi_recipe invokes ./bin/executable_chezmoi-dry-apply" "$log"
    fi
  else
    fail "just $chezmoi_recipe exits 0"
  fi
done
rm -f "$stubs/chezmoi-dry-apply" "$stubs/chezmoi" "$stubs/system-deploy-stub"

# Verify rootless env loader fallback for fmt --check and nix-lint when nix is
# absent from initial PATH and only exposed via nix-rootless/env.sh.
rootless_xdg="$work/xdg-data"
mkdir -p "$rootless_xdg/nix-rootless"
cat >"$rootless_xdg/nix-rootless/env.sh" <<EOF
export PATH="$stubs:\$PATH"
EOF

clean_path=$(command -v just)
clean_path="$(dirname "$clean_path"):$(dirname "$(command -v git)"):$(dirname "$(command -v xargs)"):/usr/bin:/bin"

: >"$calls"
if (
  cd "$REPO_ROOT"
  env -i PATH="$clean_path" HOME="$work/home" XDG_DATA_HOME="$rootless_xdg" \
    NIX_STATE_DIR="$work/nix-state" NIX_CALLS="$calls" just nix-lint
); then
  log=$(<"$calls")
  if [[ $log == *"nix fmt -- --check "* ]] &&
    [[ $log == *"nix run --inputs-from . nixpkgs#statix -- check ."* ]] &&
    [[ $log == *"nix run --inputs-from . nixpkgs#deadnix -- --fail ."* ]]; then
    pass "just nix-lint loads nix-rootless/env.sh and runs fmt --check, statix, and deadnix"
  else
    fail "just nix-lint loads nix-rootless/env.sh and runs fmt --check, statix, and deadnix" "$log"
  fi
else
  fail "just nix-lint with rootless env exits 0"
fi

: >"$calls"
if (
  cd "$REPO_ROOT"
  env -i PATH="$clean_path" HOME="$work/home" XDG_DATA_HOME="$rootless_xdg" \
    NIX_STATE_DIR="$work/nix-state" NIX_CALLS="$calls" just plan ervin@lenovo
); then
  log=$(<"$calls")
  if [[ $log == *'nix build --no-link --print-out-paths .#homeConfigurations."ervin@lenovo".activationPackage'* ]] &&
    [[ $log == *"nix run .#hm-plan -- ervin@lenovo --generation /nix/store/fake-just-gen"* ]]; then
    pass "just plan ervin@lenovo loads nix-rootless/env.sh and runs host-mode hm-plan"
  else
    fail "just plan ervin@lenovo loads nix-rootless/env.sh and runs host-mode hm-plan" "$log"
  fi
else
  fail "just plan ervin@lenovo with rootless env exits 0"
fi

echo
echo "Test results: $passes passed, $failures failed"
((failures == 0))
