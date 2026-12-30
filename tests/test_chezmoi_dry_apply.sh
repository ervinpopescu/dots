#!/bin/bash
set -euo pipefail
umask 022

# Test suite for chezmoi-dry-apply helper

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DRY_APPLY_BIN="$REPO_ROOT/bin/executable_chezmoi-dry-apply"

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

echo "Running chezmoi-dry-apply tests..."

# Test 1: --help displays usage
echo "Test 1: --help displays usage"
help_out="$("$DRY_APPLY_BIN" --help)"
assert_contains "help contains usage" "Usage: chezmoi-dry-apply [OPTIONS]" "$help_out"
assert_contains "help mentions chezmoi apply dry-run" "chezmoi apply --dry-run --verbose" "$help_out"
assert_contains "help mentions system-deploy dry-run" "system-deploy.sh --dry-run" "$help_out"

# Test 2: Error on missing argument to -S
echo "Test 2: Missing argument to -S fails"
if "$DRY_APPLY_BIN" -S >/dev/null 2>&1; then
  echo "  FAIL: -S without path should return non-zero"
  failures=$((failures + 1))
else
  echo "  PASS: -S without path returns non-zero"
  passes=$((passes + 1))
fi

# Setup isolated test environment
TEST_DIR="$(mktemp -d)"
trap 'rm -rf "$TEST_DIR"' EXIT

ISOLATED_SOURCE="$TEST_DIR/source"
ISOLATED_DEST="$TEST_DIR/dest"
ISOLATED_SYS_TARGET="$TEST_DIR/sys_target"

mkdir -p "$ISOLATED_SOURCE" "$ISOLATED_DEST" "$ISOLATED_SYS_TARGET"

run_profile_dry_apply() {
  "$@"
}

profile_is_macbook="$(chezmoi -S "$REPO_ROOT" execute-template '{{ .is_macbook }}')"
if [ "$profile_is_macbook" = "true" ]; then
  echo "Test: macOS XDG environment renders tool configuration"
  macos_vars="$(chezmoi -S "$REPO_ROOT" execute-template '{{ includeTemplate "dot_config/zsh/env/vars.zsh.tmpl" . }}')"
  assert_contains "Docker uses XDG config" "export DOCKER_CONFIG=\"\$XDG_CONFIG_HOME\"/docker" "$macos_vars"
  assert_contains "Vim uses XDG config" 'export VIMINIT=' "$macos_vars"

  system_source_file="$ISOLATED_SOURCE/system/macos/etc/zshenv"
  system_target_file="$ISOLATED_SYS_TARGET/etc/zshenv"
else
  # Isolated non-aslan Linux profile so user+system preview tests pass on any Linux host.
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

  LINUX_UNAME_BIN="$TEST_DIR/linux_uname_bin"
  make_mock_uname "$LINUX_UNAME_BIN" "Linux" "lenovo"
  ASLAN_UNAME_BIN="$TEST_DIR/aslan_uname_bin"
  make_mock_uname "$ASLAN_UNAME_BIN" "Linux" "aslan"
  ARCH_OS_RELEASE="$TEST_DIR/os-release-arch"
  printf 'ID=arch\n' > "$ARCH_OS_RELEASE"

  run_profile_dry_apply() {
    HOME="$NON_HETZNER_HOME" XDG_CONFIG_HOME="$NON_HETZNER_HOME/.config" PATH="$LINUX_UNAME_BIN:$PATH" SYSTEM_DEPLOY_OS_RELEASE="$ARCH_OS_RELEASE" "$@"
  }

  system_source_file="$ISOLATED_SOURCE/system/etc/test-config/test.conf"
  system_target_file="$ISOLATED_SYS_TARGET/etc/test-config/test.conf"
  system_diff_header="diff --git a/etc/test-config/test.conf b/etc/test-config/test.conf"
fi

# Configure minimal chezmoi source with both a user dotfile and standalone system-deploy
cat << 'EOF' > "$ISOLATED_SOURCE/.chezmoiignore"
system/**
tests/**
EOF

# User dotfile managed by chezmoi
mkdir -p "$ISOLATED_SOURCE/dot_config/testapp"
mkdir -p "$ISOLATED_DEST/.config/testapp"
echo "original-dotfile" > "$ISOLATED_DEST/.config/testapp/config.txt"
echo "modified-dotfile" > "$ISOLATED_SOURCE/dot_config/testapp/config.txt"

# System file managed by system/ tree
mkdir -p "$(dirname "$system_source_file")" "$(dirname "$system_target_file")"
echo "original-sys" > "$system_target_file"
echo "modified-sys" > "$system_source_file"

# Copy standalone system-deploy into isolated source
mkdir -p "$ISOLATED_SOURCE/bin"
cp "$REPO_ROOT/bin/executable_system-deploy.sh" "$ISOLATED_SOURCE/bin/executable_system-deploy.sh"
chmod +x "$ISOLATED_SOURCE/bin/executable_system-deploy.sh"

# Test 3: chezmoi-dry-apply previews BOTH user dotfiles and system deploy
echo "Test 3: Previews both user dotfiles and system changes without mutating either"
out="$(run_profile_dry_apply env SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"

assert_contains "shows dotfile diff header" "diff --git a/.config/testapp/config.txt b/.config/testapp/config.txt" "$out"
assert_contains "shows dotfile diff addition" "+modified-dotfile" "$out"
if [ "$profile_is_macbook" = "true" ]; then
  assert_contains "macOS system deploy skips cleanly" "managed by nix-darwin" "$out"
else
  assert_contains "shows system diff header" "$system_diff_header" "$out"
  assert_contains "shows system diff addition" "+modified-sys" "$out"
  assert_contains "shows system dry-run summary" "[dry-run] 1 system file(s) would be changed. No system changes applied." "$out"
fi
assert_not_contains "dry-run output contains no Nginx paths" "/etc/nginx" "$out"

# Verify neither user target nor system target was modified
dest_content="$(cat "$ISOLATED_DEST/.config/testapp/config.txt")"
assert_eq "user target not modified" "original-dotfile" "$dest_content"

sys_content="$(cat "$system_target_file")"
assert_eq "system target not modified" "original-sys" "$sys_content"

# Test 4: When clean, system deploy reports no changes (or skips on macOS)
echo "Test 4: Clean state reports no changes"
echo "modified-dotfile" > "$ISOLATED_DEST/.config/testapp/config.txt"
echo "modified-sys" > "$system_target_file"

clean_out="$(run_profile_dry_apply env SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"
if [ "$profile_is_macbook" = "true" ]; then
  assert_contains "macOS system deploy skips cleanly" "managed by nix-darwin" "$clean_out"
else
  assert_contains "reports no system file changes" "No system file changes detected." "$clean_out"
fi

# Test 5: Target argument forwarding
echo "Test 5: Target arguments restrict dotfile preview"
echo "unrelated-change" > "$ISOLATED_SOURCE/dot_config/testapp/config.txt"
mkdir -p "$ISOLATED_SOURCE/dot_config/otherapp" "$ISOLATED_DEST/.config/otherapp"
echo "other-original" > "$ISOLATED_DEST/.config/otherapp/other.txt"
echo "other-modified" > "$ISOLATED_SOURCE/dot_config/otherapp/other.txt"

target_out="$(run_profile_dry_apply env SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST" "$ISOLATED_DEST/.config/otherapp/other.txt")"
assert_contains "shows specified target diff" ".config/otherapp/other.txt" "$target_out"

# Test 6: SYSTEM_DEPLOY_BIN override honored
echo "Test 6: SYSTEM_DEPLOY_BIN override honored"
MOCK_DEPLOY="$TEST_DIR/mock_deploy.sh"
cat << 'EOF' > "$MOCK_DEPLOY"
#!/bin/bash
echo "MOCK_DEPLOY_CALLED: $*"
EOF
chmod +x "$MOCK_DEPLOY"

mock_out="$(SYSTEM_DEPLOY_BIN="$MOCK_DEPLOY" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"
assert_contains "mock deploy was called with --dry-run" "MOCK_DEPLOY_CALLED: --dry-run" "$mock_out"

# Test 7: Failure propagation from chezmoi apply
echo "Test 7: Failure from invalid chezmoi argument returns non-zero"
if "$DRY_APPLY_BIN" --invalid-argument-xyz >/dev/null 2>&1; then
  echo "  FAIL: invalid chezmoi argument should return non-zero"
  failures=$((failures + 1))
else
  echo "  PASS: invalid chezmoi argument returns non-zero"
  passes=$((passes + 1))
fi

if [ "$profile_is_macbook" != "true" ]; then
  # Test 8: aslan previews user dotfiles while skipping system deployment
  echo "Test 8: aslan previews user dotfiles and skips system deployment"
  echo "original-dotfile" > "$ISOLATED_DEST/.config/testapp/config.txt"
  echo "modified-dotfile" > "$ISOLATED_SOURCE/dot_config/testapp/config.txt"
  echo "original-sys" > "$system_target_file"
  hetzner_out="$(HOME="$HETZNER_HOME" XDG_CONFIG_HOME="$HETZNER_HOME/.config" PATH="$ASLAN_UNAME_BIN:$PATH" SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"
  assert_contains "aslan previews dotfile diff" "+modified-dotfile" "$hetzner_out"
  assert_contains "aslan skips system deployment with archnet-cfg note" "owned by archnet-cfg" "$hetzner_out"
  assert_not_contains "aslan does not diff system files" "+modified-sys" "$hetzner_out"
  assert_eq "aslan user target untouched" "original-dotfile" "$(cat "$ISOLATED_DEST/.config/testapp/config.txt")"
  assert_eq "aslan system target untouched" "original-sys" "$(cat "$system_target_file")"
fi

# Test 9: Missing repo source fails closed instead of falling back to ~/.local/share/chezmoi
echo "Test 9: Missing source fails closed when ~/.local/share/chezmoi exists"
INSTALLED_DIR="$TEST_DIR/installed_bin"
OUTSIDE_DIR="$TEST_DIR/outside_dir"
STALE_HOME="$TEST_DIR/stale_home"
STALE_CHEZMOI_LOG="$TEST_DIR/stale_chezmoi.log"
STALE_MOCK_BIN="$TEST_DIR/stale_mock_bin"
mkdir -p "$INSTALLED_DIR" "$OUTSIDE_DIR" "$STALE_HOME/.local/share/chezmoi/system/etc" "$STALE_MOCK_BIN"
cp "$DRY_APPLY_BIN" "$INSTALLED_DIR/chezmoi-dry-apply"
chmod +x "$INSTALLED_DIR/chezmoi-dry-apply"
echo "stale-file" > "$STALE_HOME/.local/share/chezmoi/system/etc/stale.conf"
cat << 'EOF' > "$STALE_HOME/.local/share/chezmoi/run_after_system-deploy.sh.tmpl"
#!/bin/bash
echo "STALE_HOOK_EXECUTED"
EOF
cat << EOF > "$STALE_MOCK_BIN/chezmoi"
#!/bin/bash
echo "CHEZMOI_CALLED: \$*" >> "$STALE_CHEZMOI_LOG"
exit 0
EOF
chmod +x "$STALE_MOCK_BIN/chezmoi"

set +e
stale_out="$(
  cd "$OUTSIDE_DIR"
  HOME="$STALE_HOME" PATH="$STALE_MOCK_BIN:$PATH" "$INSTALLED_DIR/chezmoi-dry-apply" 2>&1
)"
stale_status=$?
set -euo pipefail

if [ "$stale_status" -ne 0 ]; then
  echo "  PASS: chezmoi-dry-apply exits non-zero when repo source is missing"
  passes=$((passes + 1))
else
  echo "  FAIL: chezmoi-dry-apply exited zero when repo source was missing"
  failures=$((failures + 1))
fi
assert_contains "reports missing dots source error" "Error: could not locate dots source directory" "$stale_out"
assert_not_contains "does not run stale hook" "STALE_HOOK_EXECUTED" "$stale_out"
if [ -f "$STALE_CHEZMOI_LOG" ]; then
  echo "  FAIL: chezmoi was invoked despite missing source: $(cat "$STALE_CHEZMOI_LOG")"
  failures=$((failures + 1))
else
  echo "  PASS: chezmoi was not invoked when source was missing"
  passes=$((passes + 1))
fi

# Test 10: .chezmoiignore hands .config/systemd/** to Nix Home Manager across all profiles
echo "Test 10: User systemd units handed off to Nix Home Manager in .chezmoiignore across all profiles"
write_profile_chezmoi_config() {
  local profile="$1" cfg_dir="$2"
  local hostname="$profile"
  [ "$profile" = "hetzner" ] && hostname="aslan"
  local is_lenovo=false is_cloudtop=false is_macbook=false is_hp=false is_hetzner=false is_server=false is_linux=true is_arch=false has_wayland=false has_battery=false
  case "$profile" in
    lenovo)
      is_lenovo=true
      is_arch=true
      has_wayland=true
      has_battery=true
      ;;
    hp)
      is_hp=true
      is_arch=true
      has_battery=true
      ;;
    cloudtop) is_cloudtop=true ;;
    macbook)
      is_macbook=true
      is_linux=false
      has_battery=true
      ;;
    hetzner)
      is_hetzner=true
      is_server=true
      is_arch=true
      ;;
  esac
  mkdir -p "$cfg_dir"
  cat << EOF > "$cfg_dir/chezmoi.toml"
[data]
  machine = "$profile"
  hostname = "$hostname"
  is_lenovo = $is_lenovo
  is_cloudtop = $is_cloudtop
  is_macbook = $is_macbook
  is_hp = $is_hp
  is_hetzner = $is_hetzner
  is_server = $is_server
  is_linux = $is_linux
  is_arch = $is_arch
  has_wayland = $has_wayland
  has_battery = $has_battery
EOF
}

for profile in lenovo hp cloudtop macbook hetzner; do
  p_home="$TEST_DIR/profile_${profile}_home"
  write_profile_chezmoi_config "$profile" "$p_home/.config/chezmoi"
  ignore_rendered="$(HOME="$p_home" XDG_CONFIG_HOME="$p_home/.config" chezmoi -S "$REPO_ROOT" execute-template --file "$REPO_ROOT/.chezmoiignore")"
  ignored_out="$(HOME="$p_home" XDG_CONFIG_HOME="$p_home/.config" chezmoi -S "$REPO_ROOT" ignored)"
  managed_out="$(HOME="$p_home" XDG_CONFIG_HOME="$p_home/.config" chezmoi -S "$REPO_ROOT" managed)"

  assert_contains "$profile .chezmoiignore excludes .config/systemd/**" ".config/systemd/**" "$ignore_rendered"
  assert_contains "$profile chezmoi ignored includes .config" ".config" "$ignored_out"
  assert_not_contains "$profile chezmoi managed omits .config/systemd/user/" ".config/systemd/user/" "$managed_out"
done

assert_fails_with() {
  local label="$1" expected="$2"
  shift 2
  local out rc=0
  set +e
  out="$("$@" 2>&1)"
  rc=$?
  set -euo pipefail
  assert_eq "$label exits non-zero" "1" "$([ "$rc" -ne 0 ] && echo 1 || echo 0)"
  assert_contains "$label error" "$expected" "$out"
}

# Test 11: Conflicting dry-run disable flags and invalid sources fail closed
echo "Test 11: Conflicting dry-run disable flags and invalid sources fail closed"
GUARD_LOG="$TEST_DIR/guard_calls.log"
GUARD_MOCK_BIN="$TEST_DIR/guard_mock_bin"
UNRELATED_GIT="$TEST_DIR/unrelated_git"
mkdir -p "$GUARD_MOCK_BIN" "$UNRELATED_GIT/system/etc"
git -C "$UNRELATED_GIT" init -q
printf '#!/bin/bash\necho "CHEZMOI: $*" >> "%s"\n' "$GUARD_LOG" > "$GUARD_MOCK_BIN/chezmoi"
printf '#!/bin/bash\necho "DEPLOY: $*" >> "%s"\n' "$GUARD_LOG" > "$TEST_DIR/rel_deploy.sh"
chmod +x "$GUARD_MOCK_BIN/chezmoi" "$TEST_DIR/rel_deploy.sh"
for bad_flag in --dry-run=false -n=false -vn=false --no-dry-run --dry-run=0; do
  assert_fails_with "$bad_flag" "cannot disable dry-run mode" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" "$bad_flag"
done
for bad_src in --source= -S=; do
  assert_fails_with "$bad_src" "non-empty directory path" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" "$bad_src"
done
for grp_src in -nS../../.. -nS=../../.. -vS./tests -RS../../..; do
  assert_fails_with "$grp_src" "not grouped" bash -c 'cd "$1" && shift && "$@"' _ "$REPO_ROOT" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" --source . "$grp_src"
done
assert_fails_with '-S ""' "non-empty directory path" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" -S ""
assert_fails_with '-S ./tests (no system/)' "missing system/" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" -S "$REPO_ROOT/tests"
assert_fails_with 'SYSTEM_SOURCE_DIR=""' "must not be empty" env PATH="$GUARD_MOCK_BIN:$PATH" SYSTEM_SOURCE_DIR="" "$DRY_APPLY_BIN"
assert_fails_with "unrelated git repo" "could not locate dots source directory" bash -c 'cd "$1" && shift && "$@"' _ "$UNRELATED_GIT" env PATH="$GUARD_MOCK_BIN:$PATH" "$INSTALLED_DIR/chezmoi-dry-apply"
assert_fails_with "--destination -D -n=false" "cannot disable dry-run mode" bash -c 'cd "$1" && shift && "$@"' _ "$REPO_ROOT" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" --source . --destination -D -n=false
assert_fails_with "--destination -D -vS./tests" "not grouped" bash -c 'cd "$1" && shift && "$@"' _ "$REPO_ROOT" env PATH="$GUARD_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" --source . --destination -D -vS./tests
assert_eq "rejected flags/sources never invoked chezmoi" "0" "$([ -f "$GUARD_LOG" ] && echo 1 || echo 0)"
for src_flag in --source=./source -S./source -S=./source; do
  : > "$GUARD_LOG"
  (cd "$TEST_DIR" && PATH="$GUARD_MOCK_BIN:$PATH" SYSTEM_DEPLOY_BIN="$TEST_DIR/rel_deploy.sh" "$DRY_APPLY_BIN" -S "$REPO_ROOT" "$src_flag" >/dev/null)
  rel_log="$(cat "$GUARD_LOG")"
  assert_contains "$src_flag canonical chezmoi" "CHEZMOI: -S $ISOLATED_SOURCE apply --dry-run --verbose" "$rel_log"
  assert_not_contains "$src_flag not forwarded raw" "$src_flag" "$rel_log"
  assert_contains "$src_flag canonical deploy" "DEPLOY: --dry-run -S $ISOLATED_SOURCE" "$rel_log"
done
: > "$GUARD_LOG"
(cd "$REPO_ROOT" && PATH="$GUARD_MOCK_BIN:$PATH" SYSTEM_DEPLOY_BIN="$TEST_DIR/rel_deploy.sh" "$DRY_APPLY_BIN" --source . -- -nS../../.. >/dev/null)
assert_contains "positional arg after -- not rejected" "-- -nS../../.." "$(cat "$GUARD_LOG")"
for ok_arg in -D./SomeDir -c./Settings.toml -vD./SomeDir -Dn=false -vn=true; do
  : > "$GUARD_LOG"
  (cd "$REPO_ROOT" && PATH="$GUARD_MOCK_BIN:$PATH" SYSTEM_DEPLOY_BIN="$TEST_DIR/rel_deploy.sh" "$DRY_APPLY_BIN" --source . "$ok_arg" >/dev/null)
  assert_contains "$ok_arg forwarded unchanged" " $ok_arg" "$(cat "$GUARD_LOG")"
done
for sep_val in ./SomeDir -SomeDir; do
  : > "$GUARD_LOG"
  (cd "$REPO_ROOT" && PATH="$GUARD_MOCK_BIN:$PATH" SYSTEM_DEPLOY_BIN="$TEST_DIR/rel_deploy.sh" "$DRY_APPLY_BIN" --source . -D "$sep_val" >/dev/null)
  assert_contains "-D $sep_val forwarded unchanged" "-D $sep_val" "$(cat "$GUARD_LOG")"
done

# Test 12: Darwin preview warns about legacy hook while legacy hook still previews /etc/zshenv
echo "Test 12: Darwin warns about retained legacy hook and legacy hook previews /etc/zshenv"
DARWIN_MOCK_BIN="$TEST_DIR/darwin_mock_bin"
make_mock_uname "$DARWIN_MOCK_BIN" "Darwin" "macbook"
cp "$GUARD_MOCK_BIN/chezmoi" "$DARWIN_MOCK_BIN/chezmoi"
darwin_warn_out="$(PATH="$DARWIN_MOCK_BIN:$PATH" "$DRY_APPLY_BIN" -S "$REPO_ROOT" 2>&1)"
assert_contains "Darwin warns about legacy hook /etc/zshenv" "run_after_system-deploy.sh.tmpl still manages /etc/zshenv" "$darwin_warn_out"
assert_contains "Darwin standalone system-deploy still skips" "managed by nix-darwin" "$darwin_warn_out"
LEGACY_MAC_TARGET="$TEST_DIR/legacy_mac_target"
mkdir -p "$LEGACY_MAC_TARGET"
chezmoi -S "$REPO_ROOT" execute-template --override-data '{"is_linux":false,"is_hetzner":false,"is_macbook":true,"is_arch":false}' --file "$REPO_ROOT/run_after_system-deploy.sh.tmpl" > "$TEST_DIR/legacy_mac_deploy.sh"
legacy_mac_out="$(SYSTEM_SOURCE_DIR="$REPO_ROOT" SYSTEM_TARGET_DIR="$LEGACY_MAC_TARGET" bash "$TEST_DIR/legacy_mac_deploy.sh" --dry-run)"
assert_contains "legacy Darwin hook previews /etc/zshenv" "diff --git a/etc/zshenv b/etc/zshenv" "$legacy_mac_out"
assert_eq "legacy Darwin hook dry-run left target untouched" "0" "$([ -e "$LEGACY_MAC_TARGET/etc/zshenv" ] && echo 1 || echo 0)"

echo ""
echo "Test results: $passes passed, $failures failed"
if [ "$failures" -gt 0 ]; then
  exit 1
fi
