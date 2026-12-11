#!/bin/bash
set -euo pipefail

# Unit tests for nix/scripts/hm-apply.sh and nix/scripts/hm-plan.sh.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
HM_APPLY="$REPO_ROOT/nix/scripts/hm-apply.sh"
HM_PLAN="$REPO_ROOT/nix/scripts/hm-plan.sh"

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

echo "Running hm-apply / hm-plan unit tests..."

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
    bash "$HM_APPLY" ervin@aslan 2>"$work/err"; then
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
    bash "$HM_APPLY" ervin@aslan >/dev/null; then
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
  bash "$HM_APPLY" ervin@aslan >/dev/null && [[ -s "$work/override-args" ]]; then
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
  bash "$HM_APPLY" ervin@aslan >/dev/null && [[ ! -e "$work/global-state/nix/profiles" ]]; then
  pass "skips XDG_STATE_HOME/nix/profiles when global per-user dir exists"
else
  fail "skips XDG_STATE_HOME/nix/profiles when global per-user dir exists"
fi

# hm-plan respects NIX_STATE_DIR
mkdir -p "$work/pf-store" "$work/pf-gen/home-files" "$work/pf-home" \
  "$work/pf-nix-state/profiles/per-user/test-user/home-manager/home-files"
printf 'gone\n' >"$work/pf-nix-state/profiles/per-user/test-user/home-manager/home-files/removed-per-user"
cat >"$work/pf-nix" <<EOF
#!/bin/bash
printf '%s\0' "\$@" >"$work/pf-nix-args"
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
    bash "$HM_PLAN" ervin@aslan
)
if [[ $pf_out == *"REMOVE    $work/pf-home/removed-per-user"* ]]; then
  pass "hm-plan respects NIX_STATE_DIR for REMOVE paths"
else
  fail "hm-plan respects NIX_STATE_DIR for REMOVE paths" "$pf_out"
fi

# hm-plan accepts --flake PATH and --flake=PATH without forwarding --flake to nix build
for flake_case in "space" "equals"; do
  rm -f -- "$work/pf-nix-args"
  if [[ $flake_case == space ]]; then
    HOME="$work/pf-home" USER=test-user XDG_STATE_HOME="$work/pf-state" \
      NIX_STATE_DIR="$work/pf-nix-state" NIX_BIN="$work/pf-nix" \
      HM_STORE_DIR="$work/pf-store" HM_FLAKE="$work/ignored" \
      bash "$HM_PLAN" --flake "$work/override-$flake_case" ervin@aslan >/dev/null
  else
    HOME="$work/pf-home" USER=test-user XDG_STATE_HOME="$work/pf-state" \
      NIX_STATE_DIR="$work/pf-nix-state" NIX_BIN="$work/pf-nix" \
      HM_STORE_DIR="$work/pf-store" HM_FLAKE="$work/ignored" \
      bash "$HM_PLAN" ervin@aslan "--flake=$work/override-$flake_case" >/dev/null
  fi
  mapfile -d "" -t pf_args <"$work/pf-nix-args"
  has_flake_flag=0
  for a in "${pf_args[@]}"; do
    [[ $a == --flake* ]] && has_flake_flag=1
  done
  if [[ ${pf_args[1]:-} == "$work/override-$flake_case#homeConfigurations.\"ervin@aslan\".activationPackage" ]] && ((has_flake_flag == 0)); then
    pass "hm-plan --flake ($flake_case) overrides HM_FLAKE without forwarding --flake"
  else
    fail "hm-plan --flake ($flake_case) overrides HM_FLAKE without forwarding --flake" "${pf_args[*]}"
  fi
done

# hm-apply accepts --flake PATH and --flake=PATH without passing duplicate --flake
for flake_case in "space" "equals"; do
  rm -rf -- "$work/flake-apply-state" "$work/flake-apply-args"
  if [[ $flake_case == space ]]; then
    HOME="$work/home" USER=test-user XDG_STATE_HOME="$work/flake-apply-state" \
      NIX_STATE_DIR="$work/empty-nix-state" NIX_BIN="$work/fake-store-nix" \
      FAKE_NIX_STORE="auto" HOME_MANAGER_BIN="$work/fake-hm" \
      HM_TEST_ARGS="$work/flake-apply-args" HM_BACKUP_COMMAND=/test/backup \
      HM_RESTORE_COMMAND="$work/fake-restore" HM_FLAKE="$work/ignored" \
      bash "$HM_APPLY" --flake "$work/apply-$flake_case" ervin@aslan --impure >/dev/null
  else
    HOME="$work/home" USER=test-user XDG_STATE_HOME="$work/flake-apply-state" \
      NIX_STATE_DIR="$work/empty-nix-state" NIX_BIN="$work/fake-store-nix" \
      FAKE_NIX_STORE="auto" HOME_MANAGER_BIN="$work/fake-hm" \
      HM_TEST_ARGS="$work/flake-apply-args" HM_BACKUP_COMMAND=/test/backup \
      HM_RESTORE_COMMAND="$work/fake-restore" HM_FLAKE="$work/ignored" \
      bash "$HM_APPLY" ervin@aslan "--flake=$work/apply-$flake_case" --impure >/dev/null
  fi
  mapfile -d "" -t apply_args <"$work/flake-apply-args"
  flake_count=0
  for a in "${apply_args[@]}"; do
    [[ $a == --flake ]] && flake_count=$((flake_count + 1))
  done
  if ((flake_count == 1)) &&
    [[ ${apply_args[3]:-} == --impure ]] &&
    [[ ${apply_args[4]:-} == --flake ]] &&
    [[ ${apply_args[5]:-} == "$work/apply-$flake_case#ervin@aslan" ]]; then
    pass "hm-apply --flake ($flake_case) overrides HM_FLAKE without duplicate --flake"
  else
    fail "hm-apply --flake ($flake_case) overrides HM_FLAKE without duplicate --flake" "${apply_args[*]}"
  fi
done

# Flag-before-profile in hm-plan
if err=$(
  HOME="$work/pf-home" USER=test-user XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" NIX_BIN="$work/pf-nix" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PLAN" --content ervin@lenovo </dev/null 2>&1
); then
  fail "hm-plan --content ervin@lenovo requires tty or --yes"
elif [[ $err == *"--content requires an interactive terminal or --yes"* ]]; then
  pass "hm-plan --content ervin@lenovo parses --content before profile"
else
  fail "hm-plan --content ervin@lenovo parses --content before profile" "$err"
fi

rm -f -- "$work/pf-nix-args"
if out=$(
  HOME="$work/pf-home" USER=test-user XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" NIX_BIN="$work/pf-nix" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PLAN" --yes ervin@lenovo
); then
  mapfile -d "" -t pf_args <"$work/pf-nix-args"
  if [[ ${pf_args[1]:-} == *"#homeConfigurations.\"ervin@lenovo\".activationPackage" ]] &&
    [[ $out == *"managed path change(s)"* ]]; then
    pass "hm-plan --yes ervin@lenovo parses --yes before profile"
  else
    fail "hm-plan --yes ervin@lenovo parses --yes before profile" "${pf_args[*]} | $out"
  fi
else
  fail "hm-plan --yes ervin@lenovo exits 0"
fi

rm -f -- "$work/pf-nix-args"
if out=$(
  HOME="$work/pf-home" USER=test-user XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" NIX_BIN="$work/pf-nix" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PLAN" --flake . --content --yes ervin@lenovo
); then
  mapfile -d "" -t pf_args <"$work/pf-nix-args"
  if [[ ${pf_args[1]:-} == ".#homeConfigurations.\"ervin@lenovo\".activationPackage" ]] &&
    [[ $out != *"Run again with --content"* ]]; then
    pass "hm-plan --flake . --content --yes ervin@lenovo parses flags before profile"
  else
    fail "hm-plan --flake . --content --yes ervin@lenovo parses flags before profile" "${pf_args[*]} | $out"
  fi
else
  fail "hm-plan --flake . --content --yes ervin@lenovo exits 0"
fi

rm -f -- "$work/pf-nix-args"
if HOME="$work/pf-home" USER=test-user XDG_STATE_HOME="$work/pf-state" \
  NIX_STATE_DIR="$work/pf-nix-state" NIX_BIN="$work/pf-nix" \
  HM_STORE_DIR="$work/pf-store" \
  bash "$HM_PLAN" --impure ervin@lenovo >/dev/null; then
  mapfile -d "" -t pf_args <"$work/pf-nix-args"
  if [[ ${pf_args[1]:-} == *"#homeConfigurations.\"ervin@lenovo\".activationPackage" ]] &&
    [[ " ${pf_args[*]} " == *" --impure "* ]]; then
    pass "hm-plan --impure ervin@lenovo forwards --impure before profile"
  else
    fail "hm-plan --impure ervin@lenovo forwards --impure before profile" "${pf_args[*]}"
  fi
else
  fail "hm-plan --impure ervin@lenovo exits 0"
fi

# Flag-before-profile in hm-apply
rm -rf -- "$work/rollback-apply-state" "$work/rollback-apply-args" "$work/rollback-restore-args"
cat >"$work/record-restore" <<'EOF'
#!/bin/bash
printf '%s\0' "$@" >"$HM_RESTORE_ARGS"
EOF
chmod +x "$work/record-restore"
mkdir -p "$work/rollback-home/.local/state/home-manager/gcroots" "$work/rollback-gen"
ln -sfn "$work/rollback-gen" "$work/rollback-home/.local/state/home-manager/gcroots/current-home"
if HOME="$work/rollback-home" USER=test-user XDG_STATE_HOME="$work/rollback-apply-state" \
  NIX_STATE_DIR="$work/empty-nix-state" NIX_BIN="$work/fake-store-nix" \
  FAKE_NIX_STORE="auto" HOME_MANAGER_BIN="$work/fake-hm" \
  HM_TEST_ARGS="$work/rollback-apply-args" HM_BACKUP_COMMAND=/test/backup \
  HM_RESTORE_COMMAND="$work/record-restore" HM_RESTORE_ARGS="$work/rollback-restore-args" \
  HM_FLAKE="$work/flake" \
  bash "$HM_APPLY" --rollback ervin@lenovo >/dev/null; then
  mapfile -d "" -t apply_args <"$work/rollback-apply-args"
  if [[ ${apply_args[3]:-} == --rollback ]] &&
    [[ ${apply_args[4]:-} == --flake ]] &&
    [[ ${apply_args[5]:-} == "$work/flake#ervin@lenovo" ]]; then
    pass "hm-apply --rollback ervin@lenovo forwards --rollback before profile"
  else
    fail "hm-apply --rollback ervin@lenovo forwards --rollback before profile" "${apply_args[*]}"
  fi
else
  fail "hm-apply --rollback ervin@lenovo exits 0"
fi

# Unknown flags with no profile still trigger invalid Home Manager profile (exit 1)
for cmd_name in hm-plan hm-apply; do
  cmd_path="$HM_PLAN"
  [[ $cmd_name == hm-apply ]] && cmd_path="$HM_APPLY"
  if err=$(bash "$cmd_path" -bad 2>&1); then
    fail "$cmd_name -bad exits 1"
  else
    rc=$?
    if ((rc == 1)) && [[ $err == *"invalid Home Manager profile: -bad"* ]]; then
      pass "$cmd_name -bad exits 1 with invalid profile"
    else
      fail "$cmd_name -bad exits 1 with invalid profile" "rc=$rc $err"
    fi
  fi
done

# Empty --flake values exit 2 on both hm-plan and hm-apply
for cmd_name in hm-plan hm-apply; do
  cmd_path="$HM_PLAN"
  [[ $cmd_name == hm-apply ]] && cmd_path="$HM_APPLY"
  for bad_flake in "space" "equals"; do
    if [[ $bad_flake == space ]]; then
      set -- --flake "" ervin@lenovo
    else
      set -- --flake= ervin@lenovo
    fi
    if err=$(bash "$cmd_path" "$@" 2>&1); then
      fail "$cmd_name empty --flake ($bad_flake) exits 2"
    else
      rc=$?
      if ((rc == 2)) && [[ $err == *"--flake requires a value"* ]]; then
        pass "$cmd_name empty --flake ($bad_flake) exits 2"
      else
        fail "$cmd_name empty --flake ($bad_flake) exits 2" "rc=$rc $err"
      fi
    fi
  done
done

# hm-plan --generation skips NIX_BIN and reports ADD and REMOVE paths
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
      bash "$HM_PLAN" ervin@aslan "${gen_args[@]}"
  )
  if [[ ! -e "$work/nix-invoked" ]] &&
    [[ $pf_gen_out == *"ADD       $work/pf-home/added-file"* ]] &&
    [[ $pf_gen_out == *"REMOVE    $work/pf-home/removed-per-user"* ]]; then
    pass "hm-plan $gen_flag skips NIX_BIN and reports ADD/REMOVE"
  else
    fail "hm-plan $gen_flag skips NIX_BIN and reports ADD/REMOVE" "$pf_gen_out"
  fi
done

# hm-plan --generation works even when NIX_BIN is unset
if pf_unset_out=$(
  env -u NIX_BIN \
    HOME="$work/pf-home" \
    USER=test-user \
    XDG_STATE_HOME="$work/pf-state" \
    NIX_STATE_DIR="$work/pf-nix-state" \
    HM_STORE_DIR="$work/pf-store" \
    bash "$HM_PLAN" ervin@aslan --generation "$work/pf-gen"
) && [[ $pf_unset_out == *"ADD       $work/pf-home/added-file"* ]]; then
  pass "hm-plan --generation works with NIX_BIN unset"
else
  fail "hm-plan --generation works with NIX_BIN unset" "$pf_unset_out"
fi

# hm-plan --generation rejects missing, empty, or combined nix build flags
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
    bash "$HM_PLAN" ervin@aslan "$@" >/dev/null 2>"$work/pf-bad-err" || rc=$?
  if ((rc == 2)); then
    pass "hm-plan rejects '$bad_args' with exit 2"
  else
    fail "hm-plan rejects '$bad_args' with exit 2 (got $rc)" "$(cat "$work/pf-bad-err")"
  fi
done

rc=0
HOME="$work/pf-home" \
  USER=test-user \
  XDG_STATE_HOME="$work/pf-state" \
  NIX_STATE_DIR="$work/pf-nix-state" \
  HM_STORE_DIR="$work/pf-store" \
  bash "$HM_PLAN" ervin@aslan --generation "" >/dev/null 2>"$work/pf-bad-err" || rc=$?
if ((rc == 2)); then
  pass "hm-plan rejects '--generation \"\"' with exit 2"
else
  fail "hm-plan rejects '--generation \"\"' with exit 2 (got $rc)" "$(cat "$work/pf-bad-err")"
fi

# hm-plan prints chroot-store hint and preserves exit code on build failure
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
  bash "$HM_PLAN" ervinadrian@cloudtop >/dev/null 2>"$work/pf-chroot-err" || rc=$?
pf_chroot_err=$(cat "$work/pf-chroot-err")
if ((rc == 42)) &&
  [[ $pf_chroot_err == *"if nix build failed with a diverted-store kernel namespace error"* ]] &&
  [[ $pf_chroot_err == *"for chroot store (local:///tmp/nix-root)"* ]] &&
  [[ $pf_chroot_err == *"just plan ervinadrian@cloudtop"* ]] &&
  [[ $pf_chroot_err == *"just plan"* ]] &&
  [[ $pf_chroot_err == *"--generation"* ]]; then
  pass "hm-plan prints chroot-store remediation hint and preserves exit code"
else
  fail "hm-plan prints chroot-store remediation hint (rc=$rc)" "$pf_chroot_err"
fi

# HM_PLAN_HOST=1 tests
cat >"$work/host-pf-nix" <<'EOF'
#!/bin/bash
printf '%s' "$*" >>"$HOST_PF_LOG"
printf ' [HM_PLAN_HOST=%s]\n' "${HM_PLAN_HOST-<unset>}" >>"$HOST_PF_LOG"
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
  HM_PLAN_HOST=1 \
  bash "$HM_PLAN" ervinadrian@cloudtop; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log == *'build --no-link --print-out-paths --impure .#homeConfigurations."ervinadrian@cloudtop".activationPackage'* ]] &&
    [[ $host_log == *'run .#hm-plan -- ervinadrian@cloudtop --generation /nix/store/host-pf-gen [HM_PLAN_HOST=<unset>]'* ]]; then
    pass "HM_PLAN_HOST=1 builds cloudtop with --impure and unsets HM_PLAN_HOST"
  else
    fail "HM_PLAN_HOST=1 cloudtop flow mismatch" "$host_log"
  fi
else
  fail "HM_PLAN_HOST=1 cloudtop exited non-zero" "$(cat "$work/host-pf-calls")"
fi

rm -f "$work/host-nix-invoked"
rc=0
env -u HM_STORE_DIR \
  HOME="$work/pf-home" \
  NIX_BIN="$work/forbid-nix" \
  NIX_FORBID_MARKER="$work/host-nix-invoked" \
  HM_PLAN_HOST=1 \
  bash "$HM_PLAN" ervinadrian@cloudtop --content </dev/null >/dev/null 2>"$work/host-content-err" || rc=$?
if ((rc == 1)) &&
  [[ ! -e "$work/host-nix-invoked" ]] &&
  grep -q -- '--content requires an interactive terminal or --yes' "$work/host-content-err"; then
  pass "HM_PLAN_HOST=1 --content without --yes fails without invoking NIX_BIN"
else
  fail "HM_PLAN_HOST=1 --content without --yes (rc=$rc)" "$(cat "$work/host-content-err")"
fi

: >"$work/host-pf-calls"
if env -u HM_STORE_DIR -u HM_FLAKE \
  HOME="$work/pf-home" \
  NIX_BIN="$work/host-pf-nix" \
  HOST_PF_LOG="$work/host-pf-calls" \
  HM_PLAN_HOST=1 \
  bash "$HM_PLAN" ervin@lenovo --content --yes; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log == *'build --no-link --print-out-paths .#homeConfigurations."ervin@lenovo".activationPackage'* ]] &&
    [[ $host_log == *'run .#hm-plan -- ervin@lenovo --generation /nix/store/host-pf-gen --content --yes [HM_PLAN_HOST=<unset>]'* ]]; then
    pass "HM_PLAN_HOST=1 --content --yes builds and forwards --content --yes"
  else
    fail "HM_PLAN_HOST=1 --content --yes flow mismatch" "$host_log"
  fi
else
  fail "HM_PLAN_HOST=1 --content --yes exited non-zero"
fi

: >"$work/host-pf-calls"
if env -u HM_STORE_DIR \
  HOME="$work/pf-home" \
  NIX_BIN="$work/host-pf-nix" \
  HOST_PF_LOG="$work/host-pf-calls" \
  HM_FLAKE="$work/ignored" \
  HM_PLAN_HOST=1 \
  bash "$HM_PLAN" --flake "$work/host-flake" ervin@lenovo; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log == *"build --no-link --print-out-paths $work/host-flake#homeConfigurations.\"ervin@lenovo\".activationPackage"* ]] &&
    [[ $host_log == *"run $work/host-flake#hm-plan -- ervin@lenovo --generation /nix/store/host-pf-gen [HM_PLAN_HOST=<unset>]"* ]]; then
    pass "HM_PLAN_HOST=1 --flake overrides HM_FLAKE"
  else
    fail "HM_PLAN_HOST=1 --flake override flow mismatch" "$host_log"
  fi
else
  fail "HM_PLAN_HOST=1 --flake override exited non-zero"
fi

: >"$work/host-pf-calls"
if env -u HM_STORE_DIR -u HM_FLAKE \
  HOME="$work/pf-home" \
  NIX_BIN="$work/host-pf-nix" \
  HOST_PF_LOG="$work/host-pf-calls" \
  HM_PLAN_HOST=1 \
  bash "$HM_PLAN" ervin@lenovo --generation "$work/pf-gen"; then
  host_log=$(cat "$work/host-pf-calls")
  if [[ $host_log != *'build '* ]] &&
    [[ $host_log == *"run .#hm-plan -- ervin@lenovo --generation $work/pf-gen [HM_PLAN_HOST=<unset>]"* ]]; then
    pass "HM_PLAN_HOST=1 --generation skips nix build and forwards --generation"
  else
    fail "HM_PLAN_HOST=1 --generation flow mismatch" "$host_log"
  fi
else
  fail "HM_PLAN_HOST=1 --generation exited non-zero"
fi

rm -f "$work/host-h-invoked"
rc=0
env -u HM_STORE_DIR \
  HOME="$work/pf-home" \
  NIX_BIN="$work/forbid-nix" \
  NIX_FORBID_MARKER="$work/host-h-invoked" \
  HM_PLAN_HOST=1 \
  bash "$HM_PLAN" -h >/dev/null 2>"$work/host-h-err" || rc=$?
if ((rc == 2)) &&
  [[ ! -e "$work/host-h-invoked" ]] &&
  grep -q 'usage: hm-plan' "$work/host-h-err"; then
  pass "HM_PLAN_HOST=1 -h prints usage and exits 2 without invoking NIX_BIN"
else
  fail "HM_PLAN_HOST=1 -h (rc=$rc)" "$(cat "$work/host-h-err")"
fi

# hm-plan reports package closure changes when store paths differ
pkg_store="$work/pkg-store"
pkg_state="$work/pkg-state"
pkg_home="$work/pkg-home"
mkdir -p "$pkg_store" "$pkg_state/nix/profiles" "$pkg_home"
pkg_store=$(readlink -e -- "$pkg_store")
pkg_old_gen="$pkg_store/old-gen"
pkg_new_gen="$pkg_store/new-gen"
mkdir -p "$pkg_old_gen/home-files" "$pkg_new_gen/home-files"
ln -sfn "$pkg_old_gen" "$pkg_state/nix/profiles/home-manager"
cat >"$work/pkg-diff-nix" <<'EOF'
#!/bin/bash
while (($#)); do
  case "$1" in
    diff-closures)
      [[ $# -eq 3 && $2 == "$PKG_OLD_GEN" && $3 == "$PKG_NEW_GEN" ]] || exit 91
      [[ ${MOCK_PKG_DIFF_FAIL:-0} == 1 ]] && exit 42
      printf '%s\n' "${MOCK_PKG_DIFF:-}"
      exit 0
      ;;
  esac
  shift
done
exit 0
EOF
chmod +x "$work/pkg-diff-nix"

if pkg_out=$(
  HOME="$pkg_home" \
    XDG_STATE_HOME="$pkg_state" \
    NIX_BIN="$work/pkg-diff-nix" \
    HM_STORE_DIR="$pkg_store" \
    PKG_OLD_GEN="$pkg_old_gen" \
    PKG_NEW_GEN="$pkg_new_gen" \
    MOCK_PKG_DIFF="bat: 0.26.1 -> 0.27.0, +761.2 KiB" \
    bash "$HM_PLAN" ervin@lenovo --generation "$pkg_new_gen"
) &&
  [[ $pkg_out == *"Package closure changes:"* ]] &&
  [[ $pkg_out == *"bat: 0.26.1 -> 0.27.0, +761.2 KiB"* ]]; then
  pass "hm-plan reports package closure changes"
else
  fail "hm-plan reports package closure changes" "$pkg_out"
fi

pkg_store_link="$work/pkg-store-link"
ln -s "$pkg_store" "$pkg_store_link"
if pkg_link_out=$(
  HOME="$pkg_home" \
    XDG_STATE_HOME="$pkg_state" \
    NIX_BIN="$work/pkg-diff-nix" \
    HM_STORE_DIR="$pkg_store_link" \
    PKG_OLD_GEN="$pkg_old_gen" \
    PKG_NEW_GEN="$pkg_new_gen" \
    MOCK_PKG_DIFF="bat: 0.26.1 -> 0.27.0, +761.2 KiB" \
    bash "$HM_PLAN" ervin@lenovo --generation "$pkg_new_gen"
) && [[ $pkg_link_out == *"Package closure changes:"* ]]; then
  pass "hm-plan reports package closure changes with symlinked HM_STORE_DIR"
else
  fail "hm-plan reports package closure changes with symlinked HM_STORE_DIR" "$pkg_link_out"
fi

if pkg_empty_out=$(
  HOME="$pkg_home" \
    XDG_STATE_HOME="$pkg_state" \
    NIX_BIN="$work/pkg-diff-nix" \
    HM_STORE_DIR="$pkg_store" \
    PKG_OLD_GEN="$pkg_old_gen" \
    PKG_NEW_GEN="$pkg_new_gen" \
    MOCK_PKG_DIFF="" \
    bash "$HM_PLAN" ervin@lenovo --generation "$pkg_new_gen"
) &&
  [[ $pkg_empty_out == *"Nix reported no package version/size changes."* ]]; then
  pass "hm-plan distinguishes an empty package diff from identical generations"
else
  fail "hm-plan distinguishes an empty package diff from identical generations" "$pkg_empty_out"
fi

if pkg_fail_out=$(
  HOME="$pkg_home" \
    XDG_STATE_HOME="$pkg_state" \
    NIX_BIN="$work/pkg-diff-nix" \
    HM_STORE_DIR="$pkg_store" \
    PKG_OLD_GEN="$pkg_old_gen" \
    PKG_NEW_GEN="$pkg_new_gen" \
    MOCK_PKG_DIFF_FAIL=1 \
    bash "$HM_PLAN" ervin@lenovo --generation "$pkg_new_gen" \
    2>"$work/pkg-diff-err"
) &&
  grep -q 'hm-plan: warning: package closure diff failed; skipping package summary' "$work/pkg-diff-err" &&
  [[ $pkg_fail_out == *"managed path change(s); no files were activated."* ]]; then
  pass "hm-plan warns and keeps path summary when package diff fails"
else
  fail "hm-plan warns and keeps path summary when package diff fails" "$pkg_fail_out $(cat "$work/pkg-diff-err")"
fi

echo
echo "Test results: $passes passed, $failures failed"
((failures == 0))
