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
  system_diff_header="diff --git a/etc/zshenv b/etc/zshenv"
else
  # Isolated non-hetzner Arch profile so user+system preview tests pass on aslan too.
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

  run_profile_dry_apply() {
    HOME="$NON_HETZNER_HOME" XDG_CONFIG_HOME="$NON_HETZNER_HOME/.config" "$@"
  }

  system_source_file="$ISOLATED_SOURCE/system/etc/test-config/test.conf"
  system_target_file="$ISOLATED_SYS_TARGET/etc/test-config/test.conf"
  system_diff_header="diff --git a/etc/test-config/test.conf b/etc/test-config/test.conf"
fi

# Configure minimal chezmoi source with both a user dotfile and system deploy template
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

# Copy system-deploy template into isolated source
cp "$REPO_ROOT/run_after_system-deploy.sh.tmpl" "$ISOLATED_SOURCE/run_after_system-deploy.sh.tmpl"
mkdir -p "$ISOLATED_SOURCE/bin"
cp "$REPO_ROOT/bin/executable_system-deploy.sh" "$ISOLATED_SOURCE/bin/executable_system-deploy.sh"
chmod +x "$ISOLATED_SOURCE/bin/executable_system-deploy.sh"

# Test 3: chezmoi-dry-apply previews BOTH user dotfiles and system deploy
echo "Test 3: Previews both user dotfiles and system changes without mutating either"
out="$(run_profile_dry_apply env SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"

assert_contains "shows dotfile diff header" "diff --git a/.config/testapp/config.txt b/.config/testapp/config.txt" "$out"
assert_contains "shows dotfile diff addition" "+modified-dotfile" "$out"
assert_contains "shows system diff header" "$system_diff_header" "$out"
assert_contains "shows system diff addition" "+modified-sys" "$out"
assert_contains "shows system dry-run summary" "[dry-run] 1 system file(s) would be changed. No system changes applied." "$out"
assert_not_contains "dry-run output contains no Nginx paths" "/etc/nginx" "$out"

# Verify neither user target nor system target was modified
dest_content="$(cat "$ISOLATED_DEST/.config/testapp/config.txt")"
assert_eq "user target not modified" "original-dotfile" "$dest_content"

sys_content="$(cat "$system_target_file")"
assert_eq "system target not modified" "original-sys" "$sys_content"

# Test 4: When clean, system deploy reports no changes
echo "Test 4: Clean state reports no changes"
echo "modified-dotfile" > "$ISOLATED_DEST/.config/testapp/config.txt"
echo "modified-sys" > "$system_target_file"

clean_out="$(run_profile_dry_apply env SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"
assert_contains "reports no system file changes" "No system file changes detected." "$clean_out"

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
  # Test 8: is_hetzner previews user dotfiles while skipping system deployment
  echo "Test 8: is_hetzner previews user dotfiles and skips system deployment"
  echo "original-dotfile" > "$ISOLATED_DEST/.config/testapp/config.txt"
  echo "modified-dotfile" > "$ISOLATED_SOURCE/dot_config/testapp/config.txt"
  echo "original-sys" > "$system_target_file"
  hetzner_out="$(HOME="$HETZNER_HOME" XDG_CONFIG_HOME="$HETZNER_HOME/.config" SYSTEM_TARGET_DIR="$ISOLATED_SYS_TARGET" "$DRY_APPLY_BIN" -S "$ISOLATED_SOURCE" -D "$ISOLATED_DEST")"
  assert_contains "hetzner previews dotfile diff" "+modified-dotfile" "$hetzner_out"
  assert_contains "hetzner skips system deployment with archnet-cfg note" "owned by archnet-cfg" "$hetzner_out"
  assert_not_contains "hetzner does not diff system files" "+modified-sys" "$hetzner_out"
  assert_eq "hetzner user target untouched" "original-dotfile" "$(cat "$ISOLATED_DEST/.config/testapp/config.txt")"
  assert_eq "hetzner system target untouched" "original-sys" "$(cat "$system_target_file")"
fi

# Test 9: .chezmoiignore excludes user systemd units on all non-Aslan profiles and includes them on hetzner
echo "Test 9: User systemd units ignored on lenovo/hp/cloudtop/macbook and included on hetzner"
write_profile_chezmoi_config() {
  local profile="$1" cfg_dir="$2"
  local hostname="$profile"
  [ "$profile" = "hetzner" ] && hostname="aslan"
  local is_lenovo=false is_cloudtop=false is_macbook=false is_hp=false is_hetzner=false is_server=false is_linux=true is_arch=false has_wayland=false has_battery=false
  case "$profile" in
    lenovo) is_lenovo=true; is_arch=true; has_wayland=true; has_battery=true ;;
    hp) is_hp=true; is_arch=true; has_battery=true ;;
    cloudtop) is_cloudtop=true ;;
    macbook) is_macbook=true; is_linux=false; has_battery=true ;;
    hetzner) is_hetzner=true; is_server=true; is_arch=true ;;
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

  if [ "$profile" = "hetzner" ]; then
    assert_not_contains "hetzner .chezmoiignore keeps .config/systemd/**" ".config/systemd/**" "$ignore_rendered"
    assert_not_contains "hetzner chezmoi ignored omits .config/systemd" ".config/systemd" "$ignored_out"
    for unit in minikube.service port-fwd-prometheus.service infotb.service job-applier.service notify-failure@.service; do
      assert_contains "hetzner manages $unit" ".config/systemd/user/$unit" "$managed_out"
    done
  else
    assert_contains "$profile .chezmoiignore excludes .config/systemd/**" ".config/systemd/**" "$ignore_rendered"
    assert_contains "$profile chezmoi ignored includes .config/systemd" ".config/systemd" "$ignored_out"
    assert_not_contains "$profile chezmoi managed omits .config/systemd/user/" ".config/systemd/user/" "$managed_out"
  fi
done

echo ""
echo "Test results: $passes passed, $failures failed"
if [ "$failures" -gt 0 ]; then
  exit 1
fi
