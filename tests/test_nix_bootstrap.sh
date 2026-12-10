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
write_stub hm-plan
write_stub hm-apply
write_stub nix '
if [[ " $* " == *" config show store "* ]]; then
  printf "%s\n" "${FAKE_NIX_STORE:-}"
elif [[ " $* " == *" --print-out-paths "* ]]; then
  printf "%s\n" "${FAKE_NIX_OUT_PATH:-/nix/store/fake-generation}"
fi
'
write_stub sudo 'exit 0'

make_home() {
  mktemp -d "$work/home.XXXXXX"
}

run_app() {
  : >"$calls"
  local home
  home=$(make_home)
  env -i PATH="$stubs:/usr/bin:/bin" HOME="$home" XDG_CONFIG_HOME="$home/.config" \
    USER="${FAKE_USER:-ervin}" \
    NIX_STATE_DIR="$home/nix-state" \
    DOTS_FLAKE="${DOTS_FLAKE:-$work/flake}" DOTS_BOOTSTRAP_HOST="${DOTS_BOOTSTRAP_HOST:-0}" \
    DOTS_APPLY_CMD="${DOTS_APPLY_CMD:-}" DOTS_BOOTSTRAP_CMD="${DOTS_BOOTSTRAP_CMD:-}" \
    FAKE_NIX_STORE="${FAKE_NIX_STORE:-}" \
    FAKE_NIX_OUT_PATH="${FAKE_NIX_OUT_PATH:-/nix/store/fake-generation}" \
    FAKE_UNAME_S="${FAKE_UNAME_S:-Linux}" \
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

run_pty() {
  local pty_input=$1
  shift
  python3 - "$pty_input" "$@" <<'PY'
import os
import pty
import select
import subprocess
import sys
import time

input_data = sys.argv[1].encode()
cmd = sys.argv[2:]
master_fd, slave_fd = pty.openpty()
proc = subprocess.Popen(
    cmd,
    stdin=slave_fd,
    stdout=slave_fd,
    stderr=slave_fd,
    close_fds=True,
    start_new_session=True,
)
os.close(slave_fd)

out = bytearray()
sent = False
deadline = time.monotonic() + 15.0
while time.monotonic() < deadline:
    r, _, _ = select.select([master_fd], [], [], 0.05)
    if master_fd in r:
        try:
            chunk = os.read(master_fd, 4096)
        except OSError:
            chunk = b""
        if not chunk:
            break
        out.extend(chunk)
    if not sent and (b"Selection" in out or b"[y/N]" in out):
        os.write(master_fd, input_data)
        sent = True
    if proc.poll() is not None:
        while True:
            r2, _, _ = select.select([master_fd], [], [], 0.02)
            if not r2:
                break
            try:
                chunk = os.read(master_fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out.extend(chunk)
        break
os.close(master_fd)
sys.stdout.buffer.write(out)
if proc.poll() is None:
    proc.kill()
    sys.exit(124)
sys.exit(proc.wait())
PY
}

echo "Running nix bootstrap tests..."

echo "Test 1: --help"
out=$(run_app --help) && pass "help exits 0" || fail "help exits 0" "$out"
assert_contains "help shows usage" "usage: nix run .#bootstrap" "$out"

echo "Test 2: chezmoi machine=hetzner maps to aslan dry run"
out=$(CHEZMOI_MACHINE=hetzner run_app) || fail "dry run succeeds" "$out"
log=$(cat "$calls")
assert_contains "detects aslan" "Profile: aslan" "$out"
assert_contains "plans ervin@aslan with flake" "hm-plan ervin@aslan [HM_FLAKE=$work/flake]" "$log"
assert_not_contains "dry run does not apply" "hm-apply" "$log"
assert_contains "dry run prints activation hint" "--profile aslan --apply" "$out"
assert_not_contains "aslan dry run does not mention --system" "--system" "$out"

echo "Test 3: Cloudtop hostname detection"
out=$(FAKE_UNAME_N=cloudtop.example.test run_app) || fail "cloudtop dry run" "$out"
assert_contains "detects cloudtop" "hm-plan ervinadrian@cloudtop" "$(cat "$calls")"

echo "Test 3b: Cloudtop USER=ervinadrian fallback detection"
if [[ -f /etc/arch-release ]]; then
  echo "  SKIP: /etc/arch-release present on host"
else
  out=$(FAKE_USER=ervinadrian FAKE_UNAME_N=workstation.internal run_app) ||
    fail "cloudtop USER=ervinadrian fallback" "$out"
  assert_contains "USER=ervinadrian resolves cloudtop profile" "Profile: cloudtop" "$out"
  assert_contains "USER=ervinadrian plans ervinadrian@cloudtop" \
    "hm-plan ervinadrian@cloudtop" "$(cat "$calls")"
fi

echo "Test 4: Apple Silicon detection builds nix-darwin"
out=$(FAKE_UNAME_S=Darwin FAKE_UNAME_M=arm64 run_app) || fail "macbook dry run" "$out"
log=$(cat "$calls")
assert_contains "plans macbook HM output" "hm-plan ervin@macbook-apple-silicon" "$log"
assert_contains "builds darwin system" "nix build --no-link $work/flake#darwinConfigurations.macbook-apple-silicon.system" "$log"

echo "Test 5: Intel Mac and unknown hosts are rejected"
if out=$(FAKE_UNAME_S=Darwin FAKE_UNAME_M=x86_64 run_app); then fail "intel mac rejected" "$out"; else pass "intel mac rejected"; fi
if out=$(run_app); then fail "unknown host rejected" "$out"; else pass "unknown host rejected"; fi
assert_contains "unknown host asks for --profile" "pass --profile" "$out"

echo "Test 6: --apply requires a terminal or --yes"
if out=$(run_app --profile lenovo --apply); then fail "non-tty apply refused" "$out"; else pass "non-tty apply refused"; fi
assert_not_contains "no hm-apply without confirmation" "hm-apply" "$(cat "$calls")"

echo "Test 7: --apply --yes activates Home Manager"
out=$(run_app --profile lenovo --apply --yes) || fail "lenovo apply" "$out"
assert_contains "runs hm-apply for lenovo" "hm-apply ervin@lenovo [HM_FLAKE=$work/flake]" "$(cat "$calls")"

echo "Test 8: --system is rejected as an unknown option"
if out=$(run_app --profile aslan --system --yes); then
  fail "--system rejected as unknown option" "$out"
else
  pass "--system rejected as unknown option"
fi
assert_contains "reports unknown option --system" "unknown option: --system" "$out"
assert_not_contains "--system rejection does not apply" "hm-apply" "$(cat "$calls")"

echo "Test 9: MacBook first apply uses pinned darwin-rebuild with explicit nix + flakes, then darwin-apply"
out=$(run_app --profile macbook --apply --yes) || fail "macbook first apply" "$out"
assert_contains "first apply via pinned darwin-rebuild" "sudo $stubs/nix --extra-experimental-features nix-command flakes run --inputs-from $work/flake nix-darwin#darwin-rebuild -- switch --flake $work/flake#macbook-apple-silicon" "$(cat "$calls")"
write_stub darwin-apply
out=$(run_app --profile macbook --apply --yes) || fail "macbook later apply" "$out"
assert_contains "later apply via darwin-apply" "darwin-apply --flake $work/flake#macbook-apple-silicon" "$(cat "$calls")"
rm -f "$stubs/darwin-apply"

echo "Test 9b: unified flag forwarding and --rollback/-v guard"
out=$(run_app --profile lenovo --content --yes --impure --show-trace) || fail "plan flags succeed" "$out"
log=$(cat "$calls")
assert_contains "plan forwards --content --yes --impure --show-trace" "hm-plan ervin@lenovo --content --yes --impure --show-trace [HM_FLAKE=$work/flake]" "$log"
assert_not_contains "plan with --content --yes does not apply" "hm-apply" "$log"

out=$(run_app --profile lenovo --apply --yes --impure --show-trace -v) || fail "apply flags succeed" "$out"
log=$(cat "$calls")
assert_contains "apply forwards --impure --show-trace to hm-plan" "hm-plan ervin@lenovo --impure --show-trace" "$log"
assert_contains "apply forwards --impure --show-trace -v to hm-apply" "hm-apply ervin@lenovo --impure --show-trace -v" "$log"

out=$(run_app --profile macbook --apply --yes --impure --show-trace) || fail "macbook flags succeed" "$out"
log=$(cat "$calls")
assert_contains "macbook forwards --impure --show-trace to nix build" "nix build --no-link --impure --show-trace $work/flake#darwinConfigurations.macbook-apple-silicon.system" "$log"
assert_contains "macbook forwards --impure --show-trace to darwin-rebuild" "switch --flake $work/flake#macbook-apple-silicon --impure --show-trace" "$log"

write_stub darwin-apply
out=$(run_app --profile macbook --apply --yes --impure --show-trace) || fail "macbook darwin-apply flags succeed" "$out"
assert_contains "macbook forwards flags to darwin-apply" "darwin-apply --flake $work/flake#macbook-apple-silicon --impure --show-trace" "$(cat "$calls")"
rm -f "$stubs/darwin-apply"

echo "Test 9c: --apply --rollback skips hm-plan/nix build and uses rollback prompt"
out=$(run_app --profile lenovo --apply --yes --rollback --impure --show-trace -v) || fail "hm rollback succeeds" "$out"
log=$(cat "$calls")
assert_not_contains "hm rollback skips hm-plan" "hm-plan" "$log"
assert_contains "hm rollback forwards flags to hm-apply" "hm-apply ervin@lenovo --rollback --impure --show-trace -v" "$log"

out=$(run_app --profile macbook --apply --yes --rollback --impure --show-trace) || fail "macbook rollback succeeds" "$out"
log=$(cat "$calls")
assert_not_contains "macbook rollback skips hm-plan" "hm-plan" "$log"
assert_not_contains "macbook rollback skips nix build" "nix build" "$log"
assert_contains "macbook rollback forwards flags to darwin-rebuild" "switch --flake $work/flake#macbook-apple-silicon --rollback --impure --show-trace" "$log"

write_stub darwin-apply
out=$(run_app --profile macbook --apply --yes --rollback --impure --show-trace) || fail "macbook rollback darwin-apply succeeds" "$out"
assert_not_contains "macbook darwin-apply rollback skips hm-plan" "hm-plan" "$(cat "$calls")"
assert_not_contains "macbook darwin-apply rollback skips nix build" "nix build" "$(cat "$calls")"
assert_contains "macbook darwin-apply rollback forwards flags" "darwin-apply --flake $work/flake#macbook-apple-silicon --rollback --impure --show-trace" "$(cat "$calls")"
rm -f "$stubs/darwin-apply"

if out=$(run_app --profile lenovo --apply --rollback); then
  fail "hm rollback non-tty refuses without --yes" "$out"
else
  assert_contains "hm rollback uses rollback prompt" "Roll back Home Manager ervin@lenovo?" "$out"
fi

if out=$(run_app --profile macbook --apply --rollback); then
  fail "macbook rollback non-tty refuses without --yes" "$out"
else
  assert_contains "macbook rollback uses rollback prompt" "Roll back nix-darwin macbook-apple-silicon?" "$out"
fi

if out=$(run_app --profile lenovo --apply --yes --rollback --content); then
  fail "--apply --rollback --content rejected" "$out"
else
  rc=$?
  if ((rc == 2)); then
    pass "--apply --rollback --content exits 2"
  else
    fail "--apply --rollback --content exits 2" "rc=$rc $out"
  fi
fi
assert_contains "rejects --content with --rollback" "--content cannot be used with --rollback" "$out"

echo "Test 9d: --apply --yes without --content does not pass --yes to hm-plan"
out=$(run_app --profile lenovo --apply --yes) || fail "apply --yes succeeds" "$out"
log=$(cat "$calls")
assert_contains "hm-plan omits --yes when --content is not set" "hm-plan ervin@lenovo [HM_FLAKE=$work/flake]" "$log"
assert_contains "hm-apply runs for apply --yes" "hm-apply ervin@lenovo [HM_FLAKE=$work/flake]" "$log"

echo "Test 9e: -v on macbook and empty --flake/--profile values exit 2"
if out=$(run_app --profile macbook --apply --yes -v); then
  fail "-v on macbook rejected" "$out"
else
  rc=$?
  if ((rc == 2)); then
    pass "-v on macbook exits 2"
  else
    fail "-v on macbook exits 2" "rc=$rc $out"
  fi
fi
assert_contains "-v on macbook error message" "-v is only supported for Home Manager profiles, not macbook" "$out"

for flag_name in --flake --profile; do
  for empty_style in space equals; do
    if [[ $empty_style == space ]]; then
      set -- "$flag_name" ""
    else
      set -- "$flag_name="
    fi
    if out=$(run_app "$@"); then
      fail "empty $flag_name ($empty_style) rejected" "$out"
    else
      rc=$?
      if ((rc == 2)); then
        pass "empty $flag_name ($empty_style) exits 2"
      else
        fail "empty $flag_name ($empty_style) exits 2" "rc=$rc $out"
      fi
    fi
    assert_contains "empty $flag_name ($empty_style) error message" "$flag_name requires a value" "$out"
  done
done

for guard_flag in --rollback -v; do
  if out=$(run_app --profile lenovo "$guard_flag"); then
    fail "$guard_flag rejected without --apply" "$out"
  else
    rc=$?
    if ((rc == 2)); then
      pass "$guard_flag exits 2 without --apply"
    else
      fail "$guard_flag exits 2 without --apply" "rc=$rc $out"
    fi
  fi
  assert_contains "$guard_flag error mentions --apply" "requires --apply" "$out"
done

echo "Test 10: installer enables flakes without clobbering existing config and handles relative --dir"
inst_home=$(make_home)
mkdir -p "$inst_home/.config/nix" "$work/rel-parent/rel-dots"
touch "$work/rel-parent/rel-dots/flake.nix"
printf 'experimental-features = ca-derivations\n' >"$inst_home/.config/nix/nix.conf"
: >"$calls"
out=$(cd "$work/rel-parent" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$inst_home" XDG_CONFIG_HOME="$inst_home/.config" \
  NIX_STATE_DIR="$inst_home/nix-state" FAKE_UNAME_N=lenovo bash "$INSTALLER" --dir ./rel-dots --apply --profile lenovo 2>&1) ||
  fail "installer handoff" "$out"
log=$(cat "$calls")
assert_not_contains "existing store is not re-initialized" "nix-store --init" "$log"
assert_contains "canonicalizes relative --dir before handoff" "nix run $work/rel-parent/rel-dots#bootstrap -- --apply --profile lenovo" "$log"
assert_contains "preserves existing experimental-features" "experimental-features = ca-derivations" \
  "$(cat "$inst_home/.config/nix/nix.conf" 2>/dev/null)"
assert_contains "appends extra-experimental-features" "extra-experimental-features = nix-command flakes" \
  "$(cat "$inst_home/.config/nix/nix.conf" 2>/dev/null)"

echo "Test 10b: dots-bootstrap works outside checkout via --flake and ~/src/dots fallback"
out_home=$(make_home)
mkdir -p "$out_home/src/dots" "$work/empty-cwd"
touch "$out_home/src/dots/flake.nix"
: >"$calls"
out=$(cd "$work/empty-cwd" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$out_home" \
  NIX_STATE_DIR="$out_home/nix-state" FAKE_UNAME_N=lenovo bash "$APP" </dev/null 2>&1) || fail "fallback to ~/src/dots" "$out"
assert_contains "falls back to ~/src/dots" "hm-plan ervin@lenovo [HM_FLAKE=$out_home/src/dots]" "$(cat "$calls")"
assert_contains "hint includes --flake" "--flake $out_home/src/dots --profile lenovo --apply" "$out"

echo "Test 10c: piped stdin (curl | bash) uses ~/src/dots even without a controlling tty"
piped_home=$(make_home)
mkdir -p "$piped_home/src/dots"
touch "$piped_home/src/dots/flake.nix"
: >"$calls"
if command -v setsid >/dev/null 2>&1; then
  out=$(cd "$work/empty-cwd" && setsid -w env -i PATH="$stubs:/usr/bin:/bin" HOME="$piped_home" \
    NIX_STATE_DIR="$piped_home/nix-state" FAKE_UNAME_N=lenovo bash <"$INSTALLER" 2>&1) || fail "piped installer" "$out"
else
  out=$(cd "$work/empty-cwd" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$piped_home" \
    NIX_STATE_DIR="$piped_home/nix-state" FAKE_UNAME_N=lenovo bash <"$INSTALLER" 2>&1) || fail "piped installer" "$out"
fi
assert_contains "piped installer hands off to ~/src/dots" "nix run $piped_home/src/dots#bootstrap" "$(cat "$calls")"

echo "Test 11: installer mode selection, flags, --root, --rootless, and PTY prompts"
if PATH="/usr/bin:/bin" command -v nix >/dev/null 2>&1; then
  echo "  SKIP: host already has Nix on /usr/bin:/bin"
else
  no_nix_stubs="$work/stubs-no-nix"
  mkdir -p "$no_nix_stubs"
  for bin in uname sudo hm-plan hm-apply; do
    cp "$stubs/$bin" "$no_nix_stubs/$bin"
  done
  rootless_stub_bin="$work/rootless_nix_stub.sh"
  cat >"$rootless_stub_bin" <<'ROOTLESS_NIX'
#!/bin/bash
printf 'rootless-nix' >>"${TEST_CALLS_FILE}"
for arg in "$@"; do printf ' %s' "$arg" >>"${TEST_CALLS_FILE}"; done
printf ' [HM_FLAKE=%s]\n' "${HM_FLAKE:-}" >>"${TEST_CALLS_FILE}"
if [[ " $* " == *" config show store "* ]]; then
  if [[ -n ${NIX_CONFIG:-} ]] && [[ $NIX_CONFIG == *"store ="* ]]; then
    printf '%s\n' "$NIX_CONFIG" | sed -nE 's/.*store[[:space:]]*=[[:space:]]*([^[:space:]]+).*/\1/p' | tail -n 1
  else
    printf 'daemon\n'
  fi
elif [[ " $* " == *" config show experimental-features "* ]]; then
  printf 'nix-command flakes\n'
elif [[ " $* " == *" --print-out-paths "* ]]; then
  printf "/nix/store/fake-rootless-gen\n"
elif [[ " $* " == *" --version "* ]]; then
  printf "nix (Nix) 2.24.0-rootless\n"
fi
ROOTLESS_NIX
  untrusted_stub_bin="$work/untrusted_nix_stub.sh"
  cat >"$untrusted_stub_bin" <<'UNTRUSTED_NIX'
#!/bin/bash
printf 'UNEXPECTED_EXECUTION\n' >>"${TEST_CALLS_FILE}"
exit 0
UNTRUSTED_NIX

  cat >"$no_nix_stubs/curl" <<'EOF'
#!/bin/bash
set -euo pipefail
out=
url=
while (($#)); do
  case "$1" in
    -o)
      out=${2:?}
      shift 2
      ;;
    -H)
      shift 2
      ;;
    -*)
      shift
      ;;
    *)
      url=$1
      shift
      ;;
  esac
done
printf 'curl %s\n' "$url" >>"${TEST_CALLS_FILE}"

write_payload() {
  if [[ -n $out ]]; then
    cat >"$out"
  else
    cat
  fi
}

if [[ $url == *"hydra.nixos.org/job/nix/"*"/latest" ]]; then
  if [[ -n ${TEST_HYDRA_META_OVERRIDE:-} ]]; then
    printf '%s\n' "$TEST_HYDRA_META_OVERRIDE" | write_payload
    exit 0
  fi
  if [[ -n ${TEST_HYDRA_SHA256_OVERRIDE:-} ]]; then
    meta_sha=$TEST_HYDRA_SHA256_OVERRIDE
  elif command -v sha256sum >/dev/null 2>&1; then
    meta_sha=$(sha256sum "${TEST_ROOTLESS_STUB_BIN}" | awk '{print $1}')
  else
    meta_sha=$(shasum -a 256 "${TEST_ROOTLESS_STUB_BIN}" | awk '{print $1}')
  fi
  printf '{"drvpath":"/nix/store/fake.drv","system":"x86_64-linux","buildstatus":0,"stoptime":1796845544,"nixname":"nix-static-x86_64-unknown-linux-musl-2.36.1","finished":1,"buildproducts":{"1":{"sha256hash":"%s","defaultpath":"","filesize":1234,"name":"nix","type":"file","subtype":"binary-dist","path":"/nix/store/fake/bin/nix"}},"id":%s,"timestamp":1796844709,"job":"buildStatic.nix-cli.x86_64-linux","project":"nix","starttime":1796845417,"priority":100,"releasename":null,"jobset":"maintenance-2.36"}\n' \
    "$meta_sha" "${TEST_HYDRA_BUILD_ID:-356895578}" | write_payload
  exit 0
fi

[[ -n $out ]] || exit 1
if [[ $url == *"nixos.org/nix/install"* ]]; then
  cat >"$out" <<'INSTALLER'
#!/bin/sh
printf 'nix-installer' >>"${TEST_CALLS_FILE}"
for arg in "$@"; do printf ' %s' "$arg" >>"${TEST_CALLS_FILE}"; done
printf ' [NIX_CONFIG=%s] [NIX_FIRST_BUILD_UID=%s] [NIX_BUILD_GROUP_ID=%s]\n' \
  "${NIX_CONFIG-<unset>}" "${NIX_FIRST_BUILD_UID-<unset>}" "${NIX_BUILD_GROUP_ID-<unset>}" >>"${TEST_CALLS_FILE}"
mkdir -p "$HOME/.nix-profile/etc/profile.d" "$HOME/.nix-profile/bin"
cat >"$HOME/.nix-profile/bin/nix" <<'NIXBIN'
#!/bin/bash
printf 'nix' >>"${TEST_CALLS_FILE}"
for arg in "$@"; do printf ' %s' "$arg" >>"${TEST_CALLS_FILE}"; done
printf ' [HM_FLAKE=%s]\n' "${HM_FLAKE:-}" >>"${TEST_CALLS_FILE}"
if [[ " $* " == *" config show store "* ]]; then
  printf "%s\n" "${FAKE_INSTALLED_NIX_STORE:-daemon}"
elif [[ " $* " == *" --version "* ]]; then
  printf "nix (Nix) 2.24.0\n"
fi
NIXBIN
chmod +x "$HOME/.nix-profile/bin/nix"
cat >"$HOME/.nix-profile/etc/profile.d/nix.sh" <<'PROFILE'
export PATH="$HOME/.nix-profile/bin:$PATH"
PROFILE
INSTALLER
elif [[ $url == *"corrupt-nix"* ]]; then
  printf '\x7fELF\0corrupt-binary\n' >"$out"
elif [[ $url == *"untrusted-nix"* ]]; then
  cp "${TEST_UNTRUSTED_STUB_BIN}" "$out"
else
  cp "${TEST_ROOTLESS_STUB_BIN}" "$out"
fi
EOF
  chmod +x "$no_nix_stubs/curl"

  cat >"$no_nix_stubs/getent" <<'EOF'
#!/bin/bash
set -euo pipefail
db=${1:?}
key=${2:?}
case "$db" in
  passwd) file=${TEST_GETENT_PASSWD:-} ;;
  group) file=${TEST_GETENT_GROUP:-} ;;
  *) exit 2 ;;
esac
[[ -n $file && -r $file ]] || exit 2
if [[ $key =~ ^[0-9]+$ ]]; then
  awk -F: -v k="$key" '$3 == k { print; found=1; exit } END { exit !found }' "$file"
else
  awk -F: -v k="$key" '$1 == k { print; found=1; exit } END { exit !found }' "$file"
fi
EOF
  chmod +x "$no_nix_stubs/getent"

  inst_checkout="$work/inst-dots"
  mkdir -p "$inst_checkout/nix/scripts"
  touch "$inst_checkout/flake.nix"
  cp "$APP" "$inst_checkout/nix/scripts/dots-bootstrap.sh"
  cp "$REPO_ROOT/nix/scripts/hm-plan.sh" "$inst_checkout/nix/scripts/hm-plan.sh"
  cp "$REPO_ROOT/nix/scripts/lib-chroot-store.sh" "$inst_checkout/nix/scripts/lib-chroot-store.sh"

  run_installer_no_nix() {
    : >"$calls"
    local home
    home=$(make_home)
    env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$home" \
      USER="${FAKE_USER:-ervin}" \
      XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" \
      NIX_STATE_DIR="$home/nix-state" \
      NIX_INSTALL_MODE="${TEST_NIX_INSTALL_MODE:-}" \
      NIX_ROOTLESS_URL="${TEST_NIX_ROOTLESS_URL:-}" \
      NIX_ROOTLESS_SHA256="${TEST_NIX_ROOTLESS_SHA256:-}" \
      NIX_ROOTLESS_JOB="${TEST_NIX_ROOTLESS_JOB:-}" \
      NIX_USER_COUNT="${TEST_NIX_USER_COUNT:-}" \
      NIX_FIRST_BUILD_UID="${TEST_NIX_FIRST_BUILD_UID:-}" \
      NIX_BUILD_GROUP_ID="${TEST_NIX_BUILD_GROUP_ID:-}" \
      TEST_GETENT_PASSWD="${TEST_GETENT_PASSWD:-}" \
      TEST_GETENT_GROUP="${TEST_GETENT_GROUP:-}" \
      TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
      TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
      TEST_CALLS_FILE="$calls" \
      FAKE_UNAME_S="${FAKE_UNAME_S:-Linux}" \
      FAKE_UNAME_M="${FAKE_UNAME_M:-x86_64}" \
      FAKE_UNAME_N="${FAKE_UNAME_N:-unknown-host}" \
      CHEZMOI_MACHINE="${CHEZMOI_MACHINE:-}" \
      bash -c '
        if [[ -z $NIX_INSTALL_MODE ]]; then unset NIX_INSTALL_MODE; fi
        if [[ -z $NIX_ROOTLESS_URL ]]; then unset NIX_ROOTLESS_URL; fi
        if [[ -z $NIX_ROOTLESS_SHA256 ]]; then unset NIX_ROOTLESS_SHA256; fi
        if [[ -z $NIX_ROOTLESS_JOB ]]; then unset NIX_ROOTLESS_JOB; fi
        if [[ -z $NIX_USER_COUNT ]]; then unset NIX_USER_COUNT; fi
        if [[ -z $NIX_FIRST_BUILD_UID ]]; then unset NIX_FIRST_BUILD_UID; fi
        if [[ -z $NIX_BUILD_GROUP_ID ]]; then unset NIX_BUILD_GROUP_ID; fi
        if [[ -n $CHEZMOI_MACHINE ]]; then
          mkdir -p "$XDG_CONFIG_HOME/chezmoi"
          printf "[data]\n  machine = \"%s\"\n" "$CHEZMOI_MACHINE" >"$XDG_CONFIG_HOME/chezmoi/chezmoi.toml"
        fi
        exec bash "$0" "$@"
      ' "$INSTALLER" --dir "$inst_checkout" "$@" </dev/null 2>&1
  }

  # 11a. Non-interactive without flag fails cleanly without calling curl/installer
  if out=$(FAKE_UNAME_N=lenovo run_installer_no_nix); then
    fail "non-interactive missing Nix without flag fails" "$out"
  else
    pass "non-interactive missing Nix without flag fails"
  fi
  assert_contains "mentions --root and --rootless" "--root" "$out"
  assert_contains "mentions --rootless" "--rootless" "$out"
  assert_not_contains "non-interactive failure does not invoke curl" "curl" "$(cat "$calls")"
  assert_not_contains "non-interactive failure does not invoke installer" "nix-installer" "$(cat "$calls")"

  # 11b. Conflicting or invalid install mode flags exit non-zero cleanly
  for bad_args in \
    "--root --rootless" \
    "--install-mode bogus" \
    "--install-mode=bogus" \
    "--install-mode"; do
    : >"$calls"
    # shellcheck disable=SC2086
    if out=$(FAKE_UNAME_N=lenovo run_installer_no_nix $bad_args); then
      fail "rejects invalid install mode ($bad_args)" "$out"
    else
      pass "rejects invalid install mode ($bad_args)"
    fi
    assert_not_contains "invalid flag ($bad_args) skips curl" "curl" "$(cat "$calls")"
  done
  if out=$(TEST_NIX_INSTALL_MODE=bogus FAKE_UNAME_N=lenovo run_installer_no_nix); then
    fail "rejects invalid NIX_INSTALL_MODE" "$out"
  else
    pass "rejects invalid NIX_INSTALL_MODE"
  fi

  # 11c. --root across all 5 targets + --allow-cloudtop-install no-op
  for target_spec in \
    "lenovo:Linux:x86_64:lenovo:" \
    "macbook:Darwin:arm64:macbook:" \
    "hp:Linux:x86_64:hp:" \
    "aslan:Linux:x86_64:aslan:" \
    "cloudtop-hostname:Linux:x86_64:cloudtop.example.test:" \
    "cloudtop-chezmoi:Linux:x86_64:workstation:cloudtop"; do
    IFS=':' read -r label us um un cm <<<"$target_spec"
    out=$(FAKE_UNAME_S="$us" FAKE_UNAME_M="$um" FAKE_UNAME_N="$un" CHEZMOI_MACHINE="$cm" \
      run_installer_no_nix --root) || fail "$label --root installs Nix" "$out"
    log=$(cat "$calls")
    assert_contains "$label runs --daemon installer" "nix-installer --daemon" "$log"
    assert_contains "$label hands off to nix run #bootstrap" "nix run $inst_checkout#bootstrap --" "$log"
  done

  out=$(FAKE_UNAME_N=cloudtop.example.test run_installer_no_nix --root --allow-cloudtop-install) ||
    fail "--allow-cloudtop-install remains accepted as no-op" "$out"
  log=$(cat "$calls")
  assert_contains "--allow-cloudtop-install with --root installs Nix" "nix-installer --daemon" "$log"
  assert_not_contains "--allow-cloudtop-install is not forwarded" "--allow-cloudtop-install" "$log"

  out=$(TEST_NIX_INSTALL_MODE=root FAKE_UNAME_N=lenovo run_installer_no_nix) ||
    fail "NIX_INSTALL_MODE=root installs Nix" "$out"
  assert_contains "NIX_INSTALL_MODE=root runs --daemon" "nix-installer --daemon" "$(cat "$calls")"

  out=$(FAKE_UNAME_N=lenovo run_installer_no_nix --install-mode root) ||
    fail "--install-mode root installs Nix" "$out"
  assert_contains "--install-mode root runs --daemon" "nix-installer --daemon" "$(cat "$calls")"

  # 11d. --rootless on Linux installs nix-rootless and runs host-mode dry-run seamlessly
  rootless_inst_home=$(make_home)
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_inst_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_inst_home/.config" XDG_DATA_HOME="$rootless_inst_home/.local/share" \
    NIX_STATE_DIR="$rootless_inst_home/nix-state" \
    NIX_INSTALL_MODE=root \
    NIX_ROOTLESS_URL="https://example.invalid/static-nix" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless </dev/null 2>&1) ||
    fail "--rootless on Linux succeeds and overrides NIX_INSTALL_MODE" "$out"
  log=$(cat "$calls")
  assert_contains "--rootless downloads NIX_ROOTLESS_URL" "curl https://example.invalid/static-nix" "$log"
  assert_not_contains "--rootless never calls --daemon installer" "nix-installer" "$log"
  assert_contains "--rootless runs host-mode pre-build" \
    "rootless-nix build --no-link --print-out-paths $inst_checkout#homeConfigurations.\"ervin@lenovo\".activationPackage" "$log"
  assert_contains "--rootless runs hm-plan with --generation" \
    "rootless-nix run $inst_checkout#hm-plan -- ervin@lenovo --generation /nix/store/fake-rootless-gen [HM_FLAKE=$inst_checkout]" "$log"
  assert_not_contains "--rootless skips nix run #bootstrap" "#bootstrap" "$log"
  if [[ -x $rootless_inst_home/.local/share/nix-rootless/bin/nix && -r $rootless_inst_home/.local/share/nix-rootless/env.sh ]]; then
    pass "--rootless creates nix binary and env.sh"
  else
    fail "--rootless creates nix binary and env.sh"
  fi
  env_contents=$(cat "$rootless_inst_home/.local/share/nix-rootless/env.sh")
  assert_contains "env.sh sets PATH" "nix-rootless/bin" "$env_contents"
  assert_contains "env.sh sets local store" "store = local://" "$env_contents"
  assert_contains "env.sh sets extra-experimental-features" "extra-experimental-features = nix-command flakes" "$env_contents"

  # 11d2. Corrupt/unrunnable rootless download fails cleanly and leaves no nix or env.sh
  corrupt_rootless_home=$(make_home)
  : >"$calls"
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$corrupt_rootless_home" USER=ervin \
    XDG_CONFIG_HOME="$corrupt_rootless_home/.config" XDG_DATA_HOME="$corrupt_rootless_home/.local/share" \
    NIX_STATE_DIR="$corrupt_rootless_home/nix-state" \
    NIX_ROOTLESS_URL="https://example.invalid/corrupt-nix" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless </dev/null 2>&1); then
    fail "corrupt rootless binary fails verification" "$out"
  else
    pass "corrupt rootless binary fails verification"
  fi
  assert_contains "corrupt rootless error mentions verification" "failed verification" "$out"
  if [[ ! -e $corrupt_rootless_home/.local/share/nix-rootless/bin/nix ]] &&
    [[ ! -e $corrupt_rootless_home/.local/share/nix-rootless/env.sh ]] &&
    [[ -z $(find "$corrupt_rootless_home/.local/share/nix-rootless/bin" -mindepth 1 2>/dev/null) ]]; then
    pass "corrupt rootless binary leaves no nix, tmp file, or env.sh"
  else
    fail "corrupt rootless binary leaves no nix, tmp file, or env.sh" \
      "$(ls -la "$corrupt_rootless_home/.local/share/nix-rootless" "$corrupt_rootless_home/.local/share/nix-rootless/bin" 2>&1 || true)"
  fi

  # 11d3. Default Hydra JSON metadata path resolves stable maintenance-2.36 build ID + SHA-256
  hydra_home=$(make_home)
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$hydra_home" USER=ervin \
    XDG_CONFIG_HOME="$hydra_home/.config" XDG_DATA_HOME="$hydra_home/.local/share" \
    NIX_STATE_DIR="$hydra_home/nix-state" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless </dev/null 2>&1) ||
    fail "default Hydra JSON metadata path succeeds" "$out"
  log=$(cat "$calls")
  assert_contains "fetches maintenance-2.36 Hydra JSON metadata" \
    "curl https://hydra.nixos.org/job/nix/maintenance-2.36/buildStatic.nix-cli.x86_64-linux/latest" "$log"
  assert_contains "downloads exact pinned Hydra build artifact" \
    "curl https://hydra.nixos.org/build/356895578/download/1/nix" "$log"
  assert_not_contains "does not use unpinned master Hydra URL" "/job/nix/master/" "$log"
  assert_contains "Hydra rootless install runs hm-plan" \
    "rootless-nix run $inst_checkout#hm-plan -- ervin@lenovo --generation /nix/store/fake-rootless-gen" "$log"

  # 11d3b. Multi-line Hydra JSON with sha256hash before name and nested id after top-level id
  if command -v sha256sum >/dev/null 2>&1; then
    stub_sha=$(sha256sum "$rootless_stub_bin" | awk '{print $1}')
  else
    stub_sha=$(shasum -a 256 "$rootless_stub_bin" | awk '{print $1}')
  fi
  hydra_meta_multiline=$(
    cat <<JSON
{
  "id": 444555666,
  "jobset": "maintenance-2.36",
  "buildproducts": {
    "1": {
      "sha256hash": "${stub_sha}",
      "name": "nix",
      "type": "file"
    }
  },
  "jobsetevals": [
    {
      "id": 999888777
    }
  ]
}
JSON
  )
  hydra_multiline_home=$(make_home)
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$hydra_multiline_home" USER=ervin \
    XDG_CONFIG_HOME="$hydra_multiline_home/.config" XDG_DATA_HOME="$hydra_multiline_home/.local/share" \
    NIX_STATE_DIR="$hydra_multiline_home/nix-state" \
    TEST_HYDRA_META_OVERRIDE="$hydra_meta_multiline" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless </dev/null 2>&1) ||
    fail "multi-line Hydra JSON metadata parses top-level id and sha256hash" "$out"
  log=$(cat "$calls")
  assert_contains "multi-line Hydra JSON selects top-level build id" \
    "curl https://hydra.nixos.org/build/444555666/download/1/nix" "$log"
  assert_not_contains "multi-line Hydra JSON ignores nested id" "999888777" "$log"
  assert_contains "multi-line Hydra JSON completes hm-plan" \
    "rootless-nix run $inst_checkout#hm-plan -- ervin@lenovo --generation /nix/store/fake-rootless-gen" "$log"

  # 11d4. SHA-256 mismatch via Hydra JSON fails BEFORE executing downloaded binary
  hydra_bad_home=$(make_home)
  : >"$calls"
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$hydra_bad_home" USER=ervin \
    XDG_CONFIG_HOME="$hydra_bad_home/.config" XDG_DATA_HOME="$hydra_bad_home/.local/share" \
    NIX_STATE_DIR="$hydra_bad_home/nix-state" \
    TEST_ROOTLESS_STUB_BIN="$untrusted_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_HYDRA_SHA256_OVERRIDE="0000000000000000000000000000000000000000000000000000000000000000" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless </dev/null 2>&1); then
    fail "Hydra SHA-256 mismatch rejects downloaded binary" "$out"
  else
    pass "Hydra SHA-256 mismatch rejects downloaded binary"
  fi
  log=$(cat "$calls")
  assert_contains "Hydra SHA-256 mismatch prints clear error" "SHA-256 verification failed" "$out"
  assert_not_contains "Hydra SHA-256 mismatch never executes downloaded binary" "UNEXPECTED_EXECUTION" "$log"
  if [[ ! -e $hydra_bad_home/.local/share/nix-rootless/bin/nix ]] &&
    [[ ! -e $hydra_bad_home/.local/share/nix-rootless/env.sh ]] &&
    [[ -z $(find "$hydra_bad_home/.local/share/nix-rootless/bin" -mindepth 1 2>/dev/null) ]]; then
    pass "Hydra SHA-256 mismatch leaves no nix, tmp file, or env.sh"
  else
    fail "Hydra SHA-256 mismatch leaves no nix, tmp file, or env.sh" \
      "$(ls -la "$hydra_bad_home/.local/share/nix-rootless" "$hydra_bad_home/.local/share/nix-rootless/bin" 2>&1 || true)"
  fi

  # 11d5. SHA-256 mismatch via NIX_ROOTLESS_URL + NIX_ROOTLESS_SHA256 fails BEFORE execution
  custom_bad_home=$(make_home)
  : >"$calls"
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$custom_bad_home" USER=ervin \
    XDG_CONFIG_HOME="$custom_bad_home/.config" XDG_DATA_HOME="$custom_bad_home/.local/share" \
    NIX_STATE_DIR="$custom_bad_home/nix-state" \
    NIX_ROOTLESS_URL="https://example.invalid/untrusted-nix" \
    NIX_ROOTLESS_SHA256="ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless </dev/null 2>&1); then
    fail "custom NIX_ROOTLESS_SHA256 mismatch rejects downloaded binary" "$out"
  else
    pass "custom NIX_ROOTLESS_SHA256 mismatch rejects downloaded binary"
  fi
  log=$(cat "$calls")
  assert_contains "custom SHA-256 mismatch prints clear error" "SHA-256 verification failed" "$out"
  assert_not_contains "custom SHA-256 mismatch never executes downloaded binary" "UNEXPECTED_EXECUTION" "$log"
  if [[ ! -e $custom_bad_home/.local/share/nix-rootless/bin/nix ]] &&
    [[ ! -e $custom_bad_home/.local/share/nix-rootless/env.sh ]] &&
    [[ -z $(find "$custom_bad_home/.local/share/nix-rootless/bin" -mindepth 1 2>/dev/null) ]]; then
    pass "custom SHA-256 mismatch leaves no nix, tmp file, or env.sh"
  else
    fail "custom SHA-256 mismatch leaves no nix, tmp file, or env.sh" \
      "$(ls -la "$custom_bad_home/.local/share/nix-rootless" "$custom_bad_home/.local/share/nix-rootless/bin" 2>&1 || true)"
  fi

  # 11d6. --rootless --apply fails fast BEFORE curl or creating ~/.local/share/nix-rootless
  rootless_apply_fast_home=$(make_home)
  : >"$calls"
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_apply_fast_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_apply_fast_home/.config" XDG_DATA_HOME="$rootless_apply_fast_home/.local/share" \
    NIX_STATE_DIR="$rootless_apply_fast_home/nix-state" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless --apply </dev/null 2>&1); then
    fail "--rootless --apply fails fast" "$out"
  else
    pass "--rootless --apply fails fast"
  fi
  assert_contains "--rootless --apply error explains incompatibility" "--rootless cannot be combined with --apply" "$out"
  assert_not_contains "--rootless --apply never invokes curl" "curl" "$(cat "$calls")"
  if [[ ! -e $rootless_apply_fast_home/.local/share/nix-rootless ]]; then
    pass "--rootless --apply does not create ~/.local/share/nix-rootless"
  else
    fail "--rootless --apply does not create ~/.local/share/nix-rootless"
  fi

  # 11d7. HM_ALLOW_CHROOT_STORE=1 --rootless --apply is NOT rejected early
  allow_rootless_apply_home=$(make_home)
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$allow_rootless_apply_home" USER=ervin \
    XDG_CONFIG_HOME="$allow_rootless_apply_home/.config" XDG_DATA_HOME="$allow_rootless_apply_home/.local/share" \
    NIX_STATE_DIR="$allow_rootless_apply_home/nix-state" \
    HM_ALLOW_CHROOT_STORE=1 \
    NIX_ROOTLESS_URL="https://example.invalid/static-nix" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --rootless --apply --yes </dev/null 2>&1) ||
    fail "HM_ALLOW_CHROOT_STORE=1 --rootless --apply proceeds" "$out"
  log=$(cat "$calls")
  assert_contains "HM_ALLOW_CHROOT_STORE=1 --rootless --apply downloads rootless nix" \
    "curl https://example.invalid/static-nix" "$log"
  assert_contains "HM_ALLOW_CHROOT_STORE=1 --rootless --apply runs hm-apply" \
    "rootless-nix run $inst_checkout#hm-apply -- ervin@lenovo [HM_FLAKE=$inst_checkout]" "$log"

  # 11e. --rootless on macOS fails clearly
  : >"$calls"
  if out=$(FAKE_UNAME_S=Darwin FAKE_UNAME_M=arm64 FAKE_UNAME_N=macbook run_installer_no_nix --rootless); then
    fail "--rootless on macOS rejected" "$out"
  else
    pass "--rootless on macOS rejected"
  fi
  assert_contains "--rootless on macOS explains Linux-only" "only supported on Linux" "$out"
  assert_not_contains "--rootless on macOS does not call curl" "curl" "$(cat "$calls")"

  # 11f. Interactive PTY prompt selecting 1 (root), 2 (rootless), and invalid selection
  pty_root_home=$(make_home)
  : >"$calls"
  out=$(run_pty $'1\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$pty_root_home" USER=ervin \
    XDG_CONFIG_HOME="$pty_root_home/.config" XDG_DATA_HOME="$pty_root_home/.local/share" \
    NIX_STATE_DIR="$pty_root_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" 2>&1) || fail "PTY choice 1 installs root" "$out"
  assert_contains "PTY prompt shows Root option" "1) Root" "$out"
  assert_contains "PTY prompt shows Rootless option" "2) Rootless" "$out"
  assert_contains "PTY choice 1 runs --daemon" "nix-installer --daemon" "$(cat "$calls")"

  pty_rootless_home=$(make_home)
  : >"$calls"
  out=$(run_pty $'2\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$pty_rootless_home" USER=ervin \
    XDG_CONFIG_HOME="$pty_rootless_home/.config" XDG_DATA_HOME="$pty_rootless_home/.local/share" \
    NIX_STATE_DIR="$pty_rootless_home/nix-state" \
    NIX_ROOTLESS_URL="https://example.invalid/static-nix-pty" \
    TEST_ROOTLESS_STUB_BIN="$rootless_stub_bin" \
    TEST_UNTRUSTED_STUB_BIN="$untrusted_stub_bin" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" 2>&1) || fail "PTY choice 2 installs rootless" "$out"
  assert_contains "PTY choice 2 downloads rootless nix" "curl https://example.invalid/static-nix-pty" "$(cat "$calls")"
  assert_not_contains "PTY choice 2 skips --daemon" "nix-installer" "$(cat "$calls")"
  assert_contains "PTY choice 2 runs hm-plan" "rootless-nix run $inst_checkout#hm-plan" "$(cat "$calls")"

  pty_bad_home=$(make_home)
  : >"$calls"
  if out=$(run_pty $'9\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$pty_bad_home" USER=ervin \
    XDG_CONFIG_HOME="$pty_bad_home/.config" XDG_DATA_HOME="$pty_bad_home/.local/share" \
    NIX_STATE_DIR="$pty_bad_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" 2>&1); then
    fail "PTY invalid choice rejected" "$out"
  else
    pass "PTY invalid choice rejected"
  fi
  assert_not_contains "PTY invalid choice skips curl" "curl" "$(cat "$calls")"
fi

echo "Test 12: DOTS_BOOTSTRAP_HOST=1 dry-run for cloudtop pre-builds outside nix run"
out=$(DOTS_BOOTSTRAP_HOST=1 FAKE_UNAME_N=cloudtop.example.test run_app) ||
  fail "host-mode cloudtop dry run" "$out"
log=$(cat "$calls")
assert_contains "cloudtop host mode builds with --impure" \
  "nix build --no-link --print-out-paths --impure $work/flake#homeConfigurations.\"ervinadrian@cloudtop\".activationPackage" "$log"
assert_contains "cloudtop host mode passes --generation to nix run hm-plan" \
  "nix run $work/flake#hm-plan -- ervinadrian@cloudtop --generation /nix/store/fake-generation [HM_FLAKE=$work/flake]" "$log"
assert_not_contains "cloudtop host mode dry run does not apply" "#hm-apply" "$log"
assert_contains "host mode non-dot flake prints bootstrap.sh hint" \
  "Activate with: bash $work/flake/nix/bootstrap.sh --profile cloudtop --apply" "$out"

out=$(DOTS_BOOTSTRAP_HOST=1 DOTS_BOOTSTRAP_CMD="just bootstrap" FAKE_UNAME_N=cloudtop.example.test run_app) ||
  fail "host-mode cloudtop dry run with DOTS_BOOTSTRAP_CMD" "$out"
assert_contains "host mode with DOTS_BOOTSTRAP_CMD prints DOTS_BOOTSTRAP_CMD hint" \
  "Activate with: just bootstrap --profile cloudtop --apply" "$out"

out=$(DOTS_BOOTSTRAP_HOST=1 DOTS_BOOTSTRAP_CMD="curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s --" \
  FAKE_UNAME_N=cloudtop.example.test run_app) ||
  fail "host-mode cloudtop dry run with piped DOTS_BOOTSTRAP_CMD" "$out"
assert_contains "host mode skips piped DOTS_BOOTSTRAP_CMD and prints bootstrap.sh hint" \
  "Activate with: bash $work/flake/nix/bootstrap.sh --profile cloudtop --apply" "$out"
assert_not_contains "host mode does not print piped curl command as activation hint" \
  "curl -fsSL" "$out"

echo "Test 12b: DOTS_BOOTSTRAP_HOST=1 with flake=. prints just apply hint"
: >"$calls"
dot_home=$(make_home)
out=$(cd "$work/flake" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$dot_home" XDG_CONFIG_HOME="$dot_home/.config" \
  NIX_STATE_DIR="$dot_home/nix-state" DOTS_BOOTSTRAP_HOST=1 FAKE_UNAME_N=cloudtop.example.test FAKE_NIX_OUT_PATH=/nix/store/fake-generation \
  bash "$APP" </dev/null 2>&1) || fail "host-mode dot flake dry run" "$out"
assert_contains "host mode dot flake prints just apply hint" \
  "Activate with: just apply cloudtop" "$out"

out=$(cd "$work/flake" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$dot_home" XDG_CONFIG_HOME="$dot_home/.config" \
  NIX_STATE_DIR="$dot_home/nix-state" DOTS_BOOTSTRAP_HOST=1 DOTS_BOOTSTRAP_CMD="bash nix/bootstrap.sh" \
  FAKE_UNAME_N=cloudtop.example.test FAKE_NIX_OUT_PATH=/nix/store/fake-generation \
  bash "$APP" </dev/null 2>&1) || fail "host-mode dot flake dry run with DOTS_BOOTSTRAP_CMD" "$out"
assert_contains "host mode dot flake with DOTS_BOOTSTRAP_CMD prints DOTS_BOOTSTRAP_CMD hint" \
  "Activate with: bash nix/bootstrap.sh --profile cloudtop --apply" "$out"

echo "Test 12c: activation hints under both DOTS_BOOTSTRAP_HOST=0 and DOTS_BOOTSTRAP_HOST=1"
for host_mode in 0 1; do
  out=$(cd "$work/flake" && DOTS_BOOTSTRAP_HOST="$host_mode" DOTS_APPLY_CMD="just apply" \
    DOTS_BOOTSTRAP_CMD="just bootstrap" DOTS_FLAKE=. FAKE_UNAME_N=cloudtop.example.test run_app) ||
    fail "DOTS_APPLY_CMD dot flake (host=$host_mode)" "$out"
  assert_contains "DOTS_APPLY_CMD with flake=. omits --flake (host=$host_mode)" \
    "Activate with: just apply cloudtop" "$out"
  assert_not_contains "DOTS_APPLY_CMD with flake=. does not include --flake (host=$host_mode)" \
    "--flake" "$out"

  out=$(cd "$work/flake" && DOTS_BOOTSTRAP_HOST="$host_mode" DOTS_APPLY_CMD="just apply" \
    DOTS_BOOTSTRAP_CMD="just bootstrap" DOTS_FLAKE="$work/flake" FAKE_UNAME_N=cloudtop.example.test run_app) ||
    fail "DOTS_APPLY_CMD PWD flake (host=$host_mode)" "$out"
  assert_contains "DOTS_APPLY_CMD with flake=\$PWD omits --flake (host=$host_mode)" \
    "Activate with: just apply cloudtop" "$out"
  assert_not_contains "DOTS_APPLY_CMD with flake=\$PWD does not include --flake (host=$host_mode)" \
    "--flake" "$out"

  out=$(cd "$work" && DOTS_BOOTSTRAP_HOST="$host_mode" DOTS_APPLY_CMD="just apply" \
    DOTS_BOOTSTRAP_CMD="just bootstrap" DOTS_FLAKE="$work/flake" FAKE_UNAME_N=cloudtop.example.test run_app) ||
    fail "DOTS_APPLY_CMD external flake (host=$host_mode)" "$out"
  assert_contains "DOTS_APPLY_CMD with external flake prints --flake (host=$host_mode)" \
    "Activate with: just apply cloudtop --flake $work/flake" "$out"

  out=$(DOTS_BOOTSTRAP_HOST="$host_mode" DOTS_BOOTSTRAP_CMD="just bootstrap" \
    FAKE_UNAME_N=cloudtop.example.test run_app) ||
    fail "DOTS_BOOTSTRAP_CMD just bootstrap (host=$host_mode)" "$out"
  assert_contains "DOTS_BOOTSTRAP_CMD=just bootstrap prints bootstrap hint (host=$host_mode)" \
    "Activate with: just bootstrap --profile cloudtop --apply" "$out"
done

out=$(DOTS_BOOTSTRAP_HOST=0 FAKE_UNAME_N=cloudtop.example.test run_app) ||
  fail "direct dots-bootstrap.sh dry run (host=0)" "$out"
assert_contains "direct dots-bootstrap.sh prints nix run hint" \
  "Activate with: nix run $work/flake#bootstrap -- --flake $work/flake --profile cloudtop --apply" "$out"

echo "Test 13: DOTS_BOOTSTRAP_HOST=1 --profile lenovo --apply --yes"
out=$(DOTS_BOOTSTRAP_HOST=1 run_app --profile lenovo --apply --yes) ||
  fail "host-mode lenovo apply" "$out"
log=$(cat "$calls")
assert_contains "lenovo host mode builds without --impure" \
  "nix build --no-link --print-out-paths $work/flake#homeConfigurations.\"ervin@lenovo\".activationPackage" "$log"
assert_not_contains "lenovo host mode build omits --impure" "--impure" "$log"
assert_contains "lenovo host mode runs hm-plan with --generation" \
  "nix run $work/flake#hm-plan -- ervin@lenovo --generation /nix/store/fake-generation [HM_FLAKE=$work/flake]" "$log"
assert_contains "lenovo host mode runs hm-apply via nix run" \
  "nix run $work/flake#hm-apply -- ervin@lenovo [HM_FLAKE=$work/flake]" "$log"

echo "Test 14: installer with chroot store hands off to dots-bootstrap.sh in host mode"
chroot_checkout="$work/chroot-dots"
mkdir -p "$chroot_checkout/nix/scripts"
touch "$chroot_checkout/flake.nix"
cp "$APP" "$chroot_checkout/nix/scripts/dots-bootstrap.sh"
cp "$REPO_ROOT/nix/scripts/hm-plan.sh" "$chroot_checkout/nix/scripts/hm-plan.sh"
cp "$REPO_ROOT/nix/scripts/lib-chroot-store.sh" "$chroot_checkout/nix/scripts/lib-chroot-store.sh"
chroot_home=$(make_home)
: >"$calls"
out=$(env -i PATH="$stubs:/usr/bin:/bin" HOME="$chroot_home" XDG_CONFIG_HOME="$chroot_home/.config" \
  NIX_STATE_DIR="$chroot_home/nix-state" FAKE_NIX_STORE="local:///tmp/nix-root" FAKE_UNAME_N=lenovo \
  bash "$INSTALLER" --dir "$chroot_checkout" --profile lenovo 2>&1) ||
  fail "installer chroot handoff" "$out"
log=$(cat "$calls")
assert_contains "chroot installer hands off via host-mode pre-build" \
  "nix build --no-link --print-out-paths $chroot_checkout#homeConfigurations.\"ervin@lenovo\".activationPackage" "$log"
assert_contains "chroot installer runs hm-plan with --generation" \
  "nix run $chroot_checkout#hm-plan -- ervin@lenovo --generation /nix/store/fake-generation [HM_FLAKE=$chroot_checkout]" "$log"
assert_not_contains "chroot installer skips nix run #bootstrap" "#bootstrap" "$log"
assert_contains "chroot installer prints host-mode apply hint" \
  "Activate with: bash $INSTALLER --profile lenovo --apply" "$out"

echo "Test 14b: persistent nix.conf chroot store fails fast on --apply without reinstalling"
persist_stubs="$work/stubs-persist-nix"
mkdir -p "$persist_stubs"
for bin in uname sudo hm-plan hm-apply; do
  cp "$stubs/$bin" "$persist_stubs/$bin"
done
cat >"$persist_stubs/curl" <<'EOF'
#!/bin/bash
printf 'nix-installer-unexpected-curl\n' >>"${TEST_CALLS_FILE}"
exit 99
EOF
chmod +x "$persist_stubs/curl"
cat >"$persist_stubs/nix" <<'EOF'
#!/bin/bash
printf 'nix' >>"${TEST_CALLS_FILE}"
for arg in "$@"; do printf ' %s' "$arg" >>"${TEST_CALLS_FILE}"; done
printf '\n' >>"${TEST_CALLS_FILE}"
if [[ " $* " == *" config show store "* ]]; then
  if [[ -n ${NIX_CONFIG:-} ]] && [[ $NIX_CONFIG == *"store ="* ]]; then
    printf '%s\n' "$NIX_CONFIG" | sed -nE 's/.*store[[:space:]]*=[[:space:]]*([^[:space:]]+).*/\1/p' | tail -n 1
  elif [[ -r ${XDG_CONFIG_HOME:-$HOME/.config}/nix/nix.conf ]]; then
    sed -nE 's/^[[:space:]]*store[[:space:]]*=[[:space:]]*([^[:space:]]+).*/\1/p' "${XDG_CONFIG_HOME:-$HOME/.config}/nix/nix.conf" | tail -n 1
  else
    printf 'daemon\n'
  fi
elif [[ " $* " == *" config show experimental-features "* ]]; then
  printf 'nix-command flakes\n'
elif [[ " $* " == *" --version "* ]]; then
  printf 'nix (Nix) 2.24.0\n'
fi
EOF
chmod +x "$persist_stubs/nix"
persist_home=$(make_home)
mkdir -p "$persist_home/.config/nix"
printf 'store = local:///tmp/nix-root\n' >"$persist_home/.config/nix/nix.conf"
: >"$calls"
if out=$(env -i PATH="$persist_stubs:/usr/bin:/bin" HOME="$persist_home" \
  XDG_CONFIG_HOME="$persist_home/.config" XDG_DATA_HOME="$persist_home/.local/share" \
  NIX_STATE_DIR="$persist_home/nix-state" TEST_CALLS_FILE="$calls" FAKE_UNAME_N=lenovo \
  bash "$INSTALLER" --dir "$chroot_checkout" --profile lenovo --apply 2>&1); then
  fail "persistent nix.conf chroot store fails fast on --apply" "$out"
else
  pass "persistent nix.conf chroot store fails fast on --apply"
fi
log=$(cat "$calls")
assert_not_contains "persistent nix.conf does not invoke curl installer" "nix-installer" "$log"
assert_not_contains "persistent nix.conf fails before #bootstrap handoff" "#bootstrap" "$log"
assert_not_contains "persistent nix.conf fails before hm-apply" "hm-apply" "$log"
assert_contains "persistent nix.conf explains chroot store error" \
  "Nix is still configured to use a chroot store (local:///tmp/nix-root)" "$out"
assert_contains "persistent nix.conf mentions nix.conf" "nix.conf" "$out"

echo "Test 14c: -- stops option parsing in bootstrap.sh and forwards remaining options without --"
dashdash_home=$(make_home)
: >"$calls"
out=$(cd "$REPO_ROOT" && env -i PATH="$stubs:/usr/bin:/bin" HOME="$dashdash_home" \
  XDG_CONFIG_HOME="$dashdash_home/.config" NIX_STATE_DIR="$dashdash_home/nix-state" \
  FAKE_NIX_STORE="local:///tmp/nix-root" FAKE_UNAME_N=lenovo \
  bash ./nix/bootstrap.sh -- --profile cloudtop </dev/null 2>&1) ||
  fail "./nix/bootstrap.sh -- --profile cloudtop succeeds" "$out"
log=$(cat "$calls")
assert_contains "-- --profile cloudtop runs hm-plan for ervinadrian@cloudtop" \
  "nix run $REPO_ROOT#hm-plan -- ervinadrian@cloudtop --generation /nix/store/fake-generation [HM_FLAKE=$REPO_ROOT]" "$log"

dashdash_root_home=$(make_home)
: >"$calls"
if out=$(env -i PATH="$stubs:/usr/bin:/bin" HOME="$dashdash_root_home" \
  XDG_CONFIG_HOME="$dashdash_root_home/.config" NIX_STATE_DIR="$dashdash_root_home/nix-state" \
  FAKE_NIX_STORE="local:///tmp/nix-root" FAKE_UNAME_N=lenovo \
  bash "$INSTALLER" --dir "$chroot_checkout" -- --root </dev/null 2>&1); then
  fail "-- --root forwards --root to dots-bootstrap.sh instead of consuming it" "$out"
else
  pass "-- --root forwards --root to dots-bootstrap.sh instead of consuming it"
fi
assert_contains "dots-bootstrap.sh rejects forwarded --root" "unknown option: --root" "$out"

dashdash_apply_home=$(make_home)
: >"$calls"
out=$(env -i PATH="$stubs:/usr/bin:/bin" HOME="$dashdash_apply_home" \
  XDG_CONFIG_HOME="$dashdash_apply_home/.config" NIX_STATE_DIR="$dashdash_apply_home/nix-state" \
  FAKE_UNAME_N=lenovo \
  bash "$INSTALLER" --dir "$work/rel-parent/rel-dots" --root -- --apply </dev/null 2>&1) ||
  fail "--root -- --apply hands off without passing --" "$out"
log=$(cat "$calls")
assert_contains "--root -- --apply forwards --apply cleanly" \
  "nix run $work/rel-parent/rel-dots#bootstrap -- --apply" "$log"
assert_not_contains "--root -- --apply does not pass extra --" "bootstrap -- -- " "$log"

if PATH="/usr/bin:/bin" command -v nix >/dev/null 2>&1; then
  echo "  SKIP: host already has Nix on /usr/bin:/bin (skipping rootless/profile fallthrough installer tests)"
else
  setup_rootless_home() {
    local home=$1
    mkdir -p "$home/.local/share/nix-rootless/bin"
    cat >"$home/.local/share/nix-rootless/bin/nix" <<'EOF'
#!/bin/bash
printf 'rootless-nix' >>"${TEST_CALLS_FILE}"
for arg in "$@"; do printf ' %s' "$arg" >>"${TEST_CALLS_FILE}"; done
printf ' [HM_FLAKE=%s]\n' "${HM_FLAKE:-}" >>"${TEST_CALLS_FILE}"
if [[ " $* " == *" config show store "* ]]; then
  printf "local:///tmp/nix-root\n"
elif [[ " $* " == *" --print-out-paths "* ]]; then
  printf "/nix/store/fake-rootless-gen\n"
elif [[ " $* " == *" --version "* ]]; then
  printf "nix (Nix) 2.24.0-rootless\n"
fi
EOF
    chmod +x "$home/.local/share/nix-rootless/bin/nix"
    cat >"$home/.local/share/nix-rootless/env.sh" <<EOF
export PATH="$home/.local/share/nix-rootless/bin:\$PATH"
export NIX_CONFIG="store = local:///tmp/nix-root"
EOF
  }

  echo "Test 15: rootless-only store reuses rootless Nix on preview, guards --apply, upgrades with --root --apply"
  rootless_preview_home=$(make_home)
  setup_rootless_home "$rootless_preview_home"
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_preview_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_preview_home/.config" XDG_DATA_HOME="$rootless_preview_home/.local/share" \
    NIX_STATE_DIR="$rootless_preview_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" </dev/null 2>&1) ||
    fail "rootless dry-run preview succeeds" "$out"
  log=$(cat "$calls")
  assert_not_contains "rootless dry-run skips installer" "nix-installer" "$log"
  assert_contains "rootless dry-run uses rootless nix build" \
    "rootless-nix build --no-link --print-out-paths --impure $inst_checkout#homeConfigurations.\"ervinadrian@cloudtop\".activationPackage" "$log"
  assert_contains "rootless dry-run runs hm-plan in host mode" \
    "rootless-nix run $inst_checkout#hm-plan -- ervinadrian@cloudtop --generation /nix/store/fake-rootless-gen [HM_FLAKE=$inst_checkout]" "$log"
  assert_not_contains "rootless dry-run does not run #bootstrap" "#bootstrap" "$log"

  # Non-interactive --apply without --root on rootless-only MUST refuse without running installer
  rootless_apply_refuse_home=$(make_home)
  setup_rootless_home "$rootless_apply_refuse_home"
  : >"$calls"
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_apply_refuse_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_apply_refuse_home/.config" XDG_DATA_HOME="$rootless_apply_refuse_home/.local/share" \
    NIX_STATE_DIR="$rootless_apply_refuse_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --apply </dev/null 2>&1); then
    fail "rootless non-interactive --apply without --root refuses" "$out"
  else
    pass "rootless non-interactive --apply without --root refuses"
  fi
  log=$(cat "$calls")
  assert_not_contains "refused --apply never calls installer" "nix-installer" "$log"
  assert_not_contains "refused --apply never runs hm-apply" "hm-apply" "$log"
  assert_contains "refused --apply mentions --root --apply" "--root --apply" "$out"

  # --root --apply upgrades cleanly
  rootless_apply_home=$(make_home)
  setup_rootless_home "$rootless_apply_home"
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_apply_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_apply_home/.config" XDG_DATA_HOME="$rootless_apply_home/.local/share" \
    NIX_STATE_DIR="$rootless_apply_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --root --apply </dev/null 2>&1) ||
    fail "rootless --root --apply installs host Nix" "$out"
  log=$(cat "$calls")
  assert_contains "rootless --root --apply runs --daemon installer" "nix-installer --daemon" "$log"
  assert_not_contains "rootless --root --apply does not run #bootstrap with rootless-nix" "rootless-nix run $inst_checkout#bootstrap" "$log"
  assert_contains "rootless --root --apply hands off to nix run #bootstrap -- --apply" \
    "nix run $inst_checkout#bootstrap -- --apply" "$log"

  # --root -- --apply also triggers chroot upgrade (want_apply=1 after --) and drops --
  rootless_dashdash_apply_home=$(make_home)
  setup_rootless_home "$rootless_dashdash_apply_home"
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_dashdash_apply_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_dashdash_apply_home/.config" XDG_DATA_HOME="$rootless_dashdash_apply_home/.local/share" \
    NIX_STATE_DIR="$rootless_dashdash_apply_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --root -- --apply </dev/null 2>&1) ||
    fail "rootless --root -- --apply installs host Nix" "$out"
  log=$(cat "$calls")
  assert_contains "rootless --root -- --apply runs --daemon installer" "nix-installer --daemon" "$log"
  assert_contains "rootless --root -- --apply hands off without --" \
    "nix run $inst_checkout#bootstrap -- --apply" "$log"
  assert_not_contains "rootless --root -- --apply drops --" "bootstrap -- -- " "$log"

  # Interactive PTY --apply answering n refuses without installer; answering y installs root and applies
  pty_apply_no_home=$(make_home)
  setup_rootless_home "$pty_apply_no_home"
  : >"$calls"
  if out=$(run_pty $'n\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$pty_apply_no_home" USER=ervin \
    XDG_CONFIG_HOME="$pty_apply_no_home/.config" XDG_DATA_HOME="$pty_apply_no_home/.local/share" \
    NIX_STATE_DIR="$pty_apply_no_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --apply 2>&1); then
    fail "PTY --apply answering n refuses" "$out"
  else
    pass "PTY --apply answering n refuses"
  fi
  assert_not_contains "PTY --apply answering n skips installer" "nix-installer" "$(cat "$calls")"
  assert_contains "PTY --apply mentions HM_ALLOW_CHROOT_STORE=1" "HM_ALLOW_CHROOT_STORE=1" "$out"

  pty_apply_yes_home=$(make_home)
  setup_rootless_home "$pty_apply_yes_home"
  : >"$calls"
  out=$(run_pty $'y\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$pty_apply_yes_home" USER=ervin \
    XDG_CONFIG_HOME="$pty_apply_yes_home/.config" XDG_DATA_HOME="$pty_apply_yes_home/.local/share" \
    NIX_STATE_DIR="$pty_apply_yes_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --apply --yes 2>&1) ||
    fail "PTY --apply answering y installs root and applies" "$out"
  log=$(cat "$calls")
  assert_contains "PTY --apply answering y runs --daemon installer" "nix-installer --daemon" "$log"
  assert_contains "PTY --apply answering y hands off to #bootstrap -- --apply --yes" \
    "nix run $inst_checkout#bootstrap -- --apply --yes" "$log"

  # HM_ALLOW_CHROOT_STORE=1 + --apply proceeds seamlessly with zero prompts
  allow_chroot_home=$(make_home)
  setup_rootless_home "$allow_chroot_home"
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$allow_chroot_home" USER=ervin \
    XDG_CONFIG_HOME="$allow_chroot_home/.config" XDG_DATA_HOME="$allow_chroot_home/.local/share" \
    NIX_STATE_DIR="$allow_chroot_home/nix-state" \
    HM_ALLOW_CHROOT_STORE=1 \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" --apply --yes </dev/null 2>&1) ||
    fail "HM_ALLOW_CHROOT_STORE=1 --apply proceeds" "$out"
  log=$(cat "$calls")
  assert_not_contains "HM_ALLOW_CHROOT_STORE=1 skips installer" "nix-installer" "$log"
  assert_contains "HM_ALLOW_CHROOT_STORE=1 runs host-mode hm-apply" \
    "rootless-nix run $inst_checkout#hm-apply -- ervin@lenovo [HM_FLAKE=$inst_checkout]" "$log"

  echo "Test 16: pre-sourced rootless env on --root --apply clears rootless PATH/NIX_CONFIG and installs host Nix"
  presourced_home=$(make_home)
  setup_rootless_home "$presourced_home"
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$presourced_home" USER=ervin \
    XDG_CONFIG_HOME="$presourced_home/.config" XDG_DATA_HOME="$presourced_home/.local/share" \
    NIX_STATE_DIR="$presourced_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash -c '
      . "$XDG_DATA_HOME/nix-rootless/env.sh"
      exec bash "$0" --dir "$1" --root --apply
    ' "$INSTALLER" "$inst_checkout" </dev/null 2>&1) ||
    fail "pre-sourced rootless --root --apply installs host Nix" "$out"
  log=$(cat "$calls")
  assert_contains "pre-sourced rootless --root --apply logs upgrade" \
    "Upgrading from rootless chroot store (local:///tmp/nix-root)" "$out"
  assert_contains "pre-sourced rootless --root --apply unsets NIX_CONFIG for installer" \
    "nix-installer --daemon [NIX_CONFIG=<unset>]" "$log"
  assert_contains "pre-sourced rootless --root --apply hands off with newly installed nix" \
    "nix run $inst_checkout#bootstrap -- --apply" "$log"
  assert_not_contains "pre-sourced rootless --root --apply does not run #bootstrap with rootless-nix" \
    "rootless-nix run $inst_checkout#bootstrap" "$log"

  echo "Test 17: load_nix_profile skips readable profiles without nix and falls through"
  for bad_profile in \
    'export DUMMY_PROFILE=1' \
    'return 1'; do
    fallthrough_home=$(make_home)
    setup_rootless_home "$fallthrough_home"
    mkdir -p "$fallthrough_home/.nix-profile/etc/profile.d"
    printf '%s\n' "$bad_profile" >"$fallthrough_home/.nix-profile/etc/profile.d/nix.sh"
    : >"$calls"
    out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$fallthrough_home" \
      XDG_CONFIG_HOME="$fallthrough_home/.config" XDG_DATA_HOME="$fallthrough_home/.local/share" \
      NIX_STATE_DIR="$fallthrough_home/nix-state" \
      TEST_CALLS_FILE="$calls" FAKE_UNAME_N=lenovo \
      bash "$INSTALLER" --dir "$inst_checkout" </dev/null 2>&1) ||
      fail "fallthrough profile ($bad_profile) succeeds" "$out"
    log=$(cat "$calls")
    assert_not_contains "fallthrough skips installer ($bad_profile)" "nix-installer" "$log"
    assert_contains "fallthrough loads next candidate ($bad_profile)" \
      "rootless-nix run $inst_checkout#hm-plan" "$log"
  done

  echo "Test 18: post-clone chroot --apply upgrades to existing host Nix without reinstalling"
  existing_host_home=$(make_home)
  setup_rootless_home "$existing_host_home"
  mkdir -p "$existing_host_home/host-nix-bin" \
    "$existing_host_home/nix-state/profiles/default/etc/profile.d"
  cat >"$existing_host_home/host-nix-bin/nix" <<'EOF'
#!/bin/bash
printf 'host-nix' >>"${TEST_CALLS_FILE}"
for arg in "$@"; do printf ' %s' "$arg" >>"${TEST_CALLS_FILE}"; done
printf ' [NIX_CONFIG=%s]\n' "${NIX_CONFIG-<unset>}" >>"${TEST_CALLS_FILE}"
if [[ " $* " == *" config show store "* ]]; then
  printf "daemon\n"
elif [[ " $* " == *" config show experimental-features "* ]]; then
  printf "nix-command flakes\n"
elif [[ " $* " == *" --version "* ]]; then
  printf "nix (Nix) 2.24.0\n"
fi
EOF
  chmod +x "$existing_host_home/host-nix-bin/nix"
  cat >"$existing_host_home/nix-state/profiles/default/etc/profile.d/nix-daemon.sh" <<EOF
export PATH="$existing_host_home/host-nix-bin:\$PATH"
EOF
  : >"$calls"
  out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$existing_host_home" \
    XDG_CONFIG_HOME="$existing_host_home/.config" XDG_DATA_HOME="$existing_host_home/.local/share" \
    NIX_STATE_DIR="$existing_host_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash -c '
      . "$XDG_DATA_HOME/nix-rootless/env.sh"
      exec bash "$0" --dir "$1" --apply
    ' "$INSTALLER" "$inst_checkout" </dev/null 2>&1) ||
    fail "post-clone chroot --apply reuses existing host Nix" "$out"
  log=$(cat "$calls")
  assert_not_contains "existing host Nix is not reinstalled over" "nix-installer" "$log"
  assert_contains "reports switching to host Nix" "Switched to existing host Nix" "$out"
  assert_contains "hands off using existing host Nix" \
    "host-nix run $inst_checkout#bootstrap -- --apply" "$log"
  assert_not_contains "does not hand off with rootless-nix" \
    "rootless-nix run $inst_checkout#bootstrap" "$log"

  echo "Test 19: DOTS_BOOTSTRAP_CMD adapts missing-Nix and rootless --apply error hints"
  # 19a. DOTS_BOOTSTRAP_CMD="just bootstrap" on missing-Nix non-TTY
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$(make_home)" USER=ervin \
    DOTS_BOOTSTRAP_CMD="just bootstrap" NIX_STATE_DIR="$work/empty-state" \
    FAKE_UNAME_N=lenovo bash "$INSTALLER" --dir "$inst_checkout" </dev/null 2>&1); then
    fail "just bootstrap missing-Nix non-TTY fails" "$out"
  else
    pass "just bootstrap missing-Nix non-TTY fails"
  fi
  assert_contains "just bootstrap missing-Nix prints just bootstrap --root" \
    "re-run with 'just bootstrap --root' (multi-user /nix) or 'just bootstrap --rootless'" "$out"

  # 19b. Direct bash nix/bootstrap.sh on missing-Nix non-TTY
  if out=$(cd "$REPO_ROOT" && env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$(make_home)" USER=ervin \
    NIX_STATE_DIR="$work/empty-state" FAKE_UNAME_N=lenovo \
    bash nix/bootstrap.sh --dir "$inst_checkout" </dev/null 2>&1); then
    fail "direct bash nix/bootstrap.sh missing-Nix non-TTY fails" "$out"
  else
    pass "direct bash nix/bootstrap.sh missing-Nix non-TTY fails"
  fi
  assert_contains "direct bash nix/bootstrap.sh missing-Nix prints bash nix/bootstrap.sh --root" \
    "re-run with 'bash nix/bootstrap.sh --root' (multi-user /nix) or 'bash nix/bootstrap.sh --rootless'" "$out"

  # 19c. Piped stdin (bash -s -- < nix/bootstrap.sh) on missing-Nix non-TTY
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$(make_home)" USER=ervin \
    NIX_STATE_DIR="$work/empty-state" FAKE_UNAME_N=lenovo \
    bash -s -- --dir "$inst_checkout" <"$INSTALLER" 2>&1); then
    fail "piped stdin missing-Nix non-TTY fails" "$out"
  else
    pass "piped stdin missing-Nix non-TTY fails"
  fi
  assert_contains "piped stdin missing-Nix prints curl | bash -s -- --root" \
    "re-run with 'curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- --root' (multi-user /nix) or 'curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- --rootless'" "$out"

  # 19d. DOTS_BOOTSTRAP_CMD="just bootstrap" on invalid PTY selection
  pty_bad_just_home=$(make_home)
  if out=$(run_pty $'9\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$pty_bad_just_home" USER=ervin \
    DOTS_BOOTSTRAP_CMD="just bootstrap" NIX_STATE_DIR="$pty_bad_just_home/nix-state" \
    FAKE_UNAME_S=Linux FAKE_UNAME_M=x86_64 FAKE_UNAME_N=lenovo \
    bash "$INSTALLER" --dir "$inst_checkout" 2>&1); then
    fail "PTY invalid choice with just bootstrap fails" "$out"
  else
    pass "PTY invalid choice with just bootstrap fails"
  fi
  assert_contains "PTY invalid choice prints just bootstrap hint" \
    "re-run with 'just bootstrap --root' or 'just bootstrap --rootless'" "$out"

  # 19e. Rootless --apply refusal (non-TTY and PTY) under all 3 invocation styles
  rootless_hint_home=$(make_home)
  setup_rootless_home "$rootless_hint_home"
  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_hint_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_hint_home/.config" XDG_DATA_HOME="$rootless_hint_home/.local/share" \
    NIX_STATE_DIR="$rootless_hint_home/nix-state" DOTS_BOOTSTRAP_CMD="just bootstrap" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --apply </dev/null 2>&1); then
    fail "just bootstrap rootless --apply refuses" "$out"
  else
    pass "just bootstrap rootless --apply refuses"
  fi
  assert_contains "just bootstrap rootless --apply suggests just bootstrap preview and --root --apply" \
    "Run 'just bootstrap' for dry-run preview, 'just bootstrap --root --apply' to install persistent multi-user Nix and activate, or set HM_ALLOW_CHROOT_STORE=1 inside nix-user-chroot." "$out"

  if out=$(run_pty $'n\n' env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_hint_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_hint_home/.config" XDG_DATA_HOME="$rootless_hint_home/.local/share" \
    NIX_STATE_DIR="$rootless_hint_home/nix-state" DOTS_BOOTSTRAP_CMD="just bootstrap" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash "$INSTALLER" --dir "$inst_checkout" --apply 2>&1); then
    fail "PTY just bootstrap rootless --apply decline fails" "$out"
  else
    pass "PTY just bootstrap rootless --apply decline fails"
  fi
  assert_contains "PTY just bootstrap rootless --apply decline suggests just bootstrap" \
    "Aborted --apply on chroot store (local:///tmp/nix-root). Run 'just bootstrap' for dry-run preview, 'just bootstrap --root --apply' to install persistent multi-user Nix and activate, or set HM_ALLOW_CHROOT_STORE=1 inside nix-user-chroot." "$out"

  if out=$(cd "$REPO_ROOT" && env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_hint_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_hint_home/.config" XDG_DATA_HOME="$rootless_hint_home/.local/share" \
    NIX_STATE_DIR="$rootless_hint_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash nix/bootstrap.sh --dir "$inst_checkout" --apply </dev/null 2>&1); then
    fail "direct bash nix/bootstrap.sh rootless --apply refuses" "$out"
  else
    pass "direct bash nix/bootstrap.sh rootless --apply refuses"
  fi
  assert_contains "direct bash nix/bootstrap.sh rootless --apply prints bash nix/bootstrap.sh hints" \
    "Run 'bash nix/bootstrap.sh' for dry-run preview, 'bash nix/bootstrap.sh --root --apply' to install persistent multi-user Nix and activate, or set HM_ALLOW_CHROOT_STORE=1 inside nix-user-chroot." "$out"

  if out=$(env -i PATH="$no_nix_stubs:/usr/bin:/bin" HOME="$rootless_hint_home" USER=ervin \
    XDG_CONFIG_HOME="$rootless_hint_home/.config" XDG_DATA_HOME="$rootless_hint_home/.local/share" \
    NIX_STATE_DIR="$rootless_hint_home/nix-state" \
    TEST_CALLS_FILE="$calls" FAKE_UNAME_N=cloudtop.example.test \
    bash -s -- --dir "$inst_checkout" --apply <"$INSTALLER" 2>&1); then
    fail "piped stdin rootless --apply refuses" "$out"
  else
    pass "piped stdin rootless --apply refuses"
  fi
  assert_contains "piped stdin rootless --apply prints curl | bash hints" \
    "Run 'curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s --' for dry-run preview, 'curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- --root --apply' to install persistent multi-user Nix and activate, or set HM_ALLOW_CHROOT_STORE=1 inside nix-user-chroot." "$out"
fi

echo "Test 20: bootstrap.sh --help adapts Usage line to DOTS_BOOTSTRAP_CMD, direct script, and piped stdin"
out=$(DOTS_BOOTSTRAP_CMD="just bootstrap" bash "$INSTALLER" --help 2>&1) ||
  fail "DOTS_BOOTSTRAP_CMD=just bootstrap --help exits 0" "$out"
assert_contains "DOTS_BOOTSTRAP_CMD --help prints Usage: just bootstrap" \
  "Usage: just bootstrap [options]" "$out"

out=$(cd "$REPO_ROOT" && bash nix/bootstrap.sh --help 2>&1) ||
  fail "direct bash nix/bootstrap.sh --help exits 0" "$out"
assert_contains "direct --help prints Usage: bash nix/bootstrap.sh" \
  "Usage: bash nix/bootstrap.sh [options]" "$out"

out=$(bash -s -- --help <"$INSTALLER" 2>&1) ||
  fail "piped stdin --help exits 0" "$out"
assert_contains "piped stdin --help prints Usage: curl ... | bash -s --" \
  "Usage: curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- [options]" "$out"

if command -v just >/dev/null 2>&1; then
  out=$(cd "$REPO_ROOT" && just bootstrap --help 2>&1) ||
    fail "just bootstrap --help exits 0" "$out"
  assert_contains "just bootstrap --help prints Usage: just bootstrap" \
    "Usage: just bootstrap [options]" "$out"
fi

echo "Test 21: automatic Linux Nix build UID/GID selection"
if PATH="/usr/bin:/bin" command -v nix >/dev/null 2>&1; then
  echo "  SKIP: host already has Nix on /usr/bin:/bin"
else
  getent_dir="$work/getent-fixtures"
  mkdir -p "$getent_dir"
  : >"$getent_dir/empty.passwd"
  : >"$getent_dir/empty.group"

  # 21a. All default UIDs (30001-30032) and GID (30000) free -> defaults preserved unset
  out=$(TEST_GETENT_PASSWD="$getent_dir/empty.passwd" TEST_GETENT_GROUP="$getent_dir/empty.group" \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "default free UIDs/GID succeeds" "$out"
  log=$(cat "$calls")
  assert_contains "free defaults leave NIX_FIRST_BUILD_UID unset" "[NIX_FIRST_BUILD_UID=<unset>]" "$log"
  assert_contains "free defaults leave NIX_BUILD_GROUP_ID unset" "[NIX_BUILD_GROUP_ID=<unset>]" "$log"

  # 21b. Collision at UID 30012 and 30035 -> skips to 30036; with 30047+30049 -> skips to 30050
  cat >"$getent_dir/uid_collide_30036.passwd" <<'EOF'
acct1:x:30012:30012::/nonexistent:/usr/sbin/nologin
acct2:x:30035:30035::/nonexistent:/usr/sbin/nologin
EOF
  out=$(TEST_GETENT_PASSWD="$getent_dir/uid_collide_30036.passwd" TEST_GETENT_GROUP="$getent_dir/empty.group" \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "UID collision 30012+30035 succeeds" "$out"
  log=$(cat "$calls")
  assert_contains "UID collision 30012+30035 selects 30036" "[NIX_FIRST_BUILD_UID=30036]" "$log"
  assert_contains "UID collision leaves NIX_BUILD_GROUP_ID unset" "[NIX_BUILD_GROUP_ID=<unset>]" "$log"

  cat >"$getent_dir/uid_collide_30050.passwd" <<'EOF'
acct1:x:30012:30012::/nonexistent:/usr/sbin/nologin
acct2:x:30035:30035::/nonexistent:/usr/sbin/nologin
acct3:x:30047:30047::/nonexistent:/usr/sbin/nologin
acct4:x:30049:30049::/nonexistent:/usr/sbin/nologin
EOF
  out=$(TEST_GETENT_PASSWD="$getent_dir/uid_collide_30050.passwd" TEST_GETENT_GROUP="$getent_dir/empty.group" \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "UID collision 30012+30035+30047+30049 succeeds" "$out"
  assert_contains "UID collision 30012+30035+30047+30049 selects 30050" "[NIX_FIRST_BUILD_UID=30050]" "$(cat "$calls")"

  # 21c. Collision at GID 30000 -> selects first free GID 30001
  cat >"$getent_dir/gid_collide_30000.group" <<'EOF'
existinggrp:x:30000:
EOF
  out=$(TEST_GETENT_PASSWD="$getent_dir/empty.passwd" TEST_GETENT_GROUP="$getent_dir/gid_collide_30000.group" \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "GID collision 30000 succeeds" "$out"
  log=$(cat "$calls")
  assert_contains "GID collision 30000 selects 30001" "[NIX_BUILD_GROUP_ID=30001]" "$log"
  assert_contains "GID collision leaves NIX_FIRST_BUILD_UID unset" "[NIX_FIRST_BUILD_UID=<unset>]" "$log"

  # 21d. Explicit caller NIX_FIRST_BUILD_UID=32000 / NIX_BUILD_GROUP_ID=32000 preserved untouched
  out=$(TEST_GETENT_PASSWD="$getent_dir/empty.passwd" TEST_GETENT_GROUP="$getent_dir/empty.group" \
    TEST_NIX_FIRST_BUILD_UID=32000 TEST_NIX_BUILD_GROUP_ID=32000 \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "explicit UID/GID preserved when defaults free" "$out"
  log=$(cat "$calls")
  assert_contains "explicit UID preserved (free)" "[NIX_FIRST_BUILD_UID=32000]" "$log"
  assert_contains "explicit GID preserved (free)" "[NIX_BUILD_GROUP_ID=32000]" "$log"

  out=$(TEST_GETENT_PASSWD="$getent_dir/uid_collide_30036.passwd" TEST_GETENT_GROUP="$getent_dir/gid_collide_30000.group" \
    TEST_NIX_FIRST_BUILD_UID=32000 TEST_NIX_BUILD_GROUP_ID=32000 \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "explicit UID/GID preserved when defaults collide" "$out"
  log=$(cat "$calls")
  assert_contains "explicit UID preserved (colliding)" "[NIX_FIRST_BUILD_UID=32000]" "$log"
  assert_contains "explicit GID preserved (colliding)" "[NIX_BUILD_GROUP_ID=32000]" "$log"

  out=$(TEST_GETENT_PASSWD="$getent_dir/empty.passwd" TEST_GETENT_GROUP="$getent_dir/gid_collide_30000.group" \
    TEST_NIX_FIRST_BUILD_UID=32000 \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "explicit UID preserved while colliding GID auto-selected" "$out"
  log=$(cat "$calls")
  assert_contains "explicit UID preserved alongside auto GID" "[NIX_FIRST_BUILD_UID=32000]" "$log"
  assert_contains "colliding GID auto-selected alongside explicit UID" "[NIX_BUILD_GROUP_ID=30001]" "$log"

  # 21e. Partial leftover nixbld1 (30001) + foreign user at 30012 -> fails fast before curl/installer
  cat >"$getent_dir/partial_leftover.passwd" <<'EOF'
nixbld1:x:30001:30000:Nix build user 1:/var/empty:/sbin/nologin
foreignuser:x:30012:30012::/nonexistent:/usr/sbin/nologin
EOF
  if out=$(TEST_GETENT_PASSWD="$getent_dir/partial_leftover.passwd" TEST_GETENT_GROUP="$getent_dir/empty.group" \
    FAKE_UNAME_N=lenovo run_installer_no_nix --root); then
    fail "partial nixbld1 + foreign UID 30012 fails fast" "$out"
  else
    pass "partial nixbld1 + foreign UID 30012 fails fast"
  fi
  log=$(cat "$calls")
  assert_contains "partial leftover error mentions userdel" "userdel" "$out"
  assert_contains "partial leftover error mentions colliding UID and user" "UID 30012 (foreignuser)" "$out"
  assert_contains "partial leftover error mentions NIX_FIRST_BUILD_UID" "NIX_FIRST_BUILD_UID" "$out"
  assert_not_contains "partial leftover fails before curl" "curl" "$log"
  assert_not_contains "partial leftover fails before nix-installer" "nix-installer" "$log"

  # 21f. Existing complete nixbld1..nixbld4 (NIX_USER_COUNT=4) at 30100 + nixbld group at 30100 -> reused cleanly
  cat >"$getent_dir/existing_30100.passwd" <<'EOF'
nixbld1:x:30100:30100:Nix build user 1:/var/empty:/sbin/nologin
nixbld2:x:30101:30100:Nix build user 2:/var/empty:/sbin/nologin
nixbld3:x:30102:30100:Nix build user 3:/var/empty:/sbin/nologin
nixbld4:x:30103:30100:Nix build user 4:/var/empty:/sbin/nologin
EOF
  cat >"$getent_dir/existing_30100.group" <<'EOF'
nixbld:x:30100:nixbld1,nixbld2,nixbld3,nixbld4
EOF
  out=$(TEST_GETENT_PASSWD="$getent_dir/existing_30100.passwd" TEST_GETENT_GROUP="$getent_dir/existing_30100.group" \
    TEST_NIX_USER_COUNT=4 FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "existing nixbld at 30100 reused cleanly" "$out"
  log=$(cat "$calls")
  assert_contains "existing nixbld1 at 30100 exports NIX_FIRST_BUILD_UID=30100" "[NIX_FIRST_BUILD_UID=30100]" "$log"
  assert_contains "existing nixbld group at 30100 exports NIX_BUILD_GROUP_ID=30100" "[NIX_BUILD_GROUP_ID=30100]" "$log"

  # 21g. Existing nixbld at default 30001/30000 leaves defaults unset
  cat >"$getent_dir/existing_30001.passwd" <<'EOF'
nixbld1:x:30001:30000:Nix build user 1:/var/empty:/sbin/nologin
nixbld2:x:30002:30000:Nix build user 2:/var/empty:/sbin/nologin
nixbld3:x:30003:30000:Nix build user 3:/var/empty:/sbin/nologin
nixbld4:x:30004:30000:Nix build user 4:/var/empty:/sbin/nologin
EOF
  cat >"$getent_dir/existing_30000.group" <<'EOF'
nixbld:x:30000:nixbld1,nixbld2,nixbld3,nixbld4
EOF
  out=$(TEST_GETENT_PASSWD="$getent_dir/existing_30001.passwd" TEST_GETENT_GROUP="$getent_dir/existing_30000.group" \
    TEST_NIX_USER_COUNT=4 FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "existing nixbld at default 30001/30000 succeeds" "$out"
  log=$(cat "$calls")
  assert_contains "existing default nixbld1 leaves NIX_FIRST_BUILD_UID unset" "[NIX_FIRST_BUILD_UID=<unset>]" "$log"
  assert_contains "existing default nixbld group leaves NIX_BUILD_GROUP_ID unset" "[NIX_BUILD_GROUP_ID=<unset>]" "$log"

  # 21h. Invalid NIX_USER_COUNT falls through to upstream installer without failing early
  out=$(TEST_GETENT_PASSWD="$getent_dir/uid_collide_30036.passwd" TEST_GETENT_GROUP="$getent_dir/gid_collide_30000.group" \
    TEST_NIX_USER_COUNT=bogus FAKE_UNAME_N=lenovo run_installer_no_nix --root) ||
    fail "invalid NIX_USER_COUNT falls through to installer" "$out"
  log=$(cat "$calls")
  assert_contains "invalid NIX_USER_COUNT leaves NIX_FIRST_BUILD_UID unset" "[NIX_FIRST_BUILD_UID=<unset>]" "$log"
  assert_contains "invalid NIX_USER_COUNT leaves NIX_BUILD_GROUP_ID unset" "[NIX_BUILD_GROUP_ID=<unset>]" "$log"

  # 21i. Darwin skips Linux UID/GID probing
  out=$(TEST_GETENT_PASSWD="$getent_dir/uid_collide_30036.passwd" TEST_GETENT_GROUP="$getent_dir/gid_collide_30000.group" \
    FAKE_UNAME_S=Darwin FAKE_UNAME_M=arm64 FAKE_UNAME_N=macbook run_installer_no_nix --root) ||
    fail "Darwin skips Linux UID/GID probing" "$out"
  log=$(cat "$calls")
  assert_contains "Darwin leaves NIX_FIRST_BUILD_UID unset" "[NIX_FIRST_BUILD_UID=<unset>]" "$log"
  assert_contains "Darwin leaves NIX_BUILD_GROUP_ID unset" "[NIX_BUILD_GROUP_ID=<unset>]" "$log"
fi

echo "Test 22: main() wrapper resists truncated stdin and mid-run in-place edits"
last_line=$(tail -n 1 "$INSTALLER")
if [[ $last_line == 'main "$@"' ]]; then
  pass 'bootstrap.sh ends with main "$@"'
else
  fail 'bootstrap.sh ends with main "$@"' "$last_line"
fi

trunc_home=$(make_home)
if out=$(sed '$d' "$INSTALLER" | env -i PATH="$stubs:/usr/bin:/bin" HOME="$trunc_home" \
  XDG_CONFIG_HOME="$trunc_home/.config" NIX_STATE_DIR="$trunc_home/nix-state" \
  bash -s -- --help 2>&1); then
  if [[ -z $out ]]; then
    pass "truncated bootstrap.sh (missing main call) produces no output"
  else
    fail "truncated bootstrap.sh (missing main call) produces no output" "$out"
  fi
else
  fail "truncated bootstrap.sh (missing main call) exits 0" "$out"
fi

if [[ -x /bin/bash ]]; then
  out=$(/bin/bash -s -- --help <"$INSTALLER" 2>&1) ||
    fail "/bin/bash piped stdin --help exits 0" "$out"
  assert_contains "/bin/bash piped stdin --help prints curl | bash Usage" \
    "Usage: curl -fsSL https://raw.githubusercontent.com/ervinpopescu/dots/main/nix/bootstrap.sh | bash -s -- [options]" "$out"
fi

mut_stubs="$work/stubs-mutate"
mkdir -p "$mut_stubs"
mut_copy="$work/mutating-bootstrap.sh"
cp "$INSTALLER" "$mut_copy"
chmod +x "$mut_copy"
cat >"$mut_stubs/nix" <<'EOF'
#!/bin/bash
if [[ -n ${MUTATE_SCRIPT_PATH:-} && ! -e ${MUTATE_MARKER_PATH:-} ]]; then
  printf '#!/usr/bin/env bash\nif then fi {{{ truncated mid-run\n' >"$MUTATE_SCRIPT_PATH"
  : >"$MUTATE_MARKER_PATH"
  printf 'mutated-in-place\n' >>"$MUTATE_CALLS_FILE"
fi
printf 'nix' >>"$MUTATE_CALLS_FILE"
for arg in "$@"; do printf ' %s' "$arg" >>"$MUTATE_CALLS_FILE"; done
printf '\n' >>"$MUTATE_CALLS_FILE"
if [[ " $* " == *" config show store "* ]]; then
  printf 'daemon\n'
elif [[ " $* " == *" config show experimental-features "* ]]; then
  printf 'nix-command flakes\n'
elif [[ " $* " == *" --version "* ]]; then
  printf 'nix (Nix) 2.24.0\n'
fi
EOF
chmod +x "$mut_stubs/nix"

mut_home=$(make_home)
mut_marker="$work/mutated.marker"
: >"$calls"
out=$(env -i PATH="$mut_stubs:$stubs:/usr/bin:/bin" HOME="$mut_home" \
  XDG_CONFIG_HOME="$mut_home/.config" NIX_STATE_DIR="$mut_home/nix-state" \
  MUTATE_SCRIPT_PATH="$mut_copy" MUTATE_MARKER_PATH="$mut_marker" \
  MUTATE_CALLS_FILE="$calls" FAKE_UNAME_N=lenovo \
  bash "$mut_copy" --dir "$work/flake" --profile lenovo </dev/null 2>&1) ||
  fail "bootstrap.sh modified in-place mid-run completes cleanly" "$out"
log=$(cat "$calls")
assert_contains "in-place edit occurred during run" "mutated-in-place" "$log"
assert_contains "in-place modified bootstrap still hands off cleanly" \
  "nix run $work/flake#bootstrap -- --profile lenovo" "$log"
assert_not_contains "in-place modified bootstrap emits no syntax error" "syntax error" "$out"

echo
echo "Test results: $passes passed, $failures failed"
((failures == 0))
