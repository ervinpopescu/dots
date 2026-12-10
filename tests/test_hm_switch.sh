#!/bin/bash
set -euo pipefail

# Unit tests for nix/scripts/hm-switch.sh and nix/scripts/hm-preflight.sh.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
HM_SWITCH="$REPO_ROOT/nix/scripts/hm-switch.sh"
HM_PREFLIGHT="$REPO_ROOT/nix/scripts/hm-preflight.sh"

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

cat >"$work/fake-store-nix" <<'EOF'
#!/bin/bash
printf '%s\n' "${FAKE_NIX_STORE:-auto}"
EOF

cat >"$work/fake-hm" <<'EOF'
#!/bin/bash
printf '%s\0' "$@" >"$HM_TEST_ARGS"
EOF

cat >"$work/forbid-hm" <<'EOF'
#!/bin/bash
touch "$HM_FORBID_MARKER"
exit 99
EOF

cat >"$work/fake-restore" <<'EOF'
#!/bin/bash
exit 0
EOF

chmod +x "$work/fake-store-nix" "$work/fake-hm" "$work/forbid-hm" "$work/fake-restore"

echo "Running hm-switch / hm-preflight unit tests..."

for chroot_store in \
  "local:///tmp/nix-root" \
  "/tmp/nix-root" \
  "local?root=/tmp/nix-root" \
  "local://?root=/tmp/nix-root" \
  "local:///?root=/tmp/nix-root" \
  "local?store=/nix/store&root=/tmp/nix-root"; do
  rm -rf -- "$work/state" "$work/hm-invoked"
  mkdir -p "$work/home"
  if HOME="$work/home" \
    USER=test-user \
    XDG_STATE_HOME="$work/state" \
    NIX_STATE_DIR="$work/nix-state" \
    NIX_BIN="$work/fake-store-nix" \
    FAKE_NIX_STORE="$chroot_store" \
    HOME_MANAGER_BIN="$work/forbid-hm" \
    HM_FORBID_MARKER="$work/hm-invoked" \
    HM_BACKUP_COMMAND=/test/backup \
    HM_RESTORE_COMMAND="$work/fake-restore" \
    HM_FLAKE="$work/flake" \
    bash "$HM_SWITCH" ervin@aslan 2>"$work/err"; then
    fail "refuses chroot store $chroot_store"
  elif grep -q "refusing activation with Nix chroot store: $chroot_store" "$work/err" &&
    [[ ! -e "$work/hm-invoked" ]] &&
    [[ ! -e "$work/state/home-manager/collision-backups" ]] &&
    [[ ! -e "$work/state/nix/profiles" ]]; then
    pass "refuses chroot store $chroot_store cleanly"
  else
    fail "refuses chroot store $chroot_store cleanly" "$(cat "$work/err")"
  fi
done

for non_chroot_store in \
  "auto" \
  "daemon" \
  "local" \
  "local:///" \
  "unix:///nix/var/nix/daemon-socket/socket" \
  "local:///?store=/nix/store" \
  "local:///?root=/" \
  "local:///?root=%2F" \
  "local:///?root=%2f"; do
  rm -rf -- "$work/allow-state" "$work/allow-args"
  if HOME="$work/home" \
    USER=test-user \
    XDG_STATE_HOME="$work/allow-state" \
    NIX_STATE_DIR="$work/empty-nix-state" \
    NIX_BIN="$work/fake-store-nix" \
    FAKE_NIX_STORE="$non_chroot_store" \
    HOME_MANAGER_BIN="$work/fake-hm" \
    HM_TEST_ARGS="$work/allow-args" \
    HM_BACKUP_COMMAND=/test/backup \
    HM_RESTORE_COMMAND="$work/fake-restore" \
    HM_FLAKE="$work/flake" \
    bash "$HM_SWITCH" ervin@aslan >/dev/null; then
    pass "allows non-chroot store $non_chroot_store"
  else
    fail "allows non-chroot store $non_chroot_store"
  fi
done

rm -rf -- "$work/override-state" "$work/override-args"
if HOME="$work/home" \
  USER=test-user \
  XDG_STATE_HOME="$work/override-state" \
  NIX_STATE_DIR="$work/empty-nix-state" \
  NIX_BIN="$work/fake-store-nix" \
  FAKE_NIX_STORE="local:///tmp/nix-root" \
  HM_ALLOW_CHROOT_STORE=1 \
  HOME_MANAGER_BIN="$work/fake-hm" \
  HM_TEST_ARGS="$work/override-args" \
  HM_BACKUP_COMMAND=/test/backup \
  HM_RESTORE_COMMAND="$work/fake-restore" \
  HM_FLAKE="$work/flake" \
  bash "$HM_SWITCH" ervin@aslan >/dev/null && [[ -s "$work/override-args" ]]; then
  pass "HM_ALLOW_CHROOT_STORE=1 overrides chroot guard"
else
  fail "HM_ALLOW_CHROOT_STORE=1 overrides chroot guard"
fi

if [[ -d "$work/override-state/nix/profiles" ]]; then
  pass "creates XDG_STATE_HOME/nix/profiles when no profile dir exists"
else
  fail "creates XDG_STATE_HOME/nix/profiles when no profile dir exists"
fi

rm -rf -- "$work/global-state" "$work/global-nix-state" "$work/global-args"
mkdir -p "$work/global-nix-state/profiles/per-user/test-user"
if HOME="$work/home" \
  USER=test-user \
  XDG_STATE_HOME="$work/global-state" \
  NIX_STATE_DIR="$work/global-nix-state" \
  NIX_BIN="$work/fake-store-nix" \
  FAKE_NIX_STORE="auto" \
  HOME_MANAGER_BIN="$work/fake-hm" \
  HM_TEST_ARGS="$work/global-args" \
  HM_BACKUP_COMMAND=/test/backup \
  HM_RESTORE_COMMAND="$work/fake-restore" \
  HM_FLAKE="$work/flake" \
  bash "$HM_SWITCH" ervin@aslan >/dev/null && [[ ! -e "$work/global-state/nix/profiles" ]]; then
  pass "skips XDG_STATE_HOME/nix/profiles when global per-user dir exists"
else
  fail "skips XDG_STATE_HOME/nix/profiles when global per-user dir exists"
fi

# hm-preflight respects NIX_STATE_DIR
mkdir -p "$work/pf-store" "$work/pf-gen/home-files" "$work/pf-home" \
  "$work/pf-nix-state/profiles/per-user/test-user/home-manager/home-files"
printf 'gone\n' >"$work/pf-nix-state/profiles/per-user/test-user/home-manager/home-files/removed-per-user"
cat >"$work/pf-nix" <<EOF
#!/bin/bash
while ((\$#)); do
  if [[ \$1 == --out-link ]]; then
    ln -sfn "$work/pf-gen" "\$2"
    exit 0
  fi
  shift
done
EOF
chmod +x "$work/pf-nix"
pf_out=$(
  HOME="$work/pf-home" \
    USER=test-user \
    XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" \
    NIX_BIN="$work/pf-nix" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PREFLIGHT" ervin@aslan
)
if [[ $pf_out == *"REMOVE    $work/pf-home/removed-per-user"* ]]; then
  pass "hm-preflight respects NIX_STATE_DIR for REMOVE paths"
else
  fail "hm-preflight respects NIX_STATE_DIR for REMOVE paths" "$pf_out"
fi

# hm-preflight --generation skips NIX_BIN and reports ADD and REMOVE paths
printf 'newfile\n' >"$work/pf-gen/home-files/added-file"
cat >"$work/forbid-nix" <<'EOF'
#!/bin/bash
touch "$NIX_FORBID_MARKER"
exit 99
EOF
chmod +x "$work/forbid-nix"

for gen_flag in "--generation" "--generation=$work/pf-gen"; do
  rm -f "$work/nix-invoked"
  if [[ $gen_flag == "--generation" ]]; then
    gen_args=(--generation "$work/pf-gen")
  else
    gen_args=("$gen_flag")
  fi
  pf_gen_out=$(
    HOME="$work/pf-home" \
      USER=test-user \
      XDG_STATE_HOME="$work/pf-state" \
      NIX_STATE_DIR="$work/pf-nix-state" \
      NIX_BIN="$work/forbid-nix" \
      NIX_FORBID_MARKER="$work/nix-invoked" \
      HM_STORE_DIR="$work/pf-store" \
      bash "$HM_PREFLIGHT" ervin@aslan "${gen_args[@]}"
  )
  if [[ ! -e "$work/nix-invoked" ]] &&
    [[ $pf_gen_out == *"ADD       $work/pf-home/added-file"* ]] &&
    [[ $pf_gen_out == *"REMOVE    $work/pf-home/removed-per-user"* ]]; then
    pass "hm-preflight $gen_flag skips NIX_BIN and reports ADD/REMOVE"
  else
    fail "hm-preflight $gen_flag skips NIX_BIN and reports ADD/REMOVE" "$pf_gen_out"
  fi
done

# hm-preflight --generation works even when NIX_BIN is unset
if pf_unset_out=$(
  env -u NIX_BIN \
    HOME="$work/pf-home" \
    USER=test-user \
    XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PREFLIGHT" ervin@aslan --generation "$work/pf-gen"
) && [[ $pf_unset_out == *"ADD       $work/pf-home/added-file"* ]]; then
  pass "hm-preflight --generation works with NIX_BIN unset"
else
  fail "hm-preflight --generation works with NIX_BIN unset" "$pf_unset_out"
fi

# hm-preflight --generation rejects missing, empty, or combined nix build flags
for bad_args in \
  "--generation" \
  "--generation=" \
  "--generation $work/pf-gen --show-trace"; do
  # shellcheck disable=SC2086
  set -- $bad_args
  rc=0
  HOME="$work/pf-home" \
    USER=test-user \
    XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PREFLIGHT" ervin@aslan "$@" >/dev/null 2>"$work/pf-bad-err" || rc=$?
  if ((rc == 2)); then
    pass "hm-preflight rejects '$bad_args' with exit 2"
  else
    fail "hm-preflight rejects '$bad_args' with exit 2 (got $rc)" "$(cat "$work/pf-bad-err")"
  fi
done

rc=0
HOME="$work/pf-home" \
  USER=test-user \
  XDG_STATE_HOME="$work/pf-state" \
  NIX_STATE_DIR="$work/pf-nix-state" \
  HM_STORE_DIR="$work/pf-store" \
  bash "$HM_PREFLIGHT" ervin@aslan --generation "" >/dev/null 2>"$work/pf-bad-err" || rc=$?
if ((rc == 2)); then
  pass "hm-preflight rejects '--generation \"\"' with exit 2"
else
  fail "hm-preflight rejects '--generation \"\"' with exit 2 (got $rc)" "$(cat "$work/pf-bad-err")"
fi

# hm-preflight prints chroot-store hint and preserves exit code on build failure
cat >"$work/chroot-fail-nix" <<'EOF'
#!/bin/bash
if [[ $1 == --extra-experimental-features && $2 == nix-command && $3 == config && $4 == show && $5 == store ]]; then
  printf 'local:///tmp/nix-root\n'
  exit 0
fi
echo "error: this system does not support the kernel namespaces" >&2
exit 42
EOF
chmod +x "$work/chroot-fail-nix"

rc=0
HOME="$work/pf-home" \
  USER=test-user \
  XDG_STATE_HOME="$work/pf-state" \
  NIX_STATE_DIR="$work/pf-nix-state" \
  NIX_BIN="$work/chroot-fail-nix" \
  HM_STORE_DIR="$work/pf-store" \
  bash "$HM_PREFLIGHT" ervinadrian@cloudtop >/dev/null 2>"$work/pf-chroot-err" || rc=$?
pf_chroot_err=$(cat "$work/pf-chroot-err")
if ((rc == 42)) &&
  [[ $pf_chroot_err == *"if nix build failed with a diverted-store kernel namespace error"* ]] &&
  [[ $pf_chroot_err == *"for chroot store (local:///tmp/nix-root)"* ]] &&
  [[ $pf_chroot_err == *"just preflight ervinadrian@cloudtop"* ]] &&
  [[ $pf_chroot_err == *"just bootstrap"* ]] &&
  [[ $pf_chroot_err == *"--generation"* ]]; then
  pass "hm-preflight prints chroot-store remediation hint and preserves exit code"
else
  fail "hm-preflight prints chroot-store remediation hint (rc=$rc)" "$pf_chroot_err"
fi

# HM_PREFLIGHT_HOST=1 tests
cat >"$work/host-pf-nix" <<'EOF'
#!/bin/bash
printf '%s' "$*" >>"$HOST_PF_LOG"
printf ' [HM_PREFLIGHT_HOST=%s]\n' "${HM_PREFLIGHT_HOST-<unset>}" >>"$HOST_PF_LOG"
if [[ $1 == build ]]; then
  printf '%s\n' "${HOST_PF_OUT:-/nix/store/host-pf-gen}"
fi
EOF
chmod +x "$work/host-pf-nix"

: >"$work/host-pf-calls"
if env -u HM_STORE_DIR -u HM_FLAKE \
  HOME="$work/pf-home" \
  NIX_BIN="$work/host-pf-nix" \
  HOST_PF_LOG="$work/host-pf-calls" \
  HM_PREFLIGHT_HOST=1 \
  bash "$HM_PREFLIGHT" ervinadrian@cloudtop; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log == *'build --no-link --print-out-paths --impure .#homeConfigurations."ervinadrian@cloudtop".activationPackage'* ]] &&
    [[ $host_log == *'run .#hm-preflight -- ervinadrian@cloudtop --generation /nix/store/host-pf-gen [HM_PREFLIGHT_HOST=<unset>]'* ]]; then
    pass "HM_PREFLIGHT_HOST=1 builds cloudtop with --impure and unsets HM_PREFLIGHT_HOST"
  else
    fail "HM_PREFLIGHT_HOST=1 cloudtop flow mismatch" "$host_log"
  fi
else
  fail "HM_PREFLIGHT_HOST=1 cloudtop exited non-zero" "$(cat "$work/host-pf-calls")"
fi

rm -f "$work/host-nix-invoked"
rc=0
env -u HM_STORE_DIR \
  HOME="$work/pf-home" \
  NIX_BIN="$work/forbid-nix" \
  NIX_FORBID_MARKER="$work/host-nix-invoked" \
  HM_PREFLIGHT_HOST=1 \
  bash "$HM_PREFLIGHT" ervinadrian@cloudtop --content </dev/null >/dev/null 2>"$work/host-content-err" || rc=$?
if ((rc == 1)) &&
  [[ ! -e "$work/host-nix-invoked" ]] &&
  grep -q -- '--content requires an interactive terminal or --yes' "$work/host-content-err"; then
  pass "HM_PREFLIGHT_HOST=1 --content without --yes fails without invoking NIX_BIN"
else
  fail "HM_PREFLIGHT_HOST=1 --content without --yes (rc=$rc)" "$(cat "$work/host-content-err")"
fi

: >"$work/host-pf-calls"
if env -u HM_STORE_DIR -u HM_FLAKE \
  HOME="$work/pf-home" \
  NIX_BIN="$work/host-pf-nix" \
  HOST_PF_LOG="$work/host-pf-calls" \
  HM_PREFLIGHT_HOST=1 \
  bash "$HM_PREFLIGHT" ervin@lenovo --content --yes; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log == *'build --no-link --print-out-paths .#homeConfigurations."ervin@lenovo".activationPackage'* ]] &&
    [[ $host_log == *'run .#hm-preflight -- ervin@lenovo --generation /nix/store/host-pf-gen --content --yes [HM_PREFLIGHT_HOST=<unset>]'* ]]; then
    pass "HM_PREFLIGHT_HOST=1 --content --yes builds and forwards --content --yes"
  else
    fail "HM_PREFLIGHT_HOST=1 --content --yes flow mismatch" "$host_log"
  fi
else
  fail "HM_PREFLIGHT_HOST=1 --content --yes exited non-zero"
fi

: >"$work/host-pf-calls"
if env -u HM_STORE_DIR -u HM_FLAKE \
  HOME="$work/pf-home" \
  NIX_BIN="$work/host-pf-nix" \
  HOST_PF_LOG="$work/host-pf-calls" \
  HM_PREFLIGHT_HOST=1 \
  bash "$HM_PREFLIGHT" ervin@lenovo --generation "$work/pf-gen"; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log != *'build '* ]] &&
    [[ $host_log == *"run .#hm-preflight -- ervin@lenovo --generation $work/pf-gen [HM_PREFLIGHT_HOST=<unset>]"* ]]; then
    pass "HM_PREFLIGHT_HOST=1 --generation skips nix build and forwards --generation"
  else
    fail "HM_PREFLIGHT_HOST=1 --generation flow mismatch" "$host_log"
  fi
else
  fail "HM_PREFLIGHT_HOST=1 --generation exited non-zero"
fi

rm -f "$work/host-h-invoked"
rc=0
env -u HM_STORE_DIR \
  HOME="$work/pf-home" \
  NIX_BIN="$work/forbid-nix" \
  NIX_FORBID_MARKER="$work/host-h-invoked" \
  HM_PREFLIGHT_HOST=1 \
  bash "$HM_PREFLIGHT" -h >/dev/null 2>"$work/host-h-err" || rc=$?
if ((rc == 2)) &&
  [[ ! -e "$work/host-h-invoked" ]] &&
  grep -q 'usage: hm-preflight' "$work/host-h-err"; then
  pass "HM_PREFLIGHT_HOST=1 -h prints usage and exits 2 without invoking NIX_BIN"
else
  fail "HM_PREFLIGHT_HOST=1 -h (rc=$rc)" "$(cat "$work/host-h-err")"
fi

echo
echo "Test results: $passes passed, $failures failed"
((failures == 0))
