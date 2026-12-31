#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

assert_contains() {
  local file="$1" needle="$2"
  grep -Fq -- "$needle" "$file"
}

assert_not_matches() {
  local file="$1" pattern="$2"
  local rc=0
  grep -q -- "$pattern" "$file" || rc=$?
  if [ "$rc" -eq 0 ]; then
    echo "FAIL: unexpected match for '$pattern' in $file" >&2
    exit 1
  elif [ "$rc" -ne 1 ]; then
    echo "FAIL: grep error (exit $rc) checking '$pattern' in $file" >&2
    exit 1
  fi
}

# Cleanup hooks are explicit only.
assert_not_matches "$REPO_ROOT/bin/executable_autostart.sh" 'rmshit.py'
assert_not_matches "$REPO_ROOT/bin/executable_autostart-wl.sh" 'rmshit.py'

# lf file operations never re-evaluate selected names and preserve --.
assert_not_matches "$REPO_ROOT/dot_config/lf/lfrc" 'eval mv\|eval cp'
assert_contains "$REPO_ROOT/dot_config/lf/lfrc" 'mv -iv -- "$x" "$dest"'
assert_contains "$REPO_ROOT/dot_config/lf/lfrc" 'cp -ivr -- "$x" "$dest"'

# LazyGit form values cross the outer shell through a literal heredoc.
assert_contains "$REPO_ROOT/dot_config/lazygit/config.yml.tmpl" '{{ `{{.Form.Remote}}` }}'
assert_contains "$REPO_ROOT/dot_config/lazygit/config.yml.tmpl" "<<'LAZYGIT_ARGS:'"
assert_not_matches "$REPO_ROOT/dot_config/lazygit/config.yml.tmpl" '| quote}}'
chezmoi -S "$REPO_ROOT" execute-template --file dot_config/lazygit/config.yml.tmpl > "$TMP_DIR/lazygit.yml"
REF_REPO="$TMP_DIR/ref-repo"
git init -q "$REF_REPO"
TEST_REMOTES=(
  'origin$(touch${IFS}lazygit-pwn)'
  'origin`touch${IFS}lazygit-pwn`'
  "origin'apostrophe'"
)
TEST_BRANCHES=(
  'feature/$(touch${IFS}lazygit-pwn)'
  'feature/`touch${IFS}lazygit-pwn`'
  "feature/'apostrophe'"
)
mkdir -p "$TMP_DIR/bin"
cat > "$TMP_DIR/bin/fzf" <<'EOF'
#!/bin/sh
printf '%s\n' "$TEST_BRANCH"
EOF
cat > "$TMP_DIR/bin/git" <<'EOF'
#!/bin/sh
if [ "$1" = for-each-ref ]; then exit 0; fi
if [ "$1" = push ]; then
  IFS= read -r interactive_input || exit 1
  [ "$interactive_input" = "interactive-input" ] || exit 1
fi
printf '%s\n' "$@" > "$TMP_DIR/git-args"
EOF
chmod +x "$TMP_DIR/bin/fzf" "$TMP_DIR/bin/git"
test_path="$TMP_DIR/bin:$PATH"
export TMP_DIR
for i in "${!TEST_REMOTES[@]}"; do
  TEST_REMOTE="${TEST_REMOTES[$i]}"
  TEST_BRANCH="${TEST_BRANCHES[$i]}"
  export TEST_REMOTE TEST_BRANCH
  git -C "$REF_REPO" check-ref-format "refs/heads/$TEST_BRANCH"
  git -C "$REF_REPO" check-ref-format "refs/remotes/$TEST_REMOTE/$TEST_BRANCH"
  python3 - "$TMP_DIR/lazygit.yml" "$TMP_DIR/lazygit-command.sh" <<'PY'
import os
import pathlib
import sys
import yaml

config = yaml.safe_load(pathlib.Path(sys.argv[1]).read_text())
command = config["customCommands"][0]["command"]
for placeholder, value in {
    "{{.Form.Remote}}": os.environ["TEST_REMOTE"],
    "{{.Form.PushMode}}": "push",
    "{{.SelectedLocalBranch.Name}}": os.environ["TEST_BRANCH"],
}.items():
    command = command.replace(placeholder, value)
pathlib.Path(sys.argv[2]).write_text(command)
PY
  rm -f "$TMP_DIR/lazygit-pwn"
  lazygit_command="$(cat "$TMP_DIR/lazygit-command.sh")"
  printf 'interactive-input\n' |
    (cd "$TMP_DIR" && PATH="$test_path" bash -c "$lazygit_command") >/dev/null
  [ ! -e "$TMP_DIR/lazygit-pwn" ]
  grep -Fq "$TEST_REMOTE" "$TMP_DIR/git-args"
  grep -Fq "$TEST_BRANCH" "$TMP_DIR/git-args"
done

# Render the real credential templates with hostile values and check their consumers.
assert_not_matches "$REPO_ROOT/.chezmoi.toml.tmpl" '| quote'
assert_not_matches "$REPO_ROOT/dot_config/zsh/env/vars.zsh.tmpl" '| quote'
credential_value="$(python3 - "$TMP_DIR/credential-marker" <<'PY'
import sys

sys.stdout.write(
    "a'apostrophe\"double\\backslash\n"
    "bell\a vertical-tab\v control\x01 $(touch %s) `touch %s` end"
    % (sys.argv[1], sys.argv[1] + "-backtick")
)
PY
)"

render_profile_credentials() {
  local profile="$1"
  local hostname="$profile"
  [ "$profile" = "hetzner" ] && hostname=aslan
  local data
  data="$(python3 - "$profile" "$hostname" "$credential_value" <<'PY'
import json
import sys

profile, hostname, value = sys.argv[1:]
profiles = {"lenovo", "cloudtop", "macbook", "hp", "hetzner"}
assert profile in profiles
print(json.dumps({
    "chezmoi": {
        "hostname": hostname,
        "sourceDir": "/owned/chezmoi-source",
        "osRelease": {"id": "darwin" if profile == "macbook" else "arch"},
    },
    "machine": profile,
    "is_lenovo": profile == "lenovo",
    "is_cloudtop": profile == "cloudtop",
    "is_macbook": profile == "macbook",
    "is_hp": profile == "hp",
    "is_hetzner": profile == "hetzner",
    "is_server": profile == "hetzner",
    "is_linux": profile != "macbook",
    "has_wayland": profile == "lenovo",
    "has_battery": profile in {"lenovo", "macbook", "hp"},
    "openweather_api_key": value,
    "opensubtitles_api_key": value,
    "opensubtitles_username": value,
    "opensubtitles_password": value,
    "tstruct_token": value,
    "gemini_api_key": value,
    "fact_table": value,
}))
PY
)"
  local profile_home="$TMP_DIR/home-$profile" profile_config="$TMP_DIR/config-$profile"
  mkdir -p "$profile_home" "$profile_config"
  HOME="$profile_home" XDG_CONFIG_HOME="$profile_config" \
    chezmoi -S "$REPO_ROOT" execute-template --init --override-data "$data" \
    --file "$REPO_ROOT/.chezmoi.toml.tmpl" > "$TMP_DIR/$profile.toml"
  python3 - "$TMP_DIR/$profile.toml" "$credential_value" "$profile" <<'PY'
import pathlib
import sys
import tomllib

parsed = tomllib.loads(pathlib.Path(sys.argv[1]).read_text())
value, profile = sys.argv[2:]
for key in (
    "openweather_api_key",
    "opensubtitles_api_key",
    "opensubtitles_username",
    "opensubtitles_password",
    "tstruct_token",
    "gemini_api_key",
):
    assert parsed["data"][key] == value, key
assert parsed["data"]["fact_table"] == (value if profile == "cloudtop" else "")
PY
  HOME="$profile_home" XDG_CONFIG_HOME="$profile_config" \
    chezmoi -S "$REPO_ROOT" execute-template --override-data "$data" \
    --file "$REPO_ROOT/dot_config/zsh/env/vars.zsh.tmpl" > "$TMP_DIR/$profile.vars"
  mkdir -p "$TMP_DIR/$profile-values"
  env -i HOME="$profile_home" XDG_CONFIG_HOME="$profile_config" \
    XDG_DATA_HOME="$TMP_DIR/$profile-data" XDG_STATE_HOME="$TMP_DIR/$profile-state" \
    XDG_CACHE_HOME="$TMP_DIR/$profile-cache" XDG_RUNTIME_DIR="$TMP_DIR/$profile-runtime" \
    bash --noprofile --norc -c '
      source "$1"
      printf %s "$OPENSUBTITLES_USERNAME" > "$2/username"
      printf %s "$OPENSUBTITLES_PASSWORD" > "$2/password"
      printf %s "$OPENSUBTITLES_API_KEY" > "$2/api-key"
      printf %s "$TSTRUCT_TOKEN" > "$2/tstruct"
    ' _ "$TMP_DIR/$profile.vars" "$TMP_DIR/$profile-values"
  for key in username password api-key tstruct; do
    cmp -s "$TMP_DIR/$profile-values/$key" <(printf %s "$credential_value")
  done
  [ ! -e "$TMP_DIR/credential-marker" ]
  [ ! -e "$TMP_DIR/credential-marker-backtick" ]
}

for profile in lenovo cloudtop macbook hp hetzner; do
  render_profile_credentials "$profile"
done

# The rendered rebase action maps every mode, preserves fd 3, and handles worktrees.
python3 - "$TMP_DIR/lazygit.yml" "$TMP_DIR/rebase-command-template" <<'PY'
import pathlib
import sys
import yaml

config = yaml.safe_load(pathlib.Path(sys.argv[1]).read_text())
pathlib.Path(sys.argv[2]).write_text(config["customCommands"][1]["command"])
PY

ORIGINAL_PATH="$PATH"
run_rebase_case() (
  local mode="$1" worktree="$2" status="$3" cancel="$4"
  local case_dir="$TMP_DIR/rebase-$mode-$worktree-$status-$cancel"
  mkdir -p "$case_dir/home" "$case_dir/bin"
  local repo="$case_dir/repo" wt="$case_dir/worktree" marker="$case_dir/pwn"
  PATH="$ORIGINAL_PATH" git init -q "$repo"
  HOME="$case_dir/home" PATH="$ORIGINAL_PATH" git -C "$repo" -c user.name=test -c user.email=test@example.invalid -c commit.gpgsign=false commit --allow-empty -qm init
  local base='base/$(touch${IFS}base-pwn)`touch${IFS}base-pwn2`'
  local selected="feature/'\$(touch\${IFS}selected-pwn)\`touch\${IFS}selected-pwn2\`"
  PATH="$ORIGINAL_PATH" git -C "$repo" check-ref-format "refs/heads/$base"
  PATH="$ORIGINAL_PATH" git -C "$repo" check-ref-format "refs/heads/$selected"
  PATH="$ORIGINAL_PATH" git -C "$repo" branch "$base"
  PATH="$ORIGINAL_PATH" git -C "$repo" branch "$selected"
  if [ "$worktree" = 1 ]; then
    PATH="$ORIGINAL_PATH" git -C "$repo" worktree add -q "$wt" "$selected"
  fi

  cat > "$case_dir/bin/fzf" <<'EOF'
#!/bin/sh
cat >/dev/null
case "$*" in
  *"Select base ref"*) [ "${FZF_CANCEL:-0}" = 1 ] || printf '%s\n' "$TEST_BASE" ;;
  *) [ "${FZF_CANCEL:-0}" = 1 ] || printf '%s\n' "$TEST_SELECTED" ;;
esac
EOF
  cat > "$case_dir/bin/git" <<'EOF'
#!/bin/sh
set -eu
case "$1" in
  for-each-ref) exit 0 ;;
  show-ref) exit 1 ;;
  symbolic-ref) cat "$STUB_DIR/current" ;;
  rev-parse)
    if [ "${2:-}" = "--show-toplevel" ]; then printf '%s\n' "$TEST_REPO"; else printf 'deadbeef\n'; fi
    ;;
  worktree)
    if [ "${WORKTREE_MODE:-0}" = 1 ]; then
      printf 'worktree %s\nHEAD deadbeef\nbranch refs/heads/%s\n\n' "$TEST_WORKTREE" "$TEST_SELECTED"
    fi
    ;;
  rebase)
    {
      printf 'cwd=%s\n' "$PWD"
      printf 'arg=%s\n' "$@"
    } > "$STUB_DIR/rebase"
    interactive=0
    for arg in "$@"; do [ "$arg" = -i ] && interactive=1; done
    if [ "$interactive" = 1 ]; then
      "$GIT_EDITOR" "$STUB_DIR/todo"
    else
      IFS= read -r line || true
      printf '%s\n' "$line" > "$STUB_DIR/git-stdin"
    fi
    if [ "$WORKTREE_MODE" = 0 ] && [ "$REBASE_STATUS" = 0 ]; then
      printf '%s\n' "$TEST_SELECTED" > "$STUB_DIR/current"
    fi
    exit "$REBASE_STATUS"
    ;;
  checkout|switch)
    printf '%s\n' "$1 $2" > "$STUB_DIR/restore"
    printf '%s\n' "$2" > "$STUB_DIR/current"
    ;;
esac
EOF
  cat > "$case_dir/bin/editor" <<'EOF'
#!/bin/sh
IFS= read -r line || true
printf '%s\n' "$line" > "$STUB_DIR/editor-stdin"
printf '%s\n' "$PWD" > "$STUB_DIR/editor-cwd"
EOF
  chmod +x "$case_dir/bin/fzf" "$case_dir/bin/git" "$case_dir/bin/editor"
  printf '%s\n' current > "$case_dir/current"
  cp "$case_dir/current" "$case_dir/bin/current"
  local command
  command="$(python3 - "$TMP_DIR/rebase-command-template" "$base" "$selected" "$mode" <<'PY'
import pathlib
import sys

path, base, selected, mode = sys.argv[1:]
command = pathlib.Path(path).read_text()
for placeholder, value in {
    "{{.Form.Base}}": base,
    "{{.SelectedLocalBranch.Name}}": selected,
    "{{.Form.RebaseMode}}": mode,
}.items():
    command = command.replace(placeholder, value)
print(command, end="")
PY
)"
  export PATH="$case_dir/bin:$PATH" STUB_DIR="$case_dir" TEST_REPO="$repo" TEST_WORKTREE="$wt"
  export TEST_BASE="$base" TEST_SELECTED="$selected" WORKTREE_MODE="$worktree" REBASE_STATUS="$status"
  if [ "$cancel" = 1 ]; then export FZF_CANCEL=1; else unset FZF_CANCEL; fi
  export GIT_EDITOR="$case_dir/bin/editor"
  if [ "$worktree" = 1 ]; then
    mkdir -p "$wt"
  fi
  set +e
  printf 'git-input\nP' | (cd "$repo" && bash -c "$command") > "$case_dir/output" 2>&1
  local actual_status=$?
  set -e
  if [ "$cancel" = 1 ]; then
    [ "$actual_status" -eq 0 ]
    [ ! -e "$case_dir/rebase" ]
  elif [ "$status" = 0 ]; then
    [ "$actual_status" -eq 0 ]
    grep -Fxq 'arg=rebase' "$case_dir/rebase"
    grep -Fxq "arg=$base" "$case_dir/rebase"
    case "$mode" in
      rebase) ;;
      'rebase --autostash') grep -Fxq 'arg=--autostash' "$case_dir/rebase" ;;
      'rebase --autostash --update-refs')
        grep -Fxq 'arg=--autostash' "$case_dir/rebase"
        grep -Fxq 'arg=--update-refs' "$case_dir/rebase"
        ;;
      'rebase -i --autostash')
        grep -Fxq 'arg=-i' "$case_dir/rebase"
        grep -Fxq 'arg=--autostash' "$case_dir/rebase"
        ;;
    esac
    if [ "$worktree" = 1 ]; then
      grep -Fxq "cwd=$wt" "$case_dir/rebase"
      [ ! -e "$case_dir/restore" ]
    else
      grep -Fxq "arg=$selected" "$case_dir/rebase"
      grep -Fxq 'checkout current' "$case_dir/restore"
    fi
    if [ "$mode" = 'rebase -i --autostash' ]; then
      grep -Fxq git-input "$case_dir/editor-stdin"
    else
      grep -Fxq git-input "$case_dir/git-stdin"
    fi
    grep -Fxq current "$case_dir/current"
  else
    [ "$actual_status" -eq 1 ]
    grep -Fxq git-input "$case_dir/git-stdin"
  fi
  [ ! -e "$marker" ]
  [ ! -e "$TMP_DIR/base-pwn" ]
  [ ! -e "$TMP_DIR/base-pwn2" ]
  [ ! -e "$TMP_DIR/selected-pwn" ]
  [ ! -e "$TMP_DIR/selected-pwn2" ]
)

for mode in 'rebase' 'rebase --autostash' 'rebase --autostash --update-refs' 'rebase -i --autostash'; do
  run_rebase_case "$mode" 0 0 0
  run_rebase_case "$mode" 1 0 0
done
run_rebase_case 'rebase' 0 1 0
run_rebase_case 'rebase' 0 0 1

# System deployment failures propagate through the rendered hook.
chezmoi -S "$REPO_ROOT" execute-template \
  --override-data '{"is_linux":true,"is_hetzner":false,"is_macbook":false,"is_arch":false}' \
  --file run_after_system-deploy.sh.tmpl > "$TMP_DIR/deploy.sh"
mkdir -p "$TMP_DIR/source/system/etc/test" "$TMP_DIR/target/etc/test" "$TMP_DIR/fail-bin"
printf new > "$TMP_DIR/source/system/etc/test/new.conf"
printf old > "$TMP_DIR/target/etc/test/new.conf"
printf '#!/bin/sh\nexit 1\n' > "$TMP_DIR/fail-bin/install"
chmod +x "$TMP_DIR/fail-bin/install"
if PATH="$TMP_DIR/fail-bin:$PATH" SYSTEM_SOURCE_DIR="$TMP_DIR/source" SYSTEM_TARGET_DIR="$TMP_DIR/target" bash "$TMP_DIR/deploy.sh" >/dev/null 2>&1; then
  exit 1
fi

printf same > "$TMP_DIR/source/system/etc/test/same.conf"
printf same > "$TMP_DIR/target/etc/test/same.conf"
chmod 600 "$TMP_DIR/target/etc/test/same.conf"
printf '#!/bin/sh\nexit 1\n' > "$TMP_DIR/fail-bin/chmod"
chmod +x "$TMP_DIR/fail-bin/chmod"
if PATH="$TMP_DIR/fail-bin:$PATH" SYSTEM_SOURCE_DIR="$TMP_DIR/source" SYSTEM_TARGET_DIR="$TMP_DIR/target" bash "$TMP_DIR/deploy.sh" >/dev/null 2>&1; then
  exit 1
fi

if [ "$(id -u)" -eq 0 ]; then
  printf '#!/bin/sh\nexit 0\n' > "$TMP_DIR/fail-bin/chmod"
  printf '#!/bin/sh\nexit 1\n' > "$TMP_DIR/fail-bin/chown"
  chmod +x "$TMP_DIR/fail-bin/chmod" "$TMP_DIR/fail-bin/chown"
  if PATH="$TMP_DIR/fail-bin:$PATH" SYSTEM_SOURCE_DIR="$TMP_DIR/source" SYSTEM_TARGET_DIR="$TMP_DIR/target" bash "$TMP_DIR/deploy.sh" >/dev/null 2>&1; then
    exit 1
  fi
fi

chezmoi -S "$REPO_ROOT" execute-template \
  --override-data '{"is_linux":true,"is_hetzner":true,"is_macbook":false,"is_arch":false}' \
  --file run_after_system-deploy.sh.tmpl > "$TMP_DIR/deploy-hetzner.sh"
mkdir -p "$TMP_DIR/hetzner-source/system/etc/test" "$TMP_DIR/hetzner-target/etc/systemd/system/transmission.service.d"
printf new > "$TMP_DIR/hetzner-source/system/etc/test/new.conf"
printf '#!/bin/sh\nexit 0\n' > "$TMP_DIR/fail-bin/chmod"
chmod +x "$TMP_DIR/fail-bin/chmod"
printf stale > "$TMP_DIR/hetzner-target/etc/systemd/system/transmission.service.d/override.conf"
printf '#!/bin/sh\nexit 1\n' > "$TMP_DIR/fail-bin/rm"
chmod +x "$TMP_DIR/fail-bin/rm"
hetzner_output="$(PATH="$TMP_DIR/fail-bin:$PATH" SYSTEM_SOURCE_DIR="$TMP_DIR/hetzner-source" SYSTEM_TARGET_DIR="$TMP_DIR/hetzner-target" bash "$TMP_DIR/deploy-hetzner.sh" 2>&1)"
grep -q 'owned by archnet-cfg' <<< "$hetzner_output"
[ -f "$TMP_DIR/hetzner-target/etc/systemd/system/transmission.service.d/override.conf" ]
[ ! -e "$TMP_DIR/hetzner-target/etc/test/new.conf" ]

# Qtile and hook fixes are structural and keep the safe state boundary.
assert_contains "$REPO_ROOT/dot_config/qtile/modules/functions.py" 'groups = list(qtile.groups)'
assert_contains "$REPO_ROOT/dot_config/qtile/modules/hooks/misc.py" 'os.makedirs(state_dir, exist_ok=True)'
assert_contains "$REPO_ROOT/dot_config/qtile/modules/hooks/misc.py" 'subprocess.Popen(["run_wall_wl.sh", wallpaper, "all"])'
assert_not_matches "$REPO_ROOT/dot_config/qtile/modules/hooks/misc.py" '"run_wall_wl.sh", "rand", "all"'
assert_not_matches "$REPO_ROOT/dot_config/qtile/modules/hooks/apps.py" 'autostart-wl_pids\|signal.SIGKILL'
rofi_layout_path="$REPO_ROOT/dot_config/qtile/scripts/executable_rofi_layout.py"
[ -f "$rofi_layout_path" ] || rofi_layout_path="$REPO_ROOT/dot_config/qtile/scripts/rofi_layout.py"
assert_not_matches "$rofi_layout_path" 'settings.json\|\.values()\|print(group_layouts)'
assert_not_matches "$REPO_ROOT/dot_config/nvim/lua/config/autocmds.lua" 'rm indent.log'

# Read-only tmux inspector flags remain explicit.
assert_contains "$REPO_ROOT/dot_pi/private_agent/extensions/subagent-tmux-inspector.ts" '"--allow-steer"'
assert_contains "$REPO_ROOT/dot_pi/private_agent/extensions/subagent-tmux-inspector.ts" '"--allow-stop"'

# Security regressions: lazygit clipboard, SSH Match originalhost ordering, git allowed_signers.
python3 - "$TMP_DIR/lazygit.yml" <<'PY'
import pathlib
import re
import sys
import yaml

config = yaml.safe_load(pathlib.Path(sys.argv[1]).read_text())
cmd = config["os"]["copyToClipboardCmd"]
assert "$(printf {{text}}" not in cmd, f"command substitution injection in copyToClipboardCmd: {cmd}"
assert not re.search(r"sh\s+-c\s+'[^']*\{\{text\}\}[^']*'", cmd), (
    f"single-quoted sh -c interpolates {{text}}: {cmd}"
)
PY

python3 - "$REPO_ROOT/private_dot_ssh/config.d/archnet" <<'PY'
import pathlib
import re
import sys

text = pathlib.Path(sys.argv[1]).read_text()
match_m = re.search(r"(?im)^\s*match\s+originalhost\s+archnet\b", text)
host_m = re.search(r"(?im)^\s*host\s+archnet\b", text)
assert match_m is not None, "missing 'Match originalhost archnet'"
assert host_m is not None, "missing 'Host archnet'"
assert match_m.start() < host_m.start(), "'Match originalhost archnet' must precede 'Host archnet'"
PY

# Keep the managed includes and isolate the test from local SSH config.
mkdir "$TMP_DIR/ssh-includes"
cp "$REPO_ROOT/private_dot_ssh/config.d/"{archnet,hetzner,lenovo} "$TMP_DIR/ssh-includes/"
chezmoi -S "$REPO_ROOT" execute-template --file "$REPO_ROOT/private_dot_ssh/config.d/github.com.tmpl" > "$TMP_DIR/ssh-includes/github.com"
{
  printf 'IgnoreUnknown UseKeychain\nInclude "%s/ssh-includes/*"\n' "$TMP_DIR"
  sed '/^Include /d' "$REPO_ROOT/private_dot_ssh/config"
} > "$TMP_DIR/ssh-config"
ssh -GT -F "$TMP_DIR/ssh-config" hetzner > "$TMP_DIR/ssh-effective"
assert_contains "$TMP_DIR/ssh-effective" 'controlmaster auto'
assert_contains "$TMP_DIR/ssh-effective" 'controlpersist 3600'
assert_contains "$TMP_DIR/ssh-effective" 'serveraliveinterval 15'
assert_contains "$TMP_DIR/ssh-effective" 'serveralivecountmax 3'
grep -Eq '^controlpath .*/\.ssh/cm/[0-9a-f]{40}$' "$TMP_DIR/ssh-effective"
# Leave room for OpenSSH's 17-byte temporary suffix and the final NUL on macOS.
LC_ALL=C awk '/^controlpath / {exit length(substr($0, 13)) > 86}' "$TMP_DIR/ssh-effective"

assert_no_ssh_master() {
  ssh -GT -F "$TMP_DIR/ssh-config" "$@" > "$TMP_DIR/ssh-unshared"
  grep -Fxq 'controlmaster false' "$TMP_DIR/ssh-unshared"
  grep -Fxq 'controlpersist no' "$TMP_DIR/ssh-unshared"
  if grep '^controlpath ' "$TMP_DIR/ssh-unshared" | grep -Fxqv 'controlpath none'; then
    echo "This destination must authenticate on its own connection" >&2
    exit 1
  fi
}
assert_no_ssh_master hetzner-rescue
for git_host in github.com gist.github.com ssh.github.com; do
  assert_no_ssh_master "$git_host"
  assert_no_ssh_master -o "HostName=$git_host" git-alias
done

bash "$REPO_ROOT/nix/scripts/qtile-vnc.sh" connect > "$TMP_DIR/qtile-connect"
assert_contains "$TMP_DIR/qtile-connect" 'ssh -S none -N -L '

python3 - "$REPO_ROOT/dot_config/git/allowed_signers" <<'PY'
import pathlib
import sys

valid_types = ("ssh-rsa", "ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")
lines = [l.strip() for l in pathlib.Path(sys.argv[1]).read_text().splitlines() if l.strip() and not l.strip().startswith("#")]
assert lines, "allowed_signers must not be empty"
for idx, line in enumerate(lines, 1):
    fields = line.split()
    assert len(fields) >= 3, f"line {idx} missing key type prefix: {line}"
    assert fields[1] in valid_types, f"line {idx} invalid key type {fields[1]!r}"
assert lines[0].split()[1] == "ssh-rsa", f"line 1 must declare ssh-rsa key type: {lines[0]}"
PY

# Zsh tmux guards tolerate a stale $TMUX (dead server or missing tmux binary).
chezmoi -S "$REPO_ROOT" execute-template \
  --override-data '{"is_cloudtop":false,"is_macbook":false,"is_server":false}' \
  --file "$REPO_ROOT/dot_config/zsh/rc/misc.zsh.tmpl" >"$TMP_DIR/zsh-misc.zsh"
chezmoi -S "$REPO_ROOT" execute-template \
  --override-data '{"is_cloudtop":false,"is_macbook":false,"is_server":false}' \
  --file "$REPO_ROOT/dot_config/zsh/rc/keys.zsh.tmpl" >"$TMP_DIR/zsh-keys.zsh"
chezmoi -S "$REPO_ROOT" execute-template \
  --override-data '{"is_cloudtop":false,"is_macbook":false,"is_server":false}' \
  --file "$REPO_ROOT/dot_config/zsh/env/functions.zsh.tmpl" >"$TMP_DIR/zsh-functions.zsh"

mkdir -p "$TMP_DIR/tmux-dead-bin" "$TMP_DIR/tmux-live-bin" "$TMP_DIR/no-tmux-bin"
cat >"$TMP_DIR/tmux-dead-bin/tmux" <<'EOF'
#!/bin/sh
echo "no server running on /tmp/tmux-test/default" >&2
exit 1
EOF
cat >"$TMP_DIR/tmux-dead-bin/ssh" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >"$SSH_LOG"
EOF
cat >"$TMP_DIR/tmux-live-bin/tmux" <<'EOF'
#!/bin/sh
case "$1" in
  display-message) printf 'archnet\n' ;;
  clearhist) printf 'clearhist\n' >>"$TMUX_LOG" ;;
esac
EOF
cp "$TMP_DIR/tmux-dead-bin/ssh" "$TMP_DIR/tmux-live-bin/ssh"
chmod +x "$TMP_DIR/tmux-dead-bin/tmux" "$TMP_DIR/tmux-dead-bin/ssh" \
  "$TMP_DIR/tmux-live-bin/tmux" "$TMP_DIR/tmux-live-bin/ssh"

ZSH_BIN="$(command -v zsh)"
for tmux_path in "$TMP_DIR/tmux-dead-bin" "$TMP_DIR/no-tmux-bin"; do
  rm -f "$TMP_DIR/ssh-dead.log" "$TMP_DIR/zle-dead.log" "$TMP_DIR/zsh-tmux.err"
  TERM=xterm PATH="$tmux_path" TMUX="/tmp/tmux-test/default,99999,0" \
    SSH_LOG="$TMP_DIR/ssh-dead.log" ZLE_LOG="$TMP_DIR/zle-dead.log" \
    "$ZSH_BIN" -f -c '
      source "$1"
      source "$2"
      clear_terminal >/dev/null || exit 1
      bindkey() { :; }
      zle() { [[ "$1" == "clear-screen" ]] && printf "cleared\n" >>"$ZLE_LOG"; }
      source "$3"
      _clear_screen_and_tmux || exit 1
    ' _ "$TMP_DIR/zsh-misc.zsh" "$TMP_DIR/zsh-functions.zsh" "$TMP_DIR/zsh-keys.zsh" \
    2>"$TMP_DIR/zsh-tmux.err"
  [ ! -s "$TMP_DIR/zsh-tmux.err" ]
  [ ! -e "$TMP_DIR/ssh-dead.log" ]
  grep -Fxq 'cleared' "$TMP_DIR/zle-dead.log"
done

rm -f "$TMP_DIR/ssh-live.log" "$TMP_DIR/tmux-live.log" "$TMP_DIR/zle-live.log" "$TMP_DIR/zsh-tmux-live.err"
TERM=xterm PATH="$TMP_DIR/tmux-live-bin" TMUX="/tmp/tmux-test/default,12345,0" \
  SSH_LOG="$TMP_DIR/ssh-live.log" TMUX_LOG="$TMP_DIR/tmux-live.log" ZLE_LOG="$TMP_DIR/zle-live.log" \
  "$ZSH_BIN" -f -c '
    source "$1"
    source "$2"
    clear_terminal >/dev/null || exit 1
    bindkey() { :; }
    zle() { [[ "$1" == "clear-screen" ]] && printf "cleared\n" >>"$ZLE_LOG"; }
    source "$3"
    _clear_screen_and_tmux || exit 1
  ' _ "$TMP_DIR/zsh-misc.zsh" "$TMP_DIR/zsh-functions.zsh" "$TMP_DIR/zsh-keys.zsh" \
  2>"$TMP_DIR/zsh-tmux-live.err"
[ ! -s "$TMP_DIR/zsh-tmux-live.err" ]
grep -Fxq 'archnet' "$TMP_DIR/ssh-live.log"
[ "$(wc -l <"$TMP_DIR/tmux-live.log")" -eq 2 ]
grep -Fxq 'cleared' "$TMP_DIR/zle-live.log"

echo "PASS: audit finding regression checks"
