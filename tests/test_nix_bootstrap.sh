#!/bin/bash
set -euo pipefail

# Tests for nix/scripts/dots-bootstrap.sh (`nix run .#bootstrap`) and the
# curl-able nix/bootstrap.sh installer, using stubbed nix/hm tooling.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP="$REPO_ROOT/nix/scripts/dots-bootstrap.sh"
INSTALLER="$REPO_ROOT/nix/bootstrap.sh"

passes=0
failures=0

pass() {
  echo "  PASS: $1"
  passes=$((passes + 1))
}

fail() {
  echo "  FAIL: $1"
  [[ -n ${2:-} ]] && echo "    Output was: $2"
  failures=$((failures + 1))
}

assert_contains() {
  local label="$1" needle="$2" haystack="$3"
  if [[ $haystack == *"$needle"* ]]; then pass "$label"; else fail "$label (missing '$needle')" "$haystack"; fi
}

assert_not_contains() {
  local label="$1" needle="$2" haystack="$3"
  if [[ $haystack != *"$needle"* ]]; then pass "$label"; else fail "$label (unexpected '$needle')" "$haystack"; fi
}

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
stubs="$work/stubs"
mkdir -p "$stubs" "$work/flake"
touch "$work/flake/flake.nix"
calls="$work/calls"

write_stub() {
  local name=$1 body=${2:-}
  cat >"$stubs/$name" <<EOF
#!/bin/bash
printf '%s' "$name" >>"$calls"
for arg in "\$@"; do printf ' %s' "\$arg" >>"$calls"; done
printf ' [HM_FLAKE=%s]\n' "\${HM_FLAKE:-}" >>"$calls"
$body
EOF
  chmod +x "$stubs/$name"
}

cat >"$stubs/uname" <<'EOF'
#!/bin/bash
case "$1" in
-s) echo "${FAKE_UNAME_S:-Linux}" ;;
-m) echo "${FAKE_UNAME_M:-x86_64}" ;;
-n) echo "${FAKE_UNAME_N:-unknown-host}" ;;
*) /usr/bin/env uname "$@" ;;
esac
EOF
chmod +x "$stubs/uname"
write_stub hm-preflight
write_stub hm-switch
write_stub nix
write_stub sudo 'exit 0'

run_app() {
  : >"$calls"
  local home="$work/home-$RANDOM"
  mkdir -p "$home"
  env -i PATH="$stubs:/usr/bin:/bin" HOME="$home" XDG_CONFIG_HOME="$home/.config" \
    DOTS_FLAKE="$work/flake" FAKE_UNAME_S="${FAKE_UNAME_S:-Linux}" \
    FAKE_UNAME_M="${FAKE_UNAME_M:-x86_64}" FAKE_UNAME_N="${FAKE_UNAME_N:-unknown-host}" \
    CHEZMOI_MACHINE="${CHEZMOI_MACHINE:-}" \
    bash -c '
      if [[ -n $CHEZMOI_MACHINE ]]; then
        mkdir -p "$XDG_CONFIG_HOME/chezmoi"
        printf "[data]\n  machine = \"%s\"\n" "$CHEZMOI_MACHINE" >"$XDG_CONFIG_HOME/chezmoi/chezmoi.toml"
      fi
      exec bash "$0" "$@"
    ' "$APP" "$@" </dev/null 2>&1
}

echo "Running nix bootstrap tests..."

echo "Test 1: --help"
out=$(run_app --help) && pass "help exits 0" || fail "help exits 0" "$out"
assert_contains "help shows usage" "usage: nix run .#bootstrap" "$out"

echo "Test 2: chezmoi machine=hetzner maps to aslan dry run"
out=$(CHEZMOI_MACHINE=hetzner run_app) || fail "dry run succeeds" "$out"
log=$(cat "$calls")
assert_contains "detects aslan" "Profile: aslan" "$out"
assert_contains "preflights ervin@aslan with flake" "hm-preflight ervin@aslan [HM_FLAKE=$work/flake]" "$log"
assert_not_contains "dry run does not switch" "hm-switch" "$log"
assert_contains "dry run prints activation hint" "--profile aslan --switch" "$out"
assert_contains "aslan dry run mentions --system" "--profile aslan --system" "$out"

echo "Test 3: Cloudtop hostname detection"
out=$(FAKE_UNAME_N=cloudtop.example.test run_app) || fail "cloudtop dry run" "$out"
assert_contains "detects cloudtop" "hm-preflight ervin@cloudtop" "$(cat "$calls")"

echo "Test 4: Apple Silicon detection builds nix-darwin"
out=$(FAKE_UNAME_S=Darwin FAKE_UNAME_M=arm64 run_app) || fail "macbook dry run" "$out"
log=$(cat "$calls")
assert_contains "preflights macbook HM output" "hm-preflight ervin@macbook-apple-silicon" "$log"
assert_contains "builds darwin system" "nix build --no-link $work/flake#darwinConfigurations.macbook-apple-silicon.system" "$log"

echo "Test 5: Intel Mac and unknown hosts are rejected"
if out=$(FAKE_UNAME_S=Darwin FAKE_UNAME_M=x86_64 run_app); then fail "intel mac rejected" "$out"; else pass "intel mac rejected"; fi
if out=$(run_app); then fail "unknown host rejected" "$out"; else pass "unknown host rejected"; fi
assert_contains "unknown host asks for --profile" "pass --profile" "$out"

echo "Test 6: --switch requires a terminal or --yes"
if out=$(run_app --profile lenovo --switch); then fail "non-tty switch refused" "$out"; else pass "non-tty switch refused"; fi
assert_not_contains "no hm-switch without confirmation" "hm-switch" "$(cat "$calls")"

echo "Test 7: --switch --yes activates Home Manager"
out=$(run_app --profile lenovo --switch --yes) || fail "lenovo switch" "$out"
assert_contains "runs hm-switch for lenovo" "hm-switch ervin@lenovo [HM_FLAKE=$work/flake]" "$(cat "$calls")"

echo "Test 8: --system is Aslan-only and uses pinned System Manager"
if out=$(run_app --profile hp --system --yes); then fail "--system rejected on hp" "$out"; else pass "--system rejected on hp"; fi
out=$(run_app --profile aslan --system --yes) || fail "aslan system switch" "$out"
log=$(cat "$calls")
assert_contains "builds systemConfigs.aslan" "nix build --no-link $work/flake#systemConfigs.aslan" "$log"
assert_contains "switches pinned system-manager" "nix run --inputs-from $work/flake system-manager -- switch --flake $work/flake --sudo" "$log"
assert_not_contains "--system alone skips Home Manager switch" "hm-switch" "$log"

echo "Test 9: MacBook first switch uses pinned darwin-rebuild with explicit nix + flakes, then darwin-switch"
out=$(run_app --profile macbook --switch --yes) || fail "macbook first switch" "$out"
assert_contains "first switch via pinned darwin-rebuild" "sudo $stubs/nix --extra-experimental-features nix-command flakes run --inputs-from $work/flake nix-darwin#darwin-rebuild -- switch --flake $work/flake#macbook-apple-silicon" "$(cat "$calls")"
write_stub darwin-switch
out=$(run_app --profile macbook --switch --yes) || fail "macbook later switch" "$out"
assert_contains "later switch via darwin-switch" "darwin-switch --flake $work/flake#macbook-apple-silicon" "$(cat "$calls")"
rm -f "$stubs/darwin-switch"

echo "Test 10: installer enables flakes without clobbering existing config and handles relative --dir"
inst_home="$work/inst-home"
mkdir -p "$inst_home/.config/nix" "$work/rel-parent/rel-dots"
touch "$work/rel-parent/rel-dots/flake.nix"
printf 'experimental-features = ca-derivations\n' >"$inst_home/.config/nix/nix.conf"
: >"$calls"
out=$(cd "$work/rel-parent" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$inst_home" XDG_CONFIG_HOME="$inst_home/.config" \
  FAKE_UNAME_N=lenovo bash "$INSTALLER" --dir ./rel-dots --switch --profile lenovo 2>&1) ||
  fail "installer handoff" "$out"
log=$(cat "$calls")
assert_not_contains "existing store is not re-initialized" "nix-store --init" "$log"
assert_contains "canonicalizes relative --dir before handoff" "nix run $work/rel-parent/rel-dots#bootstrap -- --switch --profile lenovo" "$log"
assert_contains "preserves existing experimental-features" "experimental-features = ca-derivations" \
  "$(cat "$inst_home/.config/nix/nix.conf" 2>/dev/null)"
assert_contains "appends extra-experimental-features" "extra-experimental-features = nix-command flakes" \
  "$(cat "$inst_home/.config/nix/nix.conf" 2>/dev/null)"

echo "Test 10b: dots-bootstrap works outside checkout via --flake and ~/src/dots fallback"
out_home="$work/outside-home"
mkdir -p "$out_home/src/dots" "$work/empty-cwd"
touch "$out_home/src/dots/flake.nix"
: >"$calls"
out=$(cd "$work/empty-cwd" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$out_home" \
  FAKE_UNAME_N=lenovo bash "$APP" </dev/null 2>&1) || fail "fallback to ~/src/dots" "$out"
assert_contains "falls back to ~/src/dots" "hm-preflight ervin@lenovo [HM_FLAKE=$out_home/src/dots]" "$(cat "$calls")"
assert_contains "hint includes --flake" "--flake $out_home/src/dots --profile lenovo --switch" "$out"

echo "Test 10c: piped stdin (curl | bash) uses ~/src/dots even without a controlling tty"
: >"$calls"
if command -v setsid >/dev/null 2>&1; then
  out=$(cd "$work/empty-cwd" && setsid -w env -i PATH="$stubs:/usr/bin:/bin" HOME="$out_home" \
    FAKE_UNAME_N=lenovo bash <"$INSTALLER" 2>&1) || fail "piped installer" "$out"
else
  out=$(cd "$work/empty-cwd" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$out_home" \
    FAKE_UNAME_N=lenovo bash <"$INSTALLER" 2>&1) || fail "piped installer" "$out"
fi
assert_contains "piped installer hands off to ~/src/dots" "nix run $out_home/src/dots#bootstrap" "$(cat "$calls")"

echo "Test 11: installer refuses system-wide install on Cloudtop"
if PATH="/usr/bin:/bin" command -v nix >/dev/null 2>&1 || [[ -e /nix/var/nix/profiles/default ]]; then
  echo "  SKIP: host already has Nix"
else
  rm -f "$stubs/nix"
  if out=$(env -i PATH="$stubs:/usr/bin:/bin" HOME="$inst_home" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" 2>&1); then
    fail "cloudtop install refused by hostname" "$out"
  else
    pass "cloudtop install refused by hostname"
  fi
  assert_contains "mentions --allow-cloudtop-install" "--allow-cloudtop-install" "$out"
  cloudtop_cfg_home="$work/cloudtop-chezmoi-home"
  mkdir -p "$cloudtop_cfg_home/.config/chezmoi"
  printf '[data]\n  machine = "cloudtop"\n' >"$cloudtop_cfg_home/.config/chezmoi/chezmoi.toml"
  if out=$(env -i PATH="$stubs:/usr/bin:/bin" HOME="$cloudtop_cfg_home" \
    XDG_CONFIG_HOME="$cloudtop_cfg_home/.config" FAKE_UNAME_N=workstation \
    bash "$INSTALLER" 2>&1); then
    fail "cloudtop install refused by chezmoi config" "$out"
  else
    pass "cloudtop install refused by chezmoi config"
  fi
  if out=$(env -i PATH="$stubs:/usr/bin:/bin" HOME="$inst_home" FAKE_UNAME_N=workstation \
    bash "$INSTALLER" --profile cloudtop 2>&1); then
    fail "cloudtop install refused by --profile flag" "$out"
  else
    pass "cloudtop install refused by --profile flag"
  fi
  write_stub nix
fi

echo
echo "Test results: $passes passed, $failures failed"
((failures == 0))
