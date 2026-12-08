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

echo
echo "Test results: $passes passed, $failures failed"
((failures == 0))
