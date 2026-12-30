#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$REPO_ROOT/nix/scripts/reload-launch-agents.sh"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

PASS=0
FAIL=0

assert_eq() {
  local name="$1" got="$2" want="$3"
  if [[ "$got" == "$want" ]]; then
    PASS=$((PASS + 1))
  else
    echo "FAIL: $name: got '$got', want '$want'" >&2
    FAIL=$((FAIL + 1))
  fi
}

assert_contains() {
  local name="$1" haystack="$2" needle="$3"
  if [[ "$haystack" == *"$needle"* ]]; then
    PASS=$((PASS + 1))
  else
    echo "FAIL: $name: expected '$needle' in '$haystack'" >&2
    FAIL=$((FAIL + 1))
  fi
}

write_plist() {
  local path="$1"
  local label="$2"
  local value="$3"
  cat >"$path" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/echo</string>
    <string>${value}</string>
  </array>
</dict>
</plist>
EOF
}

# Mock launchctl backed by files under $MOCK_DIR:
#   $MOCK_DIR/no_gui          - gui/<uid> domain unavailable
#   $MOCK_DIR/loaded/<label>  - service is loaded
#   $MOCK_DIR/fail_bootout    - bootout fails and leaves service loaded
#   $MOCK_DIR/fail_bootstrap  - bootstrap fails once (file removed after)
#   $MOCK_DIR/bootout_timeout - bootout returns 0 but leaves service loaded
#   $MOCK_DIR/swap_on_bootout - path to plist to copy over installed plist during bootout
#   $MOCK_DIR/bootstrap_wrong_label - bootstrap exits 0 without loading expected label
#   $MOCK_DIR/log             - recorded bootout/bootstrap calls
MOCK_LAUNCHCTL="$TMP/mock-launchctl"
cat >"$MOCK_LAUNCHCTL" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
cmd="$1"
shift
case "$cmd" in
  print)
    target="$1"
    if [[ "$target" != */*/* ]]; then
      [[ ! -e "$MOCK_DIR/no_gui" ]]
      exit $?
    fi
    label="${target##*/}"
    [[ -e "$MOCK_DIR/loaded/$label" ]]
    exit $?
    ;;
  bootout)
    target="$1"
    label="${target##*/}"
    echo "bootout $target" >>"$MOCK_DIR/log"
    if [[ -e "$MOCK_DIR/fail_bootout" ]]; then
      echo "Boot-out failed: mock error" >&2
      exit 1
    fi
    if [[ -e "$MOCK_DIR/bootout_timeout" ]]; then
      exit 0
    fi
    rm -f "$MOCK_DIR/loaded/$label"
    if [[ -r "$MOCK_DIR/swap_on_bootout" ]]; then
      cp "$(cat "$MOCK_DIR/swap_on_bootout")" "$MOCK_DIR/swap_target"
    fi
    exit 0
    ;;
  bootstrap)
    domain="$1"
    plist="$2"
    label="$(basename "$plist" .plist)"
    echo "bootstrap $domain $plist" >>"$MOCK_DIR/log"
    if [[ -e "$MOCK_DIR/fail_bootstrap" ]]; then
      rm -f "$MOCK_DIR/fail_bootstrap"
      echo "Bootstrap failed: mock error" >&2
      exit 5
    fi
    if [[ -e "$MOCK_DIR/bootstrap_wrong_label" ]]; then
      : >"$MOCK_DIR/loaded/local.wrong"
      exit 0
    fi
    : >"$MOCK_DIR/loaded/$label"
    exit 0
    ;;
  *)
    echo "unexpected launchctl command: $cmd" >&2
    exit 2
    ;;
esac
EOF
chmod +x "$MOCK_LAUNCHCTL"

setup_case() {
  local name="$1"
  CASE="$TMP/$name"
  MOCK_DIR="$CASE/mock"
  HOME_DIR="$CASE/home"
  STATE_DIR="$CASE/state"
  NEW_GEN="$CASE/new-gen"
  mkdir -p "$MOCK_DIR/loaded" \
    "$HOME_DIR/Library/LaunchAgents" \
    "$NEW_GEN/home-files/Library/LaunchAgents"
  : >"$MOCK_DIR/log"
}

run_script() {
  local extra_env=()
  while (($# > 0)) && [[ "$1" == *=* ]]; do
    extra_env+=("$1")
    shift
  done
  env -u DRY_RUN \
    HOME="$HOME_DIR" \
    MOCK_DIR="$MOCK_DIR" \
    LAUNCHCTL_BIN="$MOCK_LAUNCHCTL" \
    RELOAD_UID=501 \
    LAUNCH_AGENT_STATE_DIR="$STATE_DIR" \
    NEW_GEN_PATH="$NEW_GEN" \
    BOOTOUT_RETRIES=2 \
    ${extra_env[@]+"${extra_env[@]}"} \
    bash "$SCRIPT" "$@"
}

# 1. First run with no state reloads loaded agents once, skips unloaded
#    on-demand agents, and leaves unlisted foreign labels untouched.
#    Second run skips unchanged agents; changing a plist reloads only it.
setup_case mixed
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.a.plist" "local.a" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.a.plist" "$HOME_DIR/Library/LaunchAgents/local.a.plist"
: >"$MOCK_DIR/loaded/local.a"

write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.b.plist" "local.b" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.b.plist" "$HOME_DIR/Library/LaunchAgents/local.b.plist"
: >"$MOCK_DIR/loaded/local.b"

write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.ondemand.plist" "local.ondemand" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.ondemand.plist" "$HOME_DIR/Library/LaunchAgents/local.ondemand.plist"

write_plist "$HOME_DIR/Library/LaunchAgents/local.foreign.plist" "local.foreign" "v1"
: >"$MOCK_DIR/loaded/local.foreign"

out=$(run_script local.a local.b local.ondemand 2>&1)
assert_contains "first run reloaded a" "$out" "reloaded gui/501/local.a"
assert_contains "first run reloaded b" "$out" "reloaded gui/501/local.b"
assert_eq "ondemand stayed unloaded" "$([[ -e "$MOCK_DIR/loaded/local.ondemand" ]] && echo yes || echo no)" "no"
assert_eq "foreign stayed loaded" "$([[ -e "$MOCK_DIR/loaded/local.foreign" ]] && echo yes || echo no)" "yes"

# Unchanged rerun does nothing.
: >"$MOCK_DIR/log"
out=$(run_script local.a local.b local.ondemand 2>&1)
assert_eq "rerun silent" "$out" ""
assert_eq "rerun no calls" "$(cat "$MOCK_DIR/log")" ""

# Change only local.a and local.ondemand; only local.a reloads.
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.a.plist" "local.a" "v2"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.a.plist" "$HOME_DIR/Library/LaunchAgents/local.a.plist"
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.ondemand.plist" "local.ondemand" "v2"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.ondemand.plist" "$HOME_DIR/Library/LaunchAgents/local.ondemand.plist"

: >"$MOCK_DIR/log"
out=$(run_script local.a local.b local.ondemand 2>&1)
assert_eq "changed stdout" "$out" "reloadLaunchAgents: reloaded gui/501/local.a"
want_log=$'bootout gui/501/local.a\nbootstrap gui/501 '"$HOME_DIR/Library/LaunchAgents/local.a.plist"
assert_eq "changed launchctl calls" "$(cat "$MOCK_DIR/log")" "$want_log"
assert_eq "ondemand still unloaded" "$([[ -e "$MOCK_DIR/loaded/local.ondemand" ]] && echo yes || echo no)" "no"

# 2. Failed bootstrap after successful bootout leaves job unloaded; next
#    activation retries bootstrap even though the job is not loaded now.
setup_case fail_bootstrap
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.x.plist" "local.x" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.x.plist" "$HOME_DIR/Library/LaunchAgents/local.x.plist"
: >"$MOCK_DIR/loaded/local.x"
: >"$MOCK_DIR/fail_bootstrap"

err=$(run_script local.x 2>&1)
assert_contains "bootstrap fail logged" "$err" "failed to bootstrap gui/501/local.x"
assert_eq "job unloaded after failed bootstrap" "$([[ -e "$MOCK_DIR/loaded/local.x" ]] && echo yes || echo no)" "no"

# Do NOT mark local.x loaded; retry must still bootstrap it.
: >"$MOCK_DIR/log"
out=$(run_script local.x 2>&1)
assert_contains "retry bootstrapped output" "$out" "reloaded gui/501/local.x"
assert_eq "retry calls" "$(cat "$MOCK_DIR/log")" "bootstrap gui/501 $HOME_DIR/Library/LaunchAgents/local.x.plist"
assert_eq "job loaded after retry" "$([[ -e "$MOCK_DIR/loaded/local.x" ]] && echo yes || echo no)" "yes"

# Subsequent unchanged rerun does nothing.
: >"$MOCK_DIR/log"
out=$(run_script local.x 2>&1)
assert_eq "post-retry rerun silent" "$out" ""
assert_eq "post-retry rerun no calls" "$(cat "$MOCK_DIR/log")" ""

# 3. Failed bootout warns, skips bootstrap, exits 0, and retries next run.
setup_case fail_bootout
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.y.plist" "local.y" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.y.plist" "$HOME_DIR/Library/LaunchAgents/local.y.plist"
: >"$MOCK_DIR/loaded/local.y"
: >"$MOCK_DIR/fail_bootout"

err=$(run_script local.y 2>&1)
assert_contains "bootout fail logged" "$err" "failed to bootout gui/501/local.y"
assert_eq "bootout fail skipped bootstrap" "$(grep -c '^bootstrap ' "$MOCK_DIR/log" || true)" "0"

rm -f "$MOCK_DIR/fail_bootout"
: >"$MOCK_DIR/log"
out=$(run_script local.y 2>&1)
assert_contains "bootout retry reloaded" "$out" "reloaded gui/501/local.y"

# 4. No GUI session warns, exits 0, and retries when GUI session returns.
setup_case no_gui
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.z.plist" "local.z" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.z.plist" "$HOME_DIR/Library/LaunchAgents/local.z.plist"
: >"$MOCK_DIR/loaded/local.z"
: >"$MOCK_DIR/no_gui"

err=$(run_script local.z 2>&1)
assert_contains "no gui warned" "$err" "no GUI session at gui/501"
assert_eq "no gui no calls" "$(cat "$MOCK_DIR/log")" ""
assert_eq "no gui no state" "$([[ -e "$STATE_DIR/local.z.sha256" ]] && echo yes || echo no)" "no"

rm -f "$MOCK_DIR/no_gui"
out=$(run_script local.z 2>&1)
assert_contains "after gui reloaded" "$out" "reloaded gui/501/local.z"

# 5. DRY_RUN prints intent without mutating launchd or state.
setup_case dry_run
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.d.plist" "local.d" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.d.plist" "$HOME_DIR/Library/LaunchAgents/local.d.plist"
: >"$MOCK_DIR/loaded/local.d"

out=$(run_script DRY_RUN=1 local.d 2>&1)
assert_eq "dry run output" "$out" "reloadLaunchAgents: would reload gui/501/local.d"
assert_eq "dry run no calls" "$(cat "$MOCK_DIR/log")" ""
assert_eq "dry run no state" "$([[ -e "$STATE_DIR/local.d.sha256" ]] && echo yes || echo no)" "no"

# 6. First run with matching old_gen and new_gen (no state file yet) still
#    reloads a loaded job once, then skips on the next run.
setup_case first_track_same_gen
OLD_GEN="$CASE/old-gen"
mkdir -p "$OLD_GEN/home-files/Library/LaunchAgents"
write_plist "$OLD_GEN/home-files/Library/LaunchAgents/local.init.plist" "local.init" "v1"
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.init.plist" "local.init" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.init.plist" "$HOME_DIR/Library/LaunchAgents/local.init.plist"
: >"$MOCK_DIR/loaded/local.init"

out=$(run_script OLD_GEN_PATH="$OLD_GEN" local.init 2>&1)
assert_contains "first track reloaded" "$out" "reloaded gui/501/local.init"
assert_eq "first track recorded state" "$([[ -r "$STATE_DIR/local.init.sha256" ]] && echo yes || echo no)" "yes"

: >"$MOCK_DIR/log"
out=$(run_script OLD_GEN_PATH="$OLD_GEN" local.init 2>&1)
assert_eq "first track rerun silent" "$out" ""
assert_eq "first track rerun no calls" "$(cat "$MOCK_DIR/log")" ""

# 7. Installed plist hash mismatch skips bootout and bootstrap.
setup_case hash_mismatch
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.h.plist" "local.h" "new"
write_plist "$HOME_DIR/Library/LaunchAgents/local.h.plist" "local.h" "stale"
: >"$MOCK_DIR/loaded/local.h"

err=$(run_script local.h 2>&1)
assert_contains "hash mismatch warned" "$err" "hash mismatch"
assert_eq "hash mismatch no calls" "$(cat "$MOCK_DIR/log")" ""
assert_eq "hash mismatch still loaded" "$([[ -e "$MOCK_DIR/loaded/local.h" ]] && echo yes || echo no)" "yes"

# 8. Plist Label mismatch skips bootout and bootstrap even when hashes match.
setup_case label_mismatch
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.m.plist" "local.other" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.m.plist" "$HOME_DIR/Library/LaunchAgents/local.m.plist"
: >"$MOCK_DIR/loaded/local.m"

err=$(run_script local.m 2>&1)
assert_contains "label mismatch warned" "$err" "expected Label 'local.m'"
assert_eq "label mismatch no calls" "$(cat "$MOCK_DIR/log")" ""
assert_eq "label mismatch still loaded" "$([[ -e "$MOCK_DIR/loaded/local.m" ]] && echo yes || echo no)" "yes"

# 9. Unwritable state dir blocks bootout so a running agent is left untouched.
setup_case unwritable_state
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.ro.plist" "local.ro" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.ro.plist" "$HOME_DIR/Library/LaunchAgents/local.ro.plist"
: >"$MOCK_DIR/loaded/local.ro"
mkdir -p "$STATE_DIR"
chmod 0555 "$STATE_DIR"

err=$(run_script local.ro 2>&1)
chmod 0755 "$STATE_DIR"
assert_contains "unwritable state warned" "$err" "cannot persist pending marker"
assert_eq "unwritable state no bootout" "$(cat "$MOCK_DIR/log")" ""
assert_eq "unwritable state still loaded" "$([[ -e "$MOCK_DIR/loaded/local.ro" ]] && echo yes || echo no)" "yes"

# 10. Swapping installed plist during bootout is caught before bootstrap and
#     keeps .pending on disk without updating .sha256.
setup_case swap_during_bootout
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.s.plist" "local.s" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.s.plist" "$HOME_DIR/Library/LaunchAgents/local.s.plist"
write_plist "$CASE/evil.plist" "local.other" "evil"
printf '%s\n' "$CASE/evil.plist" >"$MOCK_DIR/swap_on_bootout"
ln -s "$HOME_DIR/Library/LaunchAgents/local.s.plist" "$MOCK_DIR/swap_target"
: >"$MOCK_DIR/loaded/local.s"

err=$(run_script local.s 2>&1)
assert_contains "swap caught before bootstrap" "$err" "hash mismatch"
assert_eq "swap skipped bootstrap" "$(grep -c '^bootstrap ' "$MOCK_DIR/log" || true)" "0"
assert_eq "swap kept pending" "$([[ -e "$STATE_DIR/local.s.pending" ]] && echo yes || echo no)" "yes"
assert_eq "swap did not write sha256" "$([[ -e "$STATE_DIR/local.s.sha256" ]] && echo yes || echo no)" "no"

# 11. If bootstrap exits 0 without loading the expected label, keep .pending
#     and do not record .sha256.
setup_case bootstrap_verify_failed
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.v.plist" "local.v" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.v.plist" "$HOME_DIR/Library/LaunchAgents/local.v.plist"
: >"$MOCK_DIR/loaded/local.v"
: >"$MOCK_DIR/bootstrap_wrong_label"

err=$(run_script local.v 2>&1)
assert_contains "verify failed warned" "$err" "did not load gui/501/local.v"
assert_eq "verify failed kept pending" "$([[ -e "$STATE_DIR/local.v.pending" ]] && echo yes || echo no)" "yes"
assert_eq "verify failed no sha256" "$([[ -e "$STATE_DIR/local.v.sha256" ]] && echo yes || echo no)" "no"

# 12. Failing hash command fails closed (never treats empty hashes as equal).
setup_case fail_hash
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.fh.plist" "local.fh" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.fh.plist" "$HOME_DIR/Library/LaunchAgents/local.fh.plist"
: >"$MOCK_DIR/loaded/local.fh"
FAKE_BIN="$CASE/bin"
mkdir -p "$FAKE_BIN"
cat >"$FAKE_BIN/sha256sum" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
chmod +x "$FAKE_BIN/sha256sum"

err=$(run_script PATH="$FAKE_BIN:$PATH" local.fh 2>&1)
assert_contains "fail hash warned" "$err" "failed to hash"
assert_eq "fail hash no calls" "$(cat "$MOCK_DIR/log")" ""
assert_eq "fail hash no sha256" "$([[ -e "$STATE_DIR/local.fh.sha256" ]] && echo yes || echo no)" "no"

# 13. Bootout polling timeout keeps .pending so a late unload retries bootstrap.
setup_case bootout_timeout
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.t.plist" "local.t" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.t.plist" "$HOME_DIR/Library/LaunchAgents/local.t.plist"
: >"$MOCK_DIR/loaded/local.t"
: >"$MOCK_DIR/bootout_timeout"

err=$(run_script local.t 2>&1)
assert_contains "timeout warned" "$err" "failed to bootout gui/501/local.t"
assert_eq "timeout kept pending" "$([[ -e "$STATE_DIR/local.t.pending" ]] && echo yes || echo no)" "yes"

# Simulate launchd finishing the unload after timeout; next run must bootstrap.
rm -f "$MOCK_DIR/bootout_timeout" "$MOCK_DIR/loaded/local.t"
: >"$MOCK_DIR/log"
out=$(run_script local.t 2>&1)
assert_contains "after timeout bootstrapped" "$out" "reloaded gui/501/local.t"
assert_eq "after timeout calls" "$(cat "$MOCK_DIR/log")" "bootstrap gui/501 $HOME_DIR/Library/LaunchAgents/local.t.plist"

# 14. Restricted PATH matching Home Manager activation (coreutils + bash,
#     no awk or /usr/bin): runs without errors, saves state, skips unchanged
#     agents, and reloads only changed loaded agents.
setup_case restricted_path
RESTRICTED_BIN="$CASE/restricted-bin"
mkdir -p "$RESTRICTED_BIN"
BASH_BIN=$(command -v bash)
# Coreutils binaries used by the script and mock-launchctl (never awk).
for cmd in bash basename cat cp env id mkdir mv rm sha256sum sleep; do
  ln -s "$(command -v "$cmd")" "$RESTRICTED_BIN/$cmd"
done
# macOS uses /usr/libexec/PlistBuddy directly; Linux tests need python3 fallback.
if [[ ! -x /usr/libexec/PlistBuddy ]]; then
  ln -s "$(command -v python3)" "$RESTRICTED_BIN/python3"
fi
assert_eq "restricted path omits awk" "$(PATH="$RESTRICTED_BIN" command -v awk 2>/dev/null || true)" ""

run_restricted() {
  env -i \
    PATH="$RESTRICTED_BIN" \
    HOME="$HOME_DIR" \
    MOCK_DIR="$MOCK_DIR" \
    LAUNCHCTL_BIN="$MOCK_LAUNCHCTL" \
    LAUNCH_AGENT_STATE_DIR="$STATE_DIR" \
    NEW_GEN_PATH="$NEW_GEN" \
    BOOTOUT_RETRIES=2 \
    "$BASH_BIN" "$SCRIPT" "$@"
}

TEST_UID=$(id -u)
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.r1.plist" "local.r1" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.r1.plist" "$HOME_DIR/Library/LaunchAgents/local.r1.plist"
: >"$MOCK_DIR/loaded/local.r1"

write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.r2.plist" "local.r2" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.r2.plist" "$HOME_DIR/Library/LaunchAgents/local.r2.plist"
: >"$MOCK_DIR/loaded/local.r2"

write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.ridle.plist" "local.ridle" "v1"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.ridle.plist" "$HOME_DIR/Library/LaunchAgents/local.ridle.plist"

out=$(run_restricted local.r1 local.r2 local.ridle 2>&1)
assert_contains "restricted first run reloaded r1" "$out" "reloaded gui/${TEST_UID}/local.r1"
assert_contains "restricted first run reloaded r2" "$out" "reloaded gui/${TEST_UID}/local.r2"
assert_eq "restricted saved r1 state" "$([[ -s "$STATE_DIR/local.r1.sha256" ]] && echo yes || echo no)" "yes"
assert_eq "restricted saved r2 state" "$([[ -s "$STATE_DIR/local.r2.sha256" ]] && echo yes || echo no)" "yes"
assert_eq "restricted saved idle state" "$([[ -s "$STATE_DIR/local.ridle.sha256" ]] && echo yes || echo no)" "yes"
assert_eq "restricted idle stayed unloaded" "$([[ -e "$MOCK_DIR/loaded/local.ridle" ]] && echo yes || echo no)" "no"

: >"$MOCK_DIR/log"
out=$(run_restricted local.r1 local.r2 local.ridle 2>&1)
assert_eq "restricted rerun silent" "$out" ""
assert_eq "restricted rerun no calls" "$(cat "$MOCK_DIR/log")" ""

# Change only local.r1; local.r2 must stay untouched.
r2_hash_before=$(<"$STATE_DIR/local.r2.sha256")
write_plist "$NEW_GEN/home-files/Library/LaunchAgents/local.r1.plist" "local.r1" "v2"
cp "$NEW_GEN/home-files/Library/LaunchAgents/local.r1.plist" "$HOME_DIR/Library/LaunchAgents/local.r1.plist"
: >"$MOCK_DIR/log"
out=$(run_restricted local.r1 local.r2 local.ridle 2>&1)
assert_eq "restricted changed stdout" "$out" "reloadLaunchAgents: reloaded gui/${TEST_UID}/local.r1"
want_log=$'bootout gui/'"${TEST_UID}"$'/local.r1\nbootstrap gui/'"${TEST_UID}"$' '"$HOME_DIR/Library/LaunchAgents/local.r1.plist"
assert_eq "restricted changed calls" "$(cat "$MOCK_DIR/log")" "$want_log"
assert_eq "restricted r2 hash unchanged" "$(<"$STATE_DIR/local.r2.sha256")" "$r2_hash_before"

echo "test_reload_launch_agents: ${PASS} passed, ${FAIL} failed"
((FAIL == 0))
