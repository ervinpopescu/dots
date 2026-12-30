#!/bin/bash
set -euo pipefail
umask 022

# Test suite for standalone system-deploy functionality

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DEPLOY_BIN="$REPO_ROOT/bin/executable_system-deploy.sh"

passes=0
failures=0

assert_eq() {
  local label="$1" expected="$2" actual="$3"
  if [ "$expected" = "$actual" ]; then
    echo "  PASS: $label"
    passes=$((passes + 1))
  else
    echo "  FAIL: $label"
    echo "    Expected: '$expected'"
    echo "    Actual:   '$actual'"
    failures=$((failures + 1))
  fi
}

assert_contains() {
  local label="$1" needle="$2" haystack="$3"
  if [[ "$haystack" == *"$needle"* ]]; then
    echo "  PASS: $label"
    passes=$((passes + 1))
  else
    echo "  FAIL: $label (did not find '$needle' in output)"
    echo "    Output was: $haystack"
    failures=$((failures + 1))
  fi
}

assert_not_contains() {
  local label="$1" needle="$2" haystack="$3"
  if [[ "$haystack" != *"$needle"* ]]; then
    echo "  PASS: $label"
    passes=$((passes + 1))
  else
    echo "  FAIL: $label (unexpectedly found '$needle' in output)"
    echo "    Output was: $haystack"
    failures=$((failures + 1))
  fi
}

assert_file_matches() {
  local label="$1" expected_src="$2" actual_dest="$3"
  if [ -f "$actual_dest" ] && cmp -s "$expected_src" "$actual_dest"; then
    echo "  PASS: $label"
    passes=$((passes + 1))
  else
    echo "  FAIL: $label ($actual_dest missing or differs from $expected_src)"
    failures=$((failures + 1))
  fi
}

assert_path_absent() {
  local label="$1" target_path="$2"
  if [ ! -e "$target_path" ]; then
    echo "  PASS: $label"
    passes=$((passes + 1))
  else
    echo "  FAIL: $label (unexpectedly exists: $target_path)"
    failures=$((failures + 1))
  fi
}

REAL_UNAME="$(command -v uname)"

make_mock_uname() {
  local bin_dir="$1" os_name="$2" host_name="$3"
  mkdir -p "$bin_dir"
  cat << EOF > "$bin_dir/uname"
#!/bin/bash
case "\${1:-}" in
  -s) echo "$os_name" ;;
  -n) echo "$host_name" ;;
  *) "$REAL_UNAME" "\$@" ;;
esac
EOF
  chmod +x "$bin_dir/uname"
}

echo "Running system-deploy tests..."

# Test 1: --help option
echo "Test 1: --help displays usage"
help_out="$("$DEPLOY_BIN" --help)"
assert_contains "help contains usage" "Usage: system-deploy.sh [OPTIONS]" "$help_out"
assert_contains "help contains dry-run flag" "-n, --dry-run" "$help_out"

# Test 2: Invalid option exits non-zero
echo "Test 2: Invalid option fails"
if "$DEPLOY_BIN" --invalid-flag >/dev/null 2>&1; then
  echo "  FAIL: invalid flag should return non-zero"
  failures=$((failures + 1))
else
  echo "  PASS: invalid flag returns non-zero"
  passes=$((passes + 1))
fi

# Setup isolated test environment for subsequent tests
TEST_DIR="$(mktemp -d)"
trap 'chmod -R 777 "$TEST_DIR" 2>/dev/null || true; rm -rf "$TEST_DIR"' EXIT

# Fail-loud chezmoi stub to prove standalone system-deploy.sh never invokes chezmoi.
NO_CHEZMOI_BIN="$TEST_DIR/no_chezmoi_bin"
mkdir -p "$NO_CHEZMOI_BIN"
cat << 'EOF' > "$NO_CHEZMOI_BIN/chezmoi"
#!/bin/bash
echo "UNEXPECTED_CHEZMOI_INVOCATION: $*" >&2
exit 99
EOF
chmod +x "$NO_CHEZMOI_BIN/chezmoi"

LINUX_UNAME_BIN="$TEST_DIR/linux_uname_bin"
make_mock_uname "$LINUX_UNAME_BIN" "Linux" "lenovo"

ASLAN_UNAME_BIN="$TEST_DIR/aslan_uname_bin"
make_mock_uname "$ASLAN_UNAME_BIN" "Linux" "aslan"

DARWIN_UNAME_BIN="$TEST_DIR/darwin_uname_bin"
make_mock_uname "$DARWIN_UNAME_BIN" "Darwin" "macbook"

ARCH_OS_RELEASE="$TEST_DIR/os-release-arch"
printf 'ID=arch\n' > "$ARCH_OS_RELEASE"

NON_ARCH_OS_RELEASE="$TEST_DIR/os-release-debian"
printf 'ID=debian\n' > "$NON_ARCH_OS_RELEASE"

run_linux_deploy() {
  PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" "$@"
}

# On non-Linux hosts without GNU stat/diff, skip Linux-specific deploy execution
# after verifying the macOS skip guard directly.
if [ "$(uname -s)" = "Darwin" ]; then
  echo "Test 3: macOS skips cleanly (managed by nix-darwin)"
  mac_out="$(PATH="$NO_CHEZMOI_BIN:$PATH" "$DEPLOY_BIN" --dry-run)"
  assert_contains "macOS mentions nix-darwin" "managed by nix-darwin" "$mac_out"
  echo ""
  echo "Test results: $passes passed, $failures failed"
  [ "$failures" -eq 0 ]
  exit 0
fi

SOURCE_DIR="$TEST_DIR/source"
TARGET_DIR="$TEST_DIR/target"

mkdir -p "$SOURCE_DIR/system/etc/test-config"
mkdir -p "$TARGET_DIR/etc/test-config"

# Test 3: Clean state reports no changes (chezmoi-free)
echo "Test 3: Identical files report no changes without chezmoi"
echo "test-clean" > "$SOURCE_DIR/system/etc/test-config/clean.conf"
echo "test-clean" > "$TARGET_DIR/etc/test-config/clean.conf"

out="$(run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run)"
assert_contains "clean reports no changes" "No system file changes detected." "$out"

# Test 4: Modified file reports unified diff and zero mutations
echo "Test 4: Modified file unified diff and zero mutations"
echo -e "first line\nsecond line\nthird line" > "$TARGET_DIR/etc/test-config/mod.conf"
echo -e "first line\nmodified line\nthird line" > "$SOURCE_DIR/system/etc/test-config/mod.conf"

out="$(run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run)"
assert_contains "shows diff header" "diff --git a/etc/test-config/mod.conf b/etc/test-config/mod.conf" "$out"
assert_contains "shows removed line" "-second line" "$out"
assert_contains "shows added line" "+modified line" "$out"
assert_contains "reports count of changed files" "[dry-run] 1 system file(s) would be changed. No system changes applied." "$out"

target_content="$(cat "$TARGET_DIR/etc/test-config/mod.conf")"
assert_contains "target file preserved unchanged" "second line" "$target_content"

# Test 5: New file reports new file mode and full content diff without creating it
echo "Test 5: New file shows diff from /dev/null and is not created"
echo -e "new content line 1\nnew content line 2" > "$SOURCE_DIR/system/etc/test-config/new.conf"

out="$(run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" -n)"
assert_contains "shows new file header" "diff --git a/etc/test-config/new.conf b/etc/test-config/new.conf" "$out"
assert_contains "shows new file mode" "new file mode 100644 (root:root)" "$out"
assert_contains "shows dev null diff" "--- /dev/null" "$out"
assert_contains "shows new content in diff" "+new content line 1" "$out"
assert_path_absent "new file does not exist in target after dry run" "$TARGET_DIR/etc/test-config/new.conf"

rm -f "$SOURCE_DIR/system/etc/test-config/new.conf"

# Test 6: Permissions change diff
echo "Test 6: File mode difference reported without mutating mode"
echo "perm-test" > "$SOURCE_DIR/system/etc/test-config/perm.conf"
echo "perm-test" > "$TARGET_DIR/etc/test-config/perm.conf"
chmod 600 "$TARGET_DIR/etc/test-config/perm.conf"

out="$(run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run)"
assert_contains "reports mode change" "mode: 600 -> 644" "$out"
assert_contains "notes content unchanged" "(contents unchanged)" "$out"

target_mode="$(stat -c "%a" "$TARGET_DIR/etc/test-config/perm.conf")"
assert_eq "target mode remains 600" "600" "$target_mode"

# Test 7: DRY_RUN=1 environment variable activates dry-run
echo "Test 7: DRY_RUN=1 environment variable triggers dry run"
out="$(run_linux_deploy env DRY_RUN=1 SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN")"
assert_contains "DRY_RUN=1 activates dry run" "No system changes applied." "$out"

# Test 8: SYSTEM_DEPLOY_DRY_RUN=1 and CHEZMOI_DRY_RUN=1 activate dry-run
echo "Test 8: SYSTEM_DEPLOY_DRY_RUN=1 and CHEZMOI_DRY_RUN=1 trigger dry run"
out="$(run_linux_deploy env SYSTEM_DEPLOY_DRY_RUN=1 SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN")"
assert_contains "SYSTEM_DEPLOY_DRY_RUN=1 activates dry run" "No system changes applied." "$out"
out="$(run_linux_deploy env CHEZMOI_DRY_RUN=1 SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN")"
assert_contains "CHEZMOI_DRY_RUN=1 activates dry run" "No system changes applied." "$out"

# Test 9: Live deploy applies changes when not in dry run
echo "Test 9: Live deploy writes changes to target"
out="$(run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN")"
assert_contains "reports system file changed" "System file changed: /etc/test-config/mod.conf" "$out"

target_content_after="$(cat "$TARGET_DIR/etc/test-config/mod.conf")"
assert_contains "target file was updated" "modified line" "$target_content_after"

# Test 10: Actual worktree dry-run mentions and writes no Nginx paths
echo "Test 10: Worktree dry-run does not touch server-local web configuration"
ACTUAL_TARGET="$TEST_DIR/actual_target"
mkdir -p "$ACTUAL_TARGET"
out="$(run_linux_deploy env SYSTEM_TARGET_DIR="$ACTUAL_TARGET" "$DEPLOY_BIN" --dry-run)"
assert_not_contains "actual deploy output contains no Nginx paths" "/etc/nginx" "$out"
if find "$ACTUAL_TARGET" -path '*etc/nginx*' -print -quit | grep -q .; then
  echo "  FAIL: dry-run created an Nginx target path"
  failures=$((failures + 1))
else
  echo "  PASS: dry-run created no Nginx target path"
  passes=$((passes + 1))
fi
if [ -z "$(find "$ACTUAL_TARGET" -mindepth 1 -print -quit)" ]; then
  echo "  PASS: actual worktree dry-run left its target empty"
  passes=$((passes + 1))
else
  echo "  FAIL: actual worktree dry-run wrote to its target"
  failures=$((failures + 1))
fi

# Test 11: SYSTEM_SOURCE_DIR deploys standalone system/ without chezmoi or templates
echo "Test 11: executable_system-deploy.sh honors SYSTEM_SOURCE_DIR without chezmoi"
CUSTOM_SOURCE="$TEST_DIR/custom_source"
CUSTOM_TARGET="$TEST_DIR/custom_target"
mkdir -p "$CUSTOM_SOURCE/system/etc" "$CUSTOM_TARGET"
echo "custom-standalone" > "$CUSTOM_SOURCE/system/etc/custom.conf"
custom_out="$(run_linux_deploy env SYSTEM_SOURCE_DIR="$CUSTOM_SOURCE" SYSTEM_TARGET_DIR="$CUSTOM_TARGET" "$DEPLOY_BIN")"
assert_contains "custom SYSTEM_SOURCE_DIR deployed" "System file changed: /etc/custom.conf" "$custom_out"
assert_file_matches "custom target matches source" "$CUSTOM_SOURCE/system/etc/custom.conf" "$CUSTOM_TARGET/etc/custom.conf"

# Test 12: Avoid redundant chmod/chown on unchanged files when metadata is already correct
echo "Test 12: Avoid redundant chmod/chown when metadata already matches"
chmod 644 "$TARGET_DIR/etc/test-config/clean.conf"
ctime_before="$(stat -c "%Z" "$TARGET_DIR/etc/test-config/clean.conf")"
sleep 1
run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" >/dev/null
ctime_after="$(stat -c "%Z" "$TARGET_DIR/etc/test-config/clean.conf")"
assert_eq "file ctime preserved when metadata already matches" "$ctime_before" "$ctime_after"

chmod 600 "$TARGET_DIR/etc/test-config/clean.conf"
run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" >/dev/null
mode_after="$(stat -c "%a" "$TARGET_DIR/etc/test-config/clean.conf")"
assert_eq "file mode updated when metadata differed" "644" "$mode_after"

# Test 13: Aslan host skips all system deployment without mutating DEST_ROOT or calling sudo
echo "Test 13: aslan skips all system deployment (zero DEST_ROOT mutations, no sudo)"
HETZNER_SRC="$TEST_DIR/hetzner_src"
HETZNER_TGT="$TEST_DIR/hetzner_tgt"
mkdir -p "$HETZNER_SRC/system/etc/zsh" "$HETZNER_SRC/system/arch/etc"
mkdir -p "$HETZNER_TGT/etc/systemd/system/transmission.service.d" "$HETZNER_TGT/etc/systemd/system/transmission-daemon.service.d"
echo "zshenv-content" > "$HETZNER_SRC/system/etc/zsh/zshenv"
echo "pacman-content" > "$HETZNER_SRC/system/arch/etc/pacman.conf"
echo "existing override" > "$HETZNER_TGT/etc/systemd/system/transmission.service.d/override.conf"
echo "existing daemon override" > "$HETZNER_TGT/etc/systemd/system/transmission-daemon.service.d/override.conf"

SUDO_LOG="$TEST_DIR/sudo_invocations.log"
MOCK_BIN_SUDO="$TEST_DIR/mock_bin_sudo"
mkdir -p "$MOCK_BIN_SUDO"
cat << EOF > "$MOCK_BIN_SUDO/sudo"
#!/bin/bash
echo "SUDO_CALLED: \$*" >> "$SUDO_LOG"
exit 1
EOF
chmod +x "$MOCK_BIN_SUDO/sudo"

hetzner_skip_dry="$(PATH="$ASLAN_UNAME_BIN:$MOCK_BIN_SUDO:$NO_CHEZMOI_BIN:$PATH" SYSTEM_SOURCE_DIR="$HETZNER_SRC" SYSTEM_TARGET_DIR="$HETZNER_TGT" "$DEPLOY_BIN" --dry-run)"
assert_contains "aslan dry-run mentions archnet-cfg ownership" "owned by archnet-cfg" "$hetzner_skip_dry"

hetzner_skip_live="$(PATH="$ASLAN_UNAME_BIN:$MOCK_BIN_SUDO:$NO_CHEZMOI_BIN:$PATH" SYSTEM_SOURCE_DIR="$HETZNER_SRC" SYSTEM_TARGET_DIR="$HETZNER_TGT" "$DEPLOY_BIN")"
assert_contains "aslan live mentions archnet-cfg ownership" "owned by archnet-cfg" "$hetzner_skip_live"

assert_path_absent "aslan skipped /etc/zsh/zshenv" "$HETZNER_TGT/etc/zsh/zshenv"
assert_path_absent "aslan skipped /etc/pacman.conf" "$HETZNER_TGT/etc/pacman.conf"
if [ -f "$HETZNER_TGT/etc/systemd/system/transmission.service.d/override.conf" ] && [ -f "$HETZNER_TGT/etc/systemd/system/transmission-daemon.service.d/override.conf" ]; then
  echo "  PASS: aslan preserved existing transmission drop-ins"
  passes=$((passes + 1))
else
  echo "  FAIL: aslan removed transmission drop-ins"
  failures=$((failures + 1))
fi
if [ -f "$SUDO_LOG" ]; then
  echo "  FAIL: sudo was called on aslan: $(cat "$SUDO_LOG")"
  failures=$((failures + 1))
else
  echo "  PASS: sudo was never called on aslan"
  passes=$((passes + 1))
fi

# Test 14: macOS skips cleanly (managed by nix-darwin) without mutating DEST_ROOT or calling sudo
echo "Test 14: macOS skips cleanly without mutating target or calling sudo"
MAC_TARGET="$TEST_DIR/mac_target"
mkdir -p "$MAC_TARGET"
mac_skip_dry="$(PATH="$DARWIN_UNAME_BIN:$MOCK_BIN_SUDO:$NO_CHEZMOI_BIN:$PATH" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$MAC_TARGET" "$DEPLOY_BIN" --dry-run)"
assert_contains "macOS dry-run mentions nix-darwin" "managed by nix-darwin" "$mac_skip_dry"
mac_skip_live="$(PATH="$DARWIN_UNAME_BIN:$MOCK_BIN_SUDO:$NO_CHEZMOI_BIN:$PATH" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$MAC_TARGET" "$DEPLOY_BIN")"
assert_contains "macOS live mentions nix-darwin" "managed by nix-darwin" "$mac_skip_live"
assert_path_absent "macOS did not write /etc/zshenv" "$MAC_TARGET/etc/zshenv"
assert_path_absent "macOS sudo was never called" "$SUDO_LOG"

# Setup installed copy and worktree fixtures for resolution & fail-closed tests
INSTALLED_BIN="$TEST_DIR/installed_bin"
mkdir -p "$INSTALLED_BIN"
cp "$DEPLOY_BIN" "$INSTALLED_BIN/system-deploy.sh"
chmod +x "$INSTALLED_BIN/system-deploy.sh"

FEATURE_WT="$TEST_DIR/feature_wt"
mkdir -p "$FEATURE_WT/system/etc/test-config" "$FEATURE_WT/system/etc/zsh" "$FEATURE_WT/nix/lib"
git -C "$FEATURE_WT" init -q
: > "$FEATURE_WT/flake.nix"
: > "$FEATURE_WT/nix/lib/profiles.nix"
echo "wt-zshenv" > "$FEATURE_WT/system/etc/zsh/zshenv"
echo "feature-wt-content" > "$FEATURE_WT/system/etc/test-config/feat-wt.conf"

# Test 15: Installed wrapper inside a git worktree resolves that worktree's system/ source
echo "Test 15: Installed wrapper inside worktree resolves worktree source"
wt_out="$(
  cd "$FEATURE_WT"
  run_linux_deploy env SYSTEM_TARGET_DIR="$TARGET_DIR" "$INSTALLED_BIN/system-deploy.sh" --dry-run
)"
assert_contains "worktree source diff shown" "feat-wt.conf" "$wt_out"
assert_contains "dry-run summary shown" "No system changes applied." "$wt_out"

# Test 16: Missing repo source fails closed even when ~/.local/share/chezmoi exists
echo "Test 16: Missing source fails closed instead of falling back to ~/.local/share/chezmoi"
STALE_HOME="$TEST_DIR/stale_home"
OUTSIDE_DIR="$TEST_DIR/outside_wt"
STALE_TARGET="$TEST_DIR/stale_target"
mkdir -p "$STALE_HOME/.local/share/chezmoi/system/etc" "$OUTSIDE_DIR" "$STALE_TARGET"
echo "stale-file" > "$STALE_HOME/.local/share/chezmoi/system/etc/stale.conf"
cat << 'EOF' > "$STALE_HOME/.local/share/chezmoi/run_after_system-deploy.sh.tmpl"
#!/bin/bash
echo "STALE_CHEZMOI_EXECUTED"
EOF

set +e
stale_out="$(
  cd "$OUTSIDE_DIR"
  run_linux_deploy env HOME="$STALE_HOME" SYSTEM_TARGET_DIR="$STALE_TARGET" "$INSTALLED_BIN/system-deploy.sh" --dry-run 2>&1
)"
stale_status=$?
set -euo pipefail

if [ "$stale_status" -ne 0 ]; then
  echo "  PASS: missing source exits non-zero when ~/.local/share/chezmoi exists"
  passes=$((passes + 1))
else
  echo "  FAIL: missing source exited zero instead of failing closed"
  failures=$((failures + 1))
fi
assert_contains "clear missing source error displayed" "Error: could not locate system source directory" "$stale_out"
assert_not_contains "stale chezmoi dir was not read" "stale.conf" "$stale_out"
assert_not_contains "stale chezmoi hook was not executed" "STALE_CHEZMOI_EXECUTED" "$stale_out"
assert_path_absent "no files written to target" "$STALE_TARGET/etc/stale.conf"

# Test 17: Standalone Arch vs non-Arch deployment against real repo system/
echo "Test 17: Standalone Arch and non-Arch deployment against repo system/"
ARCH_TARGET="$TEST_DIR/arch_target"
mkdir -p "$ARCH_TARGET"
arch_dry="$(PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$ARCH_TARGET" "$DEPLOY_BIN" --dry-run)"
assert_contains "arch dry-run previews /etc/zsh/zshenv" "diff --git a/etc/zsh/zshenv b/etc/zsh/zshenv" "$arch_dry"
assert_contains "arch dry-run previews /etc/pacman.conf" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$arch_dry"
assert_path_absent "arch dry-run leaves /etc/zsh/zshenv absent" "$ARCH_TARGET/etc/zsh/zshenv"

PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$ARCH_TARGET" "$DEPLOY_BIN" >/dev/null
assert_file_matches "arch deploys system/etc/zsh/zshenv" "$REPO_ROOT/system/etc/zsh/zshenv" "$ARCH_TARGET/etc/zsh/zshenv"
assert_file_matches "arch deploys system/arch/etc/pacman.conf" "$REPO_ROOT/system/arch/etc/pacman.conf" "$ARCH_TARGET/etc/pacman.conf"
assert_file_matches "arch deploys system/arch/etc/xdg/reflector.conf" "$REPO_ROOT/system/arch/etc/xdg/reflector.conf" "$ARCH_TARGET/etc/xdg/reflector.conf"
assert_file_matches "arch deploys system/arch/etc/zsh/zprofile" "$REPO_ROOT/system/arch/etc/zsh/zprofile" "$ARCH_TARGET/etc/zsh/zprofile"
assert_path_absent "arch does not deploy macOS /etc/zshenv" "$ARCH_TARGET/etc/zshenv"

NON_ARCH_TARGET="$TEST_DIR/non_arch_target"
mkdir -p "$NON_ARCH_TARGET"
non_arch_dry="$(PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$NON_ARCH_OS_RELEASE" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$NON_ARCH_TARGET" "$DEPLOY_BIN" --dry-run)"
assert_contains "non-arch dry-run previews /etc/zsh/zshenv" "diff --git a/etc/zsh/zshenv b/etc/zsh/zshenv" "$non_arch_dry"
assert_not_contains "non-arch dry-run skips /etc/pacman.conf" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$non_arch_dry"
assert_path_absent "non-arch dry-run leaves /etc/zsh/zshenv absent" "$NON_ARCH_TARGET/etc/zsh/zshenv"

PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$NON_ARCH_OS_RELEASE" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$NON_ARCH_TARGET" "$DEPLOY_BIN" >/dev/null
assert_file_matches "non-arch deploys system/etc/zsh/zshenv" "$REPO_ROOT/system/etc/zsh/zshenv" "$NON_ARCH_TARGET/etc/zsh/zshenv"
assert_path_absent "non-arch does not deploy /etc/pacman.conf" "$NON_ARCH_TARGET/etc/pacman.conf"
assert_path_absent "non-arch does not deploy /etc/xdg/reflector.conf" "$NON_ARCH_TARGET/etc/xdg/reflector.conf"
assert_path_absent "non-arch does not deploy /etc/zsh/zprofile" "$NON_ARCH_TARGET/etc/zsh/zprofile"
assert_path_absent "non-arch does not deploy macOS /etc/zshenv" "$NON_ARCH_TARGET/etc/zshenv"
non_arch_file_count="$(find "$NON_ARCH_TARGET" -type f | wc -l | tr -d '[:space:]')"
expected_common_count="$(find "$REPO_ROOT/system/etc" -type f | wc -l | tr -d '[:space:]')"
assert_eq "non-arch deploys only system/etc/* files" "$expected_common_count" "$non_arch_file_count"

# Test 18: Combined wrapper (chezmoi-dry-apply) passes selected worktree source to both sides
echo "Test 18: chezmoi-dry-apply passes worktree source to chezmoi apply and standalone system-deploy"
MOCK_CHEZMOI_BIN="$TEST_DIR/mock_chezmoi_bin"
mkdir -p "$MOCK_CHEZMOI_BIN"
CHEZMOI_LOG="$TEST_DIR/chezmoi_calls.log"
cat << EOF > "$MOCK_CHEZMOI_BIN/chezmoi"
#!/bin/bash
if [[ " \$* " == *" apply "* ]]; then
  echo "CHEZMOI_APPLY_ARGS: \$*" >> "$CHEZMOI_LOG"
  exit 0
fi
echo "UNEXPECTED_CHEZMOI_SUBCMD: \$*" >&2
exit 1
EOF
chmod +x "$MOCK_CHEZMOI_BIN/chezmoi"

DRY_APPLY_BIN="$REPO_ROOT/bin/executable_chezmoi-dry-apply"
dry_apply_out="$(
  cd "$FEATURE_WT"
  PATH="$LINUX_UNAME_BIN:$MOCK_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DRY_APPLY_BIN"
)"
chezmoi_log_content="$(cat "$CHEZMOI_LOG")"
assert_contains "chezmoi apply received worktree source" "-S $FEATURE_WT apply --dry-run" "$chezmoi_log_content"
assert_contains "system deploy previewed worktree file" "feat-wt.conf" "$dry_apply_out"

# Test 19: Unreadable target returns unverified in dry-run without counting as confirmed diff
echo "Test 19: Unreadable target reports unverified without counting as confirmed diff"
UNREAD_SRC="$TEST_DIR/unread_src"
UNREAD_TGT="$TEST_DIR/unread_tgt"
MOCK_STAT_BIN="$TEST_DIR/mock_stat_bin"
mkdir -p "$UNREAD_SRC/system/etc" "$UNREAD_TGT/etc" "$MOCK_STAT_BIN"
cat << 'EOF' > "$MOCK_STAT_BIN/stat"
#!/bin/bash
echo "644 root root"
EOF
chmod +x "$MOCK_STAT_BIN/stat"
echo "secret" > "$UNREAD_SRC/system/etc/secret.conf"
echo "secret" > "$UNREAD_TGT/etc/secret.conf"
chmod 000 "$UNREAD_TGT/etc/secret.conf"
unread_dry="$(run_linux_deploy env PATH="$MOCK_STAT_BIN:$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_SOURCE_DIR="$UNREAD_SRC" SYSTEM_TARGET_DIR="$UNREAD_TGT" "$DEPLOY_BIN" --dry-run)"
chmod 644 "$UNREAD_TGT/etc/secret.conf"
assert_contains "unreadable target reports unverified (needs sudo)" "unverified (needs sudo)" "$unread_dry"
assert_contains "unreadable target is not counted as confirmed diff" "No system file changes detected." "$unread_dry"

assert_fails_with() {
  local label="$1" expected="$2"
  shift 2
  local out rc=0
  set +e
  out="$("$@" 2>&1)"
  rc=$?
  set -euo pipefail
  assert_eq "$label exits non-zero" "1" "$([ "$rc" -ne 0 ] && echo 1 || echo 0)"
  assert_contains "$label error message" "$expected" "$out"
}

# Test 20: Source discovery rejects unrelated git repos and empty explicit sources
echo "Test 20: Unrelated git repo and empty explicit sources fail closed"
UNRELATED_WT="$TEST_DIR/unrelated_wt"
mkdir -p "$UNRELATED_WT/system/etc"
git -C "$UNRELATED_WT" init -q
echo "unrelated-content" > "$UNRELATED_WT/system/etc/unrelated.conf"
assert_fails_with "unrelated git repo" "could not locate system source directory" \
  bash -c 'cd "$1" && shift && "$@"' _ "$UNRELATED_WT" env PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" SYSTEM_TARGET_DIR="$STALE_TARGET" "$INSTALLED_BIN/system-deploy.sh" --dry-run
assert_fails_with "--source=" "non-empty directory path" run_linux_deploy env SYSTEM_TARGET_DIR="$STALE_TARGET" "$DEPLOY_BIN" --dry-run --source=
assert_fails_with '-S ""' "non-empty directory path" run_linux_deploy env SYSTEM_TARGET_DIR="$STALE_TARGET" "$DEPLOY_BIN" --dry-run -S ""
assert_fails_with 'SYSTEM_SOURCE_DIR=""' "must not be empty" run_linux_deploy env SYSTEM_SOURCE_DIR="" SYSTEM_TARGET_DIR="$STALE_TARGET" "$DEPLOY_BIN" --dry-run

# Test 21: Symlinked parents and symlink/non-regular leaf targets are rejected
echo "Test 21: Symlink containment and non-regular target rejection"
SYM_SRC="$TEST_DIR/sym_src"
OUTSIDE_ESCAPE="$TEST_DIR/outside_escape"
mkdir -p "$SYM_SRC/system/etc" "$OUTSIDE_ESCAPE" "$TEST_DIR/sym_parent_tgt" "$TEST_DIR/sym_leaf_tgt/etc" "$TEST_DIR/dir_leaf_tgt/etc/escape.conf" "$TEST_DIR/fifo_leaf_tgt/etc"
echo "payload" > "$SYM_SRC/system/etc/escape.conf"
echo "payload" > "$OUTSIDE_ESCAPE/real.conf"
chmod 600 "$OUTSIDE_ESCAPE/real.conf"
ln -s "$OUTSIDE_ESCAPE" "$TEST_DIR/sym_root_tgt"
ln -s "$OUTSIDE_ESCAPE" "$TEST_DIR/sym_parent_tgt/etc"
ln -s "$OUTSIDE_ESCAPE/real.conf" "$TEST_DIR/sym_leaf_tgt/etc/escape.conf"
mkfifo "$TEST_DIR/fifo_leaf_tgt/etc/escape.conf"

assert_fails_with "symlinked target root" "symlinked target root" run_linux_deploy env SYSTEM_SOURCE_DIR="$SYM_SRC" SYSTEM_TARGET_DIR="$TEST_DIR/sym_root_tgt" "$DEPLOY_BIN"
assert_fails_with "symlinked target root prefix" "symlinked target root" run_linux_deploy env SYSTEM_SOURCE_DIR="$SYM_SRC" SYSTEM_TARGET_DIR="$TEST_DIR/sym_root_tgt/nested" "$DEPLOY_BIN"
assert_path_absent "outside dir not written through symlinked target root" "$OUTSIDE_ESCAPE/etc/escape.conf"

assert_fails_with "symlinked parent" "symlinked parent directory" run_linux_deploy env SYSTEM_SOURCE_DIR="$SYM_SRC" SYSTEM_TARGET_DIR="$TEST_DIR/sym_parent_tgt" "$DEPLOY_BIN"
assert_path_absent "outside dir not written through symlinked parent" "$OUTSIDE_ESCAPE/escape.conf"
assert_fails_with "symlink leaf" "symlink target" run_linux_deploy env SYSTEM_SOURCE_DIR="$SYM_SRC" SYSTEM_TARGET_DIR="$TEST_DIR/sym_leaf_tgt" "$DEPLOY_BIN"
assert_eq "outside symlink referent mode preserved" "600" "$(stat -c "%a" "$OUTSIDE_ESCAPE/real.conf")"
assert_fails_with "directory leaf" "non-regular target" run_linux_deploy env SYSTEM_SOURCE_DIR="$SYM_SRC" SYSTEM_TARGET_DIR="$TEST_DIR/dir_leaf_tgt" "$DEPLOY_BIN"
assert_path_absent "nothing installed inside directory leaf" "$TEST_DIR/dir_leaf_tgt/etc/escape.conf/escape.conf"
assert_fails_with "FIFO leaf" "non-regular target" run_linux_deploy env SYSTEM_SOURCE_DIR="$SYM_SRC" SYSTEM_TARGET_DIR="$TEST_DIR/fifo_leaf_tgt" "$DEPLOY_BIN" --dry-run

# Test 22: find and sort failures propagate non-zero exit
echo "Test 22: find and sort failures propagate non-zero exit"
mkdir -p "$TEST_DIR/fail_find_bin" "$TEST_DIR/fail_sort_bin"
printf '#!/bin/bash\nexit 1\n' > "$TEST_DIR/fail_find_bin/find"
printf '#!/bin/bash\nexit 1\n' > "$TEST_DIR/fail_sort_bin/sort"
chmod +x "$TEST_DIR/fail_find_bin/find" "$TEST_DIR/fail_sort_bin/sort"
assert_fails_with "failing find" "failed to enumerate or sort" env PATH="$TEST_DIR/fail_find_bin:$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run
assert_fails_with "failing sort" "failed to enumerate or sort" env PATH="$TEST_DIR/fail_sort_bin:$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run

# Test 23: Arch ID quoting forms (unquoted, double-quoted, single-quoted, mismatched)
echo "Test 23: Arch ID matching handles unquoted, double-quoted, and single-quoted forms"
for id_form in 'ID=arch' 'ID="arch"' "ID='arch'"; do
  osr_file="$TEST_DIR/osr_$(printf '%s' "$id_form" | tr -c 'a-zA-Z0-9' '_')"
  printf '%s\n' "$id_form" > "$osr_file"
  q_out="$(PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$osr_file" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$TEST_DIR/empty_arch_tgt" "$DEPLOY_BIN" --dry-run)"
  assert_contains "$id_form enables Arch subtree" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$q_out"
done
printf 'ID="arch\x27\n' > "$TEST_DIR/osr_mismatch"
mismatch_out="$(PATH="$LINUX_UNAME_BIN:$NO_CHEZMOI_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$TEST_DIR/osr_mismatch" SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$TEST_DIR/empty_arch_tgt" "$DEPLOY_BIN" --dry-run)"
assert_not_contains "mismatched quotes do not match Arch" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$mismatch_out"

echo ""
echo "Test results: $passes passed, $failures failed"
if [ "$failures" -gt 0 ]; then
  exit 1
fi
