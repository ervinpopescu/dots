# shellcheck shell=bash
# Control the headless Qtile session (nix/home/profiles/qtile-vnc.nix).

runtime="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export XDG_RUNTIME_DIR="$runtime"
dir="$runtime/qtile-vnc"
default_size=1920x1080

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
  run COMMAND             Start a program in the session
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

number() {
  local value
  for value in "$@"; do
    [[ $value =~ ^[0-9]+$ ]] || die "not a number: $value"
  done
}

qtile_cmd() {
  qtile cmd-obj -s "$dir/ipc" "$@"
}

session() {
  systemctl --user is-active --quiet qtile-vnc.service ||
    die "the session does not run, start it with: qtile-vnc start"
  # shellcheck disable=SC1091 # written by _ready
  source "$dir/env"
  export WAYLAND_DISPLAY
}

pointer() {
  session
  timeout 20 vncdo -s "$dir/vnc" "$@" || die "the VNC server did not answer"
}

resize() {
  [[ $1 =~ ^[1-9][0-9]{2,3}x[1-9][0-9]{2,3}$ ]] || die "not a size: $1"
  wlr-randr --output HEADLESS-1 --custom-mode "$1"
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
  IFS=+ read -ra parts <<<"$combo"
  ((${#parts[@]})) || die "not a key: $combo"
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
  wtype "${args[@]}" -k "${parts[-1]}" "${release[@]}"
}

command="${1:-help}"
(($#)) && shift

case "$command" in
  start)
    size="${1:-}"
    systemctl --user start qtile-vnc.service
    if [[ -n $size ]]; then
      session
      resize "$size"
    fi
    "$0" status
    ;;
  stop) systemctl --user stop qtile-vnc.service ;;
  status)
    session
    systemctl --user is-active qtile-vnc.service qtile-vnc-keyboard.service \
      qtile-vnc-server.service | paste -sd ' ' | sed 's/^/session, keyboard, VNC: /'
    qtile_cmd -o cmd -f get_screens |
      jq -r '.[] | "size: \(.width)x\(.height), group: \(.group)"'
    qtile_cmd -o cmd -f windows | jq -r '"windows: \(length)"'
    ;;
  resize)
    need 1 "$@"
    session
    resize "$1"
    ;;
  log) tail -n "${1:-40}" "${XDG_DATA_HOME:-$HOME/.local/share}/qtile/qtile.log" ;;
  connect)
    host="$(uname -n)"
    cat <<EOF
On your computer, forward the VNC socket and keep this command open:
  ssh -N -L 127.0.0.1:5901:$dir/vnc $host
Then connect TigerVNC (Screen Sharing of macOS needs a password and fails):
  Linux: vncviewer 127.0.0.1::5901
  macOS: open -a TigerVNC --args 127.0.0.1::5901
EOF
    ;;
  screenshot)
    need 1 "$@"
    session
    grim "$1"
    ;;
  windows)
    session
    qtile_cmd -o cmd -f windows
    ;;
  run)
    need 1 "$@"
    session
    pid="$(qtile_cmd -o cmd -f spawn -a "$*")"
    ((pid > 0)) || die "cannot start: $*"
    echo "$pid"
    ;;
  type)
    need 1 "$@"
    session
    wtype -- "$*"
    ;;
  key)
    need 1 "$@"
    session
    for combo in "$@"; do press "$combo"; done
    ;;
  click)
    need 2 "$@"
    number "$1" "$2" "${3:-1}"
    # The pause lets the window see the new pointer before the click.
    pointer move "$1" "$2" pause 0.2 click "${3:-1}" pause 0.1
    ;;
  move)
    need 2 "$@"
    number "$1" "$2"
    pointer move "$1" "$2" pause 0.2
    ;;
  drag)
    need 4 "$@"
    number "$@"
    # The `drag` command of vncdo needs a pause for each pixel; ten steps are
    # enough for a program to see a drag.
    steps=()
    for ((i = 1; i <= 10; i++)); do
      steps+=(move "$(($1 + ($3 - $1) * i / 10))" "$(($2 + ($4 - $2) * i / 10))" pause 0.02)
    done
    pointer move "$1" "$2" pause 0.2 mousedown 1 "${steps[@]}" mouseup 1 pause 0.1
    ;;
  scroll)
    need 3 "$@"
    number "$1" "$2" "${4:-3}"
    case "$3" in
      up) button=4 ;;
      down) button=5 ;;
      *) die "not a direction: $3" ;;
    esac
    steps=()
    for ((i = 0; i < ${4:-3}; i++)); do steps+=(click "$button"); done
    pointer move "$1" "$2" pause 0.2 "${steps[@]}" pause 0.1
    ;;
  cmd)
    session
    qtile_cmd "$@"
    ;;
  _prepare)
    # Use a clean, writable copy of the installed configuration: old files in
    # ~/.config/qtile cannot shadow modules, and changes made in this session
    # do not reach the real desktop.
    source_dir="${XDG_STATE_HOME:-$HOME/.local/state}/nix/profiles/home-manager/home-files/.config/qtile"
    # A missing secret is a dangling link; Qtile runs without it.
    cp -RL "$source_dir" "$dir/config" || true
    chmod -R u+w "$dir/config"
    [[ -f $dir/config/config.py ]] || die "no Qtile configuration in $source_dir"
    ;;
  _ready)
    for ((i = 0; i < 150; i++)); do
      display="$(qtile_cmd -o core -f info 2>/dev/null | jq -r '.display_name // empty' || true)"
      [[ -n $display ]] && break
      sleep 0.2
    done
    [[ -n ${display:-} ]] || die "Qtile did not start, see: qtile-vnc log"
    echo "WAYLAND_DISPLAY=$display" >"$dir/env"
    export WAYLAND_DISPLAY="$display"
    resize "$default_size"
    ;;
  help | -h | --help) usage ;;
  *)
    usage >&2
    exit 2
    ;;
esac
