#!/bin/bash
set -euo pipefail
umask 022

# Test suite for system-deploy dry-run functionality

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

# Check if system deployment is supported for this machine profile
check_rendered="$(chezmoi -S "$REPO_ROOT" execute-template '{{ includeTemplate "run_after_system-deploy.sh.tmpl" . }}' 2>/dev/null || true)"
if [ -z "$(echo "$check_rendered" | tr -d '[:space:]')" ]; then
  echo "System deployment is not configured for this machine profile (e.g. non-Linux). Skipping deploy tests."
  echo ""
  echo "Test results: $passes passed, $failures failed"
  exit 0
fi

profile_is_macbook="$(chezmoi -S "$REPO_ROOT" execute-template '{{ .is_macbook }}')"
if [ "$profile_is_macbook" = "true" ]; then
  # macOS deploys only the global zshenv; Linux system-tree fixtures do not apply.
  TEST_DIR="$(mktemp -d)"
  trap 'chmod -R 777 "$TEST_DIR" 2>/dev/null || true; rm -rf "$TEST_DIR"' EXIT
  SOURCE_DIR="$TEST_DIR/source"
  TARGET_DIR="$TEST_DIR/target"
  mkdir -p "$SOURCE_DIR/system/macos/etc" "$TARGET_DIR/etc"
  echo "same" > "$SOURCE_DIR/system/macos/etc/zshenv"
  cp "$SOURCE_DIR/system/macos/etc/zshenv" "$TARGET_DIR/etc/zshenv"

  echo "Test 3: macOS identical zshenv reports no changes"
  out="$(SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run)"
  assert_contains "clean reports no changes" "No system file changes detected." "$out"

  echo "Test 4: macOS zshenv changes are previewed without mutation"
  echo "modified" > "$SOURCE_DIR/system/macos/etc/zshenv"
  out="$(SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" --dry-run)"
  assert_contains "shows macOS zshenv diff" "diff --git a/etc/zshenv b/etc/zshenv" "$out"
  assert_contains "shows macOS zshenv addition" "+modified" "$out"
  assert_contains "reports dry-run summary" "[dry-run] 1 system file(s) would be changed. No system changes applied." "$out"
  target_content="$(cat "$TARGET_DIR/etc/zshenv")"
  assert_eq "target remains unchanged" "same" "$target_content"
  assert_not_contains "does not deploy Linux web-serving files" "/etc/nginx/" "$out"

  echo "Test 5: macOS live deployment updates zshenv"
  out="$(SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN")"
  assert_contains "reports zshenv changed" "System file changed: /etc/zshenv" "$out"
  target_content="$(cat "$TARGET_DIR/etc/zshenv")"
  assert_eq "target receives zshenv" "modified" "$target_content"

  echo ""
  echo "Test results: $passes passed, $failures failed"
  if [ "$failures" -gt 0 ]; then
    exit 1
  fi
  exit 0
fi

# Setup isolated test environment for subsequent tests
TEST_DIR="$(mktemp -d)"
trap 'chmod -R 777 "$TEST_DIR" 2>/dev/null || true; rm -rf "$TEST_DIR"' EXIT

# Isolated non-hetzner Arch profile for exercising Linux system deployment even when run on aslan.
NON_HETZNER_HOME="$TEST_DIR/non_hetzner_home"
mkdir -p "$NON_HETZNER_HOME/.config/chezmoi"
cat << 'EOF' > "$NON_HETZNER_HOME/.config/chezmoi/chezmoi.toml"
[data]
  machine = "lenovo"
  hostname = "lenovo"
  is_lenovo = true
  is_cloudtop = false
  is_macbook = false
  is_hp = false
  is_hetzner = false
  is_server = false
  is_linux = true
  is_arch = true
  has_wayland = true
  has_battery = true
EOF

HETZNER_HOME="$TEST_DIR/hetzner_home"
mkdir -p "$HETZNER_HOME/.config/chezmoi"
cat << 'EOF' > "$HETZNER_HOME/.config/chezmoi/chezmoi.toml"
[data]
  machine = "hetzner"
  hostname = "aslan"
  is_lenovo = false
  is_cloudtop = false
  is_macbook = false
  is_hp = false
  is_hetzner = true
  is_server = true
  is_linux = true
  is_arch = true
  has_wayland = false
  has_battery = false
EOF

run_linux_deploy() {
  HOME="$NON_HETZNER_HOME" XDG_CONFIG_HOME="$NON_HETZNER_HOME/.config" "$@"
}

SOURCE_DIR="$TEST_DIR/source"
TARGET_DIR="$TEST_DIR/target"

# Common fixtures: placed under system/etc to be portable across all Linux profiles
mkdir -p "$SOURCE_DIR/system/etc/test-config"
mkdir -p "$TARGET_DIR/etc/test-config"

# Test 3: Clean state reports no changes
echo "Test 3: Identical files report no changes"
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

# Verify target was NOT mutated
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

# Verify target was NOT created
if [ -f "$TARGET_DIR/etc/test-config/new.conf" ]; then
  echo "  FAIL: new file should not exist in target after dry run"
  failures=$((failures + 1))
else
  echo "  PASS: new file does not exist in target after dry run"
  passes=$((passes + 1))
fi

# Clean up new.conf from source for next tests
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
assert_contains "env var activates dry run" "No system changes applied." "$out"

# Test 8: SYSTEM_DEPLOY_DRY_RUN=1 environment variable activates dry-run
echo "Test 8: SYSTEM_DEPLOY_DRY_RUN=1 triggers dry run"
out="$(run_linux_deploy env SYSTEM_DEPLOY_DRY_RUN=1 SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN")"
assert_contains "env var activates dry run" "No system changes applied." "$out"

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
out="$(SYSTEM_TARGET_DIR="$ACTUAL_TARGET" "$DEPLOY_BIN" --dry-run)"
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

# Test 11: bin/executable_system-deploy.sh honors SYSTEM_SOURCE_DIR
echo "Test 11: executable_system-deploy.sh honors SYSTEM_SOURCE_DIR"
CUSTOM_SOURCE="$TEST_DIR/custom_source"
mkdir -p "$CUSTOM_SOURCE"
cat << 'EOF' > "$CUSTOM_SOURCE/run_after_system-deploy.sh.tmpl"
{{ if .is_linux -}}
echo "CUSTOM_SOURCE_DEPLOY_RUN"
{{ end -}}
EOF
custom_out="$(SYSTEM_SOURCE_DIR="$CUSTOM_SOURCE" "$DEPLOY_BIN")"
assert_contains "custom SYSTEM_SOURCE_DIR honored" "CUSTOM_SOURCE_DEPLOY_RUN" "$custom_out"

# Test 12: Avoid redundant chmod/chown on unchanged files when metadata is already correct
echo "Test 12: Avoid redundant chmod/chown when metadata already matches"
chmod 644 "$TARGET_DIR/etc/test-config/clean.conf"
ctime_before="$(stat -c "%Z" "$TARGET_DIR/etc/test-config/clean.conf")"
sleep 1
run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" >/dev/null
ctime_after="$(stat -c "%Z" "$TARGET_DIR/etc/test-config/clean.conf")"
assert_eq "file ctime preserved when metadata already matches" "$ctime_before" "$ctime_after"

# When metadata differs, live deploy updates permissions
chmod 600 "$TARGET_DIR/etc/test-config/clean.conf"
run_linux_deploy env SYSTEM_SOURCE_DIR="$SOURCE_DIR" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DEPLOY_BIN" >/dev/null
mode_after="$(stat -c "%a" "$TARGET_DIR/etc/test-config/clean.conf")"
assert_eq "file mode updated when metadata differed" "644" "$mode_after"

# Test 13: is_hetzner (aslan) skips all system deployment without mutating DEST_ROOT or calling sudo
echo "Test 13: is_hetzner skips all system deployment (zero DEST_ROOT mutations, no sudo)"
HETZNER_SRC="$TEST_DIR/hetzner_src"
HETZNER_TGT="$TEST_DIR/hetzner_tgt"
mkdir -p "$HETZNER_SRC/system/etc/zsh" "$HETZNER_SRC/system/arch/etc"
mkdir -p "$HETZNER_TGT/etc/systemd/system/transmission.service.d" "$HETZNER_TGT/etc/systemd/system/transmission-daemon.service.d"
echo "zshenv-content" > "$HETZNER_SRC/system/etc/zsh/zshenv"
echo "pacman-content" > "$HETZNER_SRC/system/arch/etc/pacman.conf"
cp "$REPO_ROOT/run_after_system-deploy.sh.tmpl" "$HETZNER_SRC/run_after_system-deploy.sh.tmpl"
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

hetzner_skip_dry="$(HOME="$HETZNER_HOME" XDG_CONFIG_HOME="$HETZNER_HOME/.config" PATH="$MOCK_BIN_SUDO:$PATH" SYSTEM_SOURCE_DIR="$HETZNER_SRC" SYSTEM_TARGET_DIR="$HETZNER_TGT" "$DEPLOY_BIN" --dry-run)"
assert_contains "hetzner dry-run mentions archnet-cfg ownership" "owned by archnet-cfg" "$hetzner_skip_dry"

hetzner_skip_live="$(HOME="$HETZNER_HOME" XDG_CONFIG_HOME="$HETZNER_HOME/.config" PATH="$MOCK_BIN_SUDO:$PATH" SYSTEM_SOURCE_DIR="$HETZNER_SRC" SYSTEM_TARGET_DIR="$HETZNER_TGT" "$DEPLOY_BIN")"
assert_contains "hetzner live mentions archnet-cfg ownership" "owned by archnet-cfg" "$hetzner_skip_live"

if [ ! -e "$HETZNER_TGT/etc/zsh/zshenv" ] && [ ! -e "$HETZNER_TGT/etc/pacman.conf" ]; then
  echo "  PASS: hetzner skipped deploying system/ and system/arch/"
  passes=$((passes + 1))
else
  echo "  FAIL: hetzner unexpectedly wrote system files into DEST_ROOT"
  failures=$((failures + 1))
fi
if [ -f "$HETZNER_TGT/etc/systemd/system/transmission.service.d/override.conf" ] && [ -f "$HETZNER_TGT/etc/systemd/system/transmission-daemon.service.d/override.conf" ]; then
  echo "  PASS: hetzner preserved existing transmission drop-ins"
  passes=$((passes + 1))
else
  echo "  FAIL: hetzner removed transmission drop-ins"
  failures=$((failures + 1))
fi
if [ -f "$SUDO_LOG" ]; then
  echo "  FAIL: sudo was called on hetzner: $(cat "$SUDO_LOG")"
  failures=$((failures + 1))
else
  echo "  PASS: sudo was never called on hetzner"
  passes=$((passes + 1))
fi

# Setup mock environment for worktree and protocol tests
MOCK_BIN="$TEST_DIR/mock_bin"
mkdir -p "$MOCK_BIN"
LEGACY_SOURCE="$TEST_DIR/legacy_source"
mkdir -p "$LEGACY_SOURCE/system/etc/test-config"
cat << 'EOF' > "$LEGACY_SOURCE/run_after_system-deploy.sh.tmpl"
{{ if .is_linux -}}
#!/bin/bash
set -euo pipefail
umask 022
echo "LEGACY_EXECUTED"
{{ end -}}
EOF

REAL_CHEZMOI="$(command -v chezmoi)"
cat << EOF > "$MOCK_BIN/chezmoi"
#!/bin/bash
if [ "\$1" = "source-path" ]; then
  echo "$LEGACY_SOURCE"
  exit 0
fi
exec "$REAL_CHEZMOI" "\$@"
EOF
chmod +x "$MOCK_BIN/chezmoi"

INSTALLED_BIN="$TEST_DIR/installed_bin"
mkdir -p "$INSTALLED_BIN"
cp "$DEPLOY_BIN" "$INSTALLED_BIN/system-deploy.sh"
chmod +x "$INSTALLED_BIN/system-deploy.sh"

FEATURE_WT="$TEST_DIR/feature_wt"
mkdir -p "$FEATURE_WT/system/etc/test-config"
git -C "$FEATURE_WT" init -q
cp "$REPO_ROOT/run_after_system-deploy.sh.tmpl" "$FEATURE_WT/run_after_system-deploy.sh.tmpl"
echo "feature-wt-content" > "$FEATURE_WT/system/etc/test-config/feat-wt.conf"

# Test 16: Installed wrapper called inside a feature worktree resolves that worktree's source
echo "Test 16: Installed wrapper inside worktree resolves worktree source instead of chezmoi source-path"
wt_out="$(
  cd "$FEATURE_WT"
  run_linux_deploy env PATH="$MOCK_BIN:$PATH" SYSTEM_TARGET_DIR="$TARGET_DIR" "$INSTALLED_BIN/system-deploy.sh" --dry-run
)"
assert_contains "worktree source diff shown" "feat-wt.conf" "$wt_out"
assert_contains "dry-run summary shown" "No system changes applied." "$wt_out"
assert_not_contains "legacy source template was not executed" "LEGACY_EXECUTED" "$wt_out"

# Test 17: Dry-run fails closed on unsupported legacy template
echo "Test 17: Dry-run fails closed on unsupported legacy template"
OUTSIDE_DIR="$TEST_DIR/outside_wt"
mkdir -p "$OUTSIDE_DIR"
set +e
legacy_out="$(
  cd "$OUTSIDE_DIR"
  run_linux_deploy env PATH="$MOCK_BIN:$PATH" SYSTEM_TARGET_DIR="$TARGET_DIR" "$INSTALLED_BIN/system-deploy.sh" --dry-run 2>&1
)"
legacy_status=$?
set -euo pipefail

if [ "$legacy_status" -ne 0 ]; then
  echo "  PASS: dry-run exits non-zero on legacy template"
  passes=$((passes + 1))
else
  echo "  FAIL: dry-run exited zero on legacy template"
  failures=$((failures + 1))
fi
assert_contains "clear protocol error displayed" "Error: system deployment template does not support dry-run protocol." "$legacy_out"
assert_contains "abort warning displayed" "Aborting to prevent unintentional live system modifications." "$legacy_out"
assert_not_contains "legacy template was not executed" "LEGACY_EXECUTED" "$legacy_out"

# Test 18: Combined wrapper (chezmoi-dry-apply) passes selected worktree source to both sides
echo "Test 18: chezmoi-dry-apply passes worktree source to chezmoi apply and system deployment"
CHEZMOI_LOG="$TEST_DIR/chezmoi_calls.log"
cat << EOF > "$MOCK_BIN/chezmoi"
#!/bin/bash
if [ "\$1" = "source-path" ]; then
  echo "$LEGACY_SOURCE"
  exit 0
fi
if [[ " \$* " == *" apply "* ]]; then
  echo "CHEZMOI_APPLY_ARGS: \$*" >> "$CHEZMOI_LOG"
  exit 0
fi
exec "$REAL_CHEZMOI" "\$@"
EOF
chmod +x "$MOCK_BIN/chezmoi"

DRY_APPLY_BIN="$REPO_ROOT/bin/executable_chezmoi-dry-apply"
dry_apply_out="$(
  cd "$FEATURE_WT"
  run_linux_deploy env PATH="$MOCK_BIN:$PATH" SYSTEM_TARGET_DIR="$TARGET_DIR" "$DRY_APPLY_BIN"
)"
chezmoi_log_content="$(cat "$CHEZMOI_LOG")"
assert_contains "chezmoi apply received worktree source" "-S $FEATURE_WT apply --dry-run" "$chezmoi_log_content"
assert_contains "system deploy previewed worktree file" "feat-wt.conf" "$dry_apply_out"

# Test 19: Cross-profile template rendering, execution, and pacman.conf precedence
echo "Test 19: Cross-profile execution (macbook, hetzner, lenovo, hp, cloudtop) and unreadable target"
mac_rendered="$(chezmoi -S "$REPO_ROOT" execute-template --override-data '{"is_macbook":true,"is_linux":false,"is_arch":false,"is_hetzner":false,"is_hp":false,"is_lenovo":false,"is_cloudtop":false,"is_server":false}' '{{ includeTemplate "run_after_system-deploy.sh.tmpl" . }}')"
assert_not_contains "macbook template avoids GNU install -D" "install -D" "$mac_rendered"
assert_contains "macbook template creates parent dirs with mkdir -p" "mkdir -p" "$mac_rendered"

MAC_TARGET="$TEST_DIR/mac_target"
mkdir -p "$MAC_TARGET"
mac_dry="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$MAC_TARGET" bash -s -- --dry-run <<< "$mac_rendered")"
assert_contains "macbook dry-run previews /etc/zshenv" "diff --git a/etc/zshenv b/etc/zshenv" "$mac_dry"
assert_path_absent "macbook dry-run leaves /etc/zshenv absent" "$MAC_TARGET/etc/zshenv"

mac_live="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$MAC_TARGET" bash -s <<< "$mac_rendered")"
assert_contains "macbook live reports /etc/zshenv changed" "System file changed: /etc/zshenv" "$mac_live"
assert_file_matches "macbook live deploys system/macos/etc/zshenv" "$REPO_ROOT/system/macos/etc/zshenv" "$MAC_TARGET/etc/zshenv"
assert_path_absent "macbook does not deploy Linux /etc/zsh/zshenv" "$MAC_TARGET/etc/zsh/zshenv"
assert_path_absent "macbook does not deploy Arch /etc/pacman.conf" "$MAC_TARGET/etc/pacman.conf"

hetzner_rendered="$(chezmoi -S "$REPO_ROOT" execute-template --override-data '{"is_macbook":false,"is_linux":true,"is_arch":true,"is_hetzner":true,"is_hp":false,"is_lenovo":false,"is_cloudtop":false,"is_server":true}' '{{ includeTemplate "run_after_system-deploy.sh.tmpl" . }}')"
HETZNER_TARGET="$TEST_DIR/hetzner_target"
mkdir -p "$HETZNER_TARGET/etc/systemd/system/transmission.service.d"
echo "preserve" > "$HETZNER_TARGET/etc/systemd/system/transmission.service.d/override.conf"
hetzner_dry="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$HETZNER_TARGET" bash -s -- --dry-run <<< "$hetzner_rendered")"
assert_contains "hetzner dry-run skips with archnet-cfg message" "owned by archnet-cfg" "$hetzner_dry"
assert_not_contains "hetzner dry-run does not diff /etc/pacman.conf" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$hetzner_dry"

hetzner_live="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$HETZNER_TARGET" bash -s <<< "$hetzner_rendered")"
assert_contains "hetzner live skips with archnet-cfg message" "owned by archnet-cfg" "$hetzner_live"
if [ ! -e "$HETZNER_TARGET/etc/pacman.conf" ] && [ ! -e "$HETZNER_TARGET/etc/zsh/zshenv" ] && [ -f "$HETZNER_TARGET/etc/systemd/system/transmission.service.d/override.conf" ]; then
  echo "  PASS: hetzner live made zero system changes under DEST_ROOT"
  passes=$((passes + 1))
else
  echo "  FAIL: hetzner live modified DEST_ROOT"
  failures=$((failures + 1))
fi

verify_arch_profile() {
  local name="$1" override_json="$2"
  local rendered target dry_out
  rendered="$(chezmoi -S "$REPO_ROOT" execute-template --override-data "$override_json" '{{ includeTemplate "run_after_system-deploy.sh.tmpl" . }}')"
  target="$TEST_DIR/${name}_target"
  mkdir -p "$target"

  dry_out="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$target" bash -s -- --dry-run <<< "$rendered")"
  assert_contains "$name dry-run previews /etc/zsh/zshenv" "diff --git a/etc/zsh/zshenv b/etc/zsh/zshenv" "$dry_out"
  assert_contains "$name dry-run previews /etc/pacman.conf" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$dry_out"
  assert_path_absent "$name dry-run leaves /etc/zsh/zshenv absent" "$target/etc/zsh/zshenv"

  SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$target" bash -s <<< "$rendered" >/dev/null
  assert_file_matches "$name deploys system/etc/zsh/zshenv" "$REPO_ROOT/system/etc/zsh/zshenv" "$target/etc/zsh/zshenv"
  assert_file_matches "$name deploys system/arch/etc/pacman.conf" "$REPO_ROOT/system/arch/etc/pacman.conf" "$target/etc/pacman.conf"
  assert_file_matches "$name deploys system/arch/etc/xdg/reflector.conf" "$REPO_ROOT/system/arch/etc/xdg/reflector.conf" "$target/etc/xdg/reflector.conf"
  assert_file_matches "$name deploys system/arch/etc/zsh/zprofile" "$REPO_ROOT/system/arch/etc/zsh/zprofile" "$target/etc/zsh/zprofile"
  assert_path_absent "$name does not deploy macOS /etc/zshenv" "$target/etc/zshenv"
}

verify_arch_profile lenovo '{"is_macbook":false,"is_linux":true,"is_arch":true,"is_hetzner":false,"is_hp":false,"is_lenovo":true,"is_cloudtop":false,"is_server":false}'
lenovo_pacman_content="$(cat "$TEST_DIR/lenovo_target/etc/pacman.conf")"
assert_contains "lenovo pacman.conf enables core-testing" $'\n[core-testing]' "$lenovo_pacman_content"
assert_contains "lenovo pacman.conf enables multilib-testing" $'\n[multilib-testing]' "$lenovo_pacman_content"

verify_arch_profile hp '{"is_macbook":false,"is_linux":true,"is_arch":true,"is_hetzner":false,"is_hp":true,"is_lenovo":false,"is_cloudtop":false,"is_server":false}'

cloudtop_rendered="$(chezmoi -S "$REPO_ROOT" execute-template --override-data '{"is_macbook":false,"is_linux":true,"is_arch":false,"is_hetzner":false,"is_hp":false,"is_lenovo":false,"is_cloudtop":true,"is_server":false}' '{{ includeTemplate "run_after_system-deploy.sh.tmpl" . }}')"
CLOUDTOP_TARGET="$TEST_DIR/cloudtop_target"
mkdir -p "$CLOUDTOP_TARGET"
cloudtop_dry="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$CLOUDTOP_TARGET" bash -s -- --dry-run <<< "$cloudtop_rendered")"
assert_contains "cloudtop dry-run previews /etc/zsh/zshenv" "diff --git a/etc/zsh/zshenv b/etc/zsh/zshenv" "$cloudtop_dry"
assert_not_contains "cloudtop dry-run does not preview /etc/pacman.conf" "diff --git a/etc/pacman.conf b/etc/pacman.conf" "$cloudtop_dry"
assert_path_absent "cloudtop dry-run leaves /etc/zsh/zshenv absent" "$CLOUDTOP_TARGET/etc/zsh/zshenv"

SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$CLOUDTOP_TARGET" bash -s <<< "$cloudtop_rendered" >/dev/null
assert_file_matches "cloudtop deploys system/etc/zsh/zshenv" "$REPO_ROOT/system/etc/zsh/zshenv" "$CLOUDTOP_TARGET/etc/zsh/zshenv"
assert_path_absent "cloudtop does not deploy Arch /etc/pacman.conf" "$CLOUDTOP_TARGET/etc/pacman.conf"
assert_path_absent "cloudtop does not deploy Arch /etc/xdg/reflector.conf" "$CLOUDTOP_TARGET/etc/xdg/reflector.conf"
assert_path_absent "cloudtop does not deploy Arch /etc/zsh/zprofile" "$CLOUDTOP_TARGET/etc/zsh/zprofile"
assert_path_absent "cloudtop does not deploy macOS /etc/zshenv" "$CLOUDTOP_TARGET/etc/zshenv"
cloudtop_file_count="$(find "$CLOUDTOP_TARGET" -type f | wc -l | tr -d '[:space:]')"
expected_common_count="$(find "$REPO_ROOT/system/etc" -type f | wc -l | tr -d '[:space:]')"
assert_eq "cloudtop deploys only system/etc/* files (no arch/macos/hetzner)" "$expected_common_count" "$cloudtop_file_count"

# Unreadable target returns unverified in dry-run without counting as confirmed diff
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
unread_dry="$(run_linux_deploy env PATH="$MOCK_STAT_BIN:$PATH" SYSTEM_SOURCE_DIR="$UNREAD_SRC" SYSTEM_TARGET_DIR="$UNREAD_TGT" "$DEPLOY_BIN" --dry-run)"
chmod 644 "$UNREAD_TGT/etc/secret.conf"
assert_contains "unreadable target reports unverified (needs sudo)" "unverified (needs sudo)" "$unread_dry"
assert_contains "unreadable target is not counted as confirmed diff" "No system file changes detected." "$unread_dry"

echo ""
echo "Test results: $passes passed, $failures failed"
if [ "$failures" -gt 0 ]; then
  exit 1
fi
