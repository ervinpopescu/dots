# shellcheck shell=bash
# Control the headless Qtile session (nix/home/profiles/qtile-vnc.nix).

runtime="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export XDG_RUNTIME_DIR="$runtime"
dir="$runtime/qtile-vnc"
default_size=1920x1080
units=(qtile-vnc.service qtile-vnc-keyboard.service qtile-vnc-server.service)

usage() {
  cat <<'EOF'
Usage: qtile-vnc COMMAND

Session
  start [WxH]             Start the session (default size 1920x1080)
  stop                    Stop the session and close all its windows
  status                  Show the state, the size and the focused window
  resize WxH              Change the size
  log [LINES]             Show the end of the Qtile log
  connect                 Show how to connect a VNC client over SSH

Look
  screenshot FILE|-       Write a PNG image to FILE or to standard output
  windows                 List the windows as JSON

Act (coordinates are pixels from the top left corner)
  run COMMAND [ARGS...]   Start a program in the session
  type TEXT               Type text into the focused window
  key COMBO...            Press keys, for example: super+Return ctrl+shift+c
  click X Y [BUTTON]      Click (1 left, 2 middle, 3 right)
  move X Y                Move the pointer
  drag X1 Y1 X2 Y2        Drag with the left button
  scroll X Y up|down [N]  Turn the mouse wheel N steps (default 3)
  cmd ARGS...             Run `qtile cmd-obj ARGS` in the session
EOF
}

die() {
  echo "qtile-vnc: $*" >&2
  exit 1
}

need() { # need COUNT ARGS...: at least COUNT arguments
  local count=$1
  shift
  (($# >= count)) || die "missing argument, see: qtile-vnc help"
}

int_in_range() { # int_in_range VALUE MIN MAX
  local value=$1 min=$2 max=$3 stripped
  [[ $value =~ ^[0-9]+$ ]] || die "not a number: $value"
  ((${#value} <= 10)) || die "number out of range: $value"
  stripped="${value#"${value%%[!0]*}"}"
  stripped="${stripped:-0}"
  ((stripped >= min && stripped <= max)) || die "number out of range: $value"
}

check_size() {
  [[ $1 =~ ^[1-9][0-9]{2,3}x[1-9][0-9]{2,3}$ ]] || die "not a size: $1"
}

shell_join() {
  local arg out=""
  for arg in "$@"; do
    out+="'${arg//\'/\'\\\'\'}' "
  done
  printf '%s' "${out% }"
}

qtile_cmd() {
  timeout 15 qtile cmd-obj -s "$dir/ipc" "$@"
}

unit_states() {
  systemctl --user is-active "${units[@]}" || true
}

vnc_ready() {
  [[ -S $dir/vnc ]] || return 1
  python3 -c '
import socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
    sock.settimeout(0.5)
    sock.connect(sys.argv[1])
' "$dir/vnc" 2>/dev/null
}

wait_units() {
  local states deadline=$((SECONDS + ${QTILE_VNC_START_TIMEOUT:-10}))
  while :; do
    states="$(unit_states)"
    case "$states" in
      *failed*) die "a session unit failed: ${states//$'\n'/ }" ;;
    esac
    if [[ $states == $'active\nactive\nactive' ]] && vnc_ready; then
      return 0
    fi
    ((SECONDS < deadline)) || break
    sleep 0.2
  done
  if [[ $states == $'active\nactive\nactive' ]]; then
    die "the VNC socket did not accept a connection: ${states//$'\n'/ }"
  fi
  die "session units did not become active: ${states//$'\n'/ }"
}

session() {
  systemctl --user is-active --quiet qtile-vnc.service ||
    die "the session does not run, start it with: qtile-vnc start"
  [[ -r $dir/env ]] || die "session environment file is missing: $dir/env"
  WAYLAND_DISPLAY=""
  # shellcheck disable=SC1091 # written by _ready
  source "$dir/env"
  [[ -n $WAYLAND_DISPLAY ]] || die "WAYLAND_DISPLAY is not set in $dir/env"
  export WAYLAND_DISPLAY
}

show_status() {
  local raw focused="" win_json
  local -a states
  raw="$(unit_states)"
  mapfile -t states <<<"$raw"
  echo "session, keyboard, VNC: ${states[*]}"
  if [[ ${states[0]:-} != active ]]; then
    die "the session does not run, start it with: qtile-vnc start"
  fi
  session
  qtile_cmd -o cmd -f get_screens |
    jq -r '.[] | "size: \(.width)x\(.height), group: \(.group)"'
  if win_json="$(qtile_cmd -o window -f info 2>/dev/null)"; then
    focused="$(jq -r 'if type == "object" then "\(.id) \(.wm_class | if type == "array" then (.[0] // "") else (. // "") end) \(.name // "")" else empty end' <<<"$win_json" 2>/dev/null || true)"
  fi
  echo "focused: ${focused:-none}"
  qtile_cmd -o cmd -f windows | jq -r '"windows: \(length)"'
  [[ ${states[*]} == "active active active" ]] || exit 1
}

pointer() {
  session
  timeout 20 vncdo -s "$dir/vnc" "$@" || die "the VNC server did not answer"
}

resize() {
  check_size "$1"
  timeout 15 wlr-randr --output HEADLESS-1 --custom-mode "$1"
  local i
  for ((i = 0; i < 25; i++)); do
    [[ $(qtile_cmd -o cmd -f get_screens |
      jq -r '.[0] | "\(.width)x\(.height)"') == "$1" ]] && return
    sleep 0.2
  done
  die "Qtile did not accept the size $1"
}

press() {
  local combo=$1 part args=() release=()
  local -a parts
  [[ -n $combo && $combo != +* && $combo != *+ && $combo != *++* ]] ||
    die "not a key: $combo"
  IFS=+ read -ra parts <<<"$combo"
  for part in "${parts[@]:0:${#parts[@]}-1}"; do
    case "${part,,}" in
      super | mod4 | win | logo) part=logo ;;
      ctrl | control) part=ctrl ;;
      alt | mod1) part=alt ;;
      shift) ;;
      altgr) part=altgr ;;
      *) die "not a modifier: $part" ;;
    esac
    args+=(-M "$part")
    release=(-m "$part" "${release[@]}")
  done
  timeout 15 wtype "${args[@]}" -k "${parts[-1]}" "${release[@]}"
}

command="${1:-help}"
(($#)) && shift

case "$command" in
  start)
    size="${1:-}"
    [[ -z $size ]] || check_size "$size"
    if ! systemctl --user start "${units[@]}"; then
      start_states="$(unit_states)"
      die "could not start the session: ${start_states//$'\n'/ }"
    fi
    wait_units
    # A separate process keeps "exit on error" active inside the resize.
    if [[ -n $size ]] && ! "$BASH" "$0" resize "$size"; then
      start_states="$(unit_states)"
      die "the session runs, but the size is not set: ${start_states//$'\n'/ }"
    fi
    show_status
    ;;
  stop) systemctl --user stop qtile-vnc.service ;;
  status) show_status ;;
  resize)
    need 1 "$@"
    check_size "$1"
    session
    resize "$1"
    ;;
  log)
    lines="${1:-40}"
    int_in_range "$lines" 0 100000
    tail -n "$((10#$lines))" "${XDG_DATA_HOME:-$HOME/.local/share}/qtile/qtile.log"
    ;;
  connect)
    host="$(uname -n)"
    cat <<EOF
On your computer, forward the VNC socket and keep this command open:
  ssh -S none -N -L 127.0.0.1:5901:$dir/vnc $host
Then connect TigerVNC (Screen Sharing of macOS needs a password and fails):
  Linux: vncviewer 127.0.0.1::5901
  macOS: open -a TigerVNC --args 127.0.0.1::5901
EOF
    ;;
  screenshot)
    need 1 "$@"
    session
    timeout 15 grim -- "$1"
    ;;
  windows)
    session
    qtile_cmd -o cmd -f windows
    ;;
  run)
    need 1 "$@"
    session
    pid="$(qtile_cmd -o cmd -f spawn -a "$(shell_join "$@")")"
    ((pid > 0)) || die "cannot start: $*"
    echo "$pid"
    ;;
  type)
    need 1 "$@"
    session
    timeout 15 wtype -- "$*"
    ;;
  key)
    need 1 "$@"
    session
    for combo in "$@"; do press "$combo"; done
    ;;
  click)
    need 2 "$@"
    int_in_range "$1" 0 9999
    int_in_range "$2" 0 9999
    int_in_range "${3:-1}" 1 8
    # The pause lets the window see the new pointer before the click.
    pointer move "$((10#$1))" "$((10#$2))" pause 0.2 click "$((10#${3:-1}))" pause 0.1
    ;;
  move)
    need 2 "$@"
    int_in_range "$1" 0 9999
    int_in_range "$2" 0 9999
    pointer move "$((10#$1))" "$((10#$2))" pause 0.2
    ;;
  drag)
    need 4 "$@"
    int_in_range "$1" 0 9999
    int_in_range "$2" 0 9999
    int_in_range "$3" 0 9999
    int_in_range "$4" 0 9999
    x1=$((10#$1))
    y1=$((10#$2))
    x2=$((10#$3))
    y2=$((10#$4))
    # The `drag` command of vncdo needs a pause for each pixel; ten steps are
    # enough for a program to see a drag.
    steps=()
    for ((i = 1; i <= 10; i++)); do
      steps+=(move "$((x1 + (x2 - x1) * i / 10))" "$((y1 + (y2 - y1) * i / 10))" pause 0.02)
    done
    pointer move "$x1" "$y1" pause 0.2 mousedown 1 "${steps[@]}" mouseup 1 pause 0.1
    ;;
  scroll)
    need 3 "$@"
    int_in_range "$1" 0 9999
    int_in_range "$2" 0 9999
    int_in_range "${4:-3}" 1 100
    case "$3" in
      up) button=4 ;;
      down) button=5 ;;
      *) die "not a direction: $3" ;;
    esac
    count=$((10#${4:-3}))
    steps=()
    for ((i = 0; i < count; i++)); do steps+=(click "$button"); done
    pointer move "$((10#$1))" "$((10#$2))" pause 0.2 "${steps[@]}" pause 0.1
    ;;
  cmd)
    session
    qtile_cmd "$@"
    ;;
  _prepare)
    # Use a clean, writable copy of the installed configuration: old files in
    # ~/.config/qtile cannot shadow modules, and changes made in this session
    # do not reach the real desktop. Never copy github_token (a secret symlink).
    source_dir="${XDG_STATE_HOME:-$HOME/.local/state}/nix/profiles/home-manager/home-files/.config/qtile"
    [[ -d $source_dir ]] || die "no Qtile configuration in $source_dir"
    rm -rf "$dir/config"
    mkdir -p "$dir/config"
    shopt -s dotglob nullglob
    for entry in "$source_dir"/*; do
      [[ ${entry##*/} == github_token ]] && continue
      cp -RL -- "$entry" "$dir/config/"
    done
    shopt -u dotglob nullglob
    chmod -R u+w "$dir/config"
    [[ -f $dir/config/config.py ]] || die "no Qtile configuration in $source_dir"
    ;;
  _ready)
    for ((i = 0; i < 150; i++)); do
      display="$(qtile_cmd -o core -f info 2>/dev/null | jq -r '.display_name // empty' || true)"
      [[ -n $display ]] && break
      if [[ -n ${MAINPID:-} ]] && ! kill -0 "$MAINPID" 2>/dev/null; then
        die "Qtile stopped before it was ready, see: qtile-vnc log"
      fi
      sleep 0.2
    done
    [[ -n ${display:-} ]] || die "Qtile did not start, see: qtile-vnc log"
    tmp_env="$(mktemp "$dir/.env.XXXXXX")"
    printf 'WAYLAND_DISPLAY=%s\n' "$display" >"$tmp_env"
    mv -f "$tmp_env" "$dir/env"
    export WAYLAND_DISPLAY="$display"
    resize "$default_size"
    ;;
  help | -h | --help) usage ;;
  *)
    usage >&2
    exit 2
    ;;
esac
