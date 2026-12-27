"""Test the headless Qtile session: its command, Nix config, skill and Qtile changes."""

import importlib.util
import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
import types
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "nix/scripts/qtile-vnc.sh"
PROFILE_NIX = REPO_ROOT / "nix/home/profiles/qtile-vnc.nix"
QTILE_NIX = REPO_ROOT / "nix/packages/qtile.nix"
SKILL_MD = REPO_ROOT / "dot_agents/skills/qtile-vnc/SKILL.md"
MODULES = REPO_ROOT / "dot_config/qtile/modules"


@pytest.fixture
def run(tmp_path):
    """Run qtile-vnc with fake programs that record their arguments."""
    calls = tmp_path / "calls"
    timeout_calls = tmp_path / "timeout_calls"
    state_file = tmp_path / "unit_states"
    fakes = tmp_path / "bin"
    fakes.mkdir()

    # Fake systemctl: supports quiet is-active, multi-unit is-active with scripted
    # state sequences (one space-separated line per call), and start/stop.
    (fakes / "systemctl").write_text(
        f"""#!/bin/sh
echo "systemctl $*" >>"{calls}"
[ "$FAIL" != systemctl ] || exit 1
if [ "$1" = "--user" ]; then shift; fi
case "$1" in
  start)
    [ "$FAIL" != systemctl-start ] || exit 1
    ;;
  is-active)
    shift
    if [ "$1" = "--quiet" ]; then
      exit 0
    fi
    if [ -s "{state_file}" ]; then
      line="$(head -n 1 "{state_file}")"
      if [ "$(wc -l <"{state_file}")" -gt 1 ]; then
        tail -n +2 "{state_file}" >"{state_file}.next" && mv "{state_file}.next" "{state_file}"
      fi
    else
      line="active active active"
    fi
    rc=0
    for st in $line; do
      echo "$st"
      [ "$st" = "active" ] || rc=3
    done
    exit "$rc"
    ;;
esac
"""
    )
    (fakes / "systemctl").chmod(0o755)

    # Fake qtile: responds to get_screens, windows, window info, core info, spawn.
    (fakes / "qtile").write_text(
        f"""#!/bin/sh
echo "qtile $*" >>"{calls}"
[ "$FAIL" != qtile ] || exit 1
case "$*" in
  *"-o cmd -f get_screens"*)
    if [ -n "${{FAKE_SCREENS:-}}" ]; then
      printf '%s\\n' "$FAKE_SCREENS"
    else
      printf '%s\\n' '[{{"width":1920,"height":1080,"group":"coding"}}]'
    fi
    ;;
  *"-o cmd -f windows"*)
    if [ -n "${{FAKE_WINDOWS:-}}" ]; then
      printf '%s\\n' "$FAKE_WINDOWS"
    else
      printf '%s\\n' '[{{"id":1,"name":"term"}}]'
    fi
    ;;
  *"-o window -f info"*)
    if [ -n "${{FAKE_FOCUSED:-}}" ]; then
      printf '%s\\n' "$FAKE_FOCUSED"
    else
      echo "Specified object does not exist: window"
      exit 1
    fi
    ;;
  *"-o core -f info"*)
    if [ -n "${{FAKE_DISPLAY:-}}" ]; then
      printf '{{"display_name":"%s"}}\\n' "$FAKE_DISPLAY"
    else
      exit 1
    fi
    ;;
  *"-o cmd -f spawn"*)
    echo 42
    ;;
  *)
    echo 42
    ;;
esac
"""
    )
    (fakes / "qtile").chmod(0o755)

    for name in ("grim", "vncdo", "wlr-randr", "wtype"):
        fake = fakes / name
        fake.write_text(
            f'#!/bin/sh\necho "{name} $*" >>"{calls}"\n[ "$FAIL" != {name} ] || exit 1\n'
        )
        fake.chmod(0o755)

    # GNU timeout is not part of macOS; record timed invocations and exec the command.
    (fakes / "timeout").write_text(
        f'#!/bin/sh\necho "timeout $*" >>"{timeout_calls}"\nshift\nexec "$@"\n'
    )
    (fakes / "timeout").chmod(0o755)

    session = tmp_path / "qtile-vnc"
    session.mkdir()
    (session / "env").write_text("WAYLAND_DISPLAY=wayland-7\n")

    def _run(*args, fail="", extra_env=None, unit_states=None):
        calls.write_text("")
        timeout_calls.write_text("")
        if unit_states is not None:
            state_file.write_text("\n".join(unit_states) + "\n")
        elif state_file.exists():
            state_file.unlink()
        env = {
            "FAIL": fail,
            "HOME": str(tmp_path),
            "PATH": f"{fakes}:{os.environ['PATH']}",
            "XDG_RUNTIME_DIR": str(tmp_path),
        }
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            ["bash", "-euo", "pipefail", str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        all_calls = calls.read_text().splitlines()
        acted = [line for line in all_calls if not line.startswith("systemctl")]
        return result, acted

    _run.calls = calls
    _run.timeout_calls = timeout_calls
    return _run


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("key", "super+shift+Return"), "wtype -M logo -M shift -k Return -m shift -m logo"),
        (("key", "Escape"), "wtype -k Escape"),
        (("type", "-n a", "b"), "wtype -- -n a b"),
        (("screenshot", "-"), "grim -- -"),
        (("screenshot", "-c"), "grim -- -c"),
        (("click", "10", "20", "3"), "vncdo -s {dir}/vnc move 10 20 pause 0.2 click 3 pause 0.1"),
        (
            ("click", "08", "09", "01"),
            "vncdo -s {dir}/vnc move 8 9 pause 0.2 click 1 pause 0.1",
        ),
        (
            ("run", "alacritty", "-e", "sh"),
            "qtile cmd-obj -s {dir}/ipc -o cmd -f spawn -a 'alacritty' '-e' 'sh'",
        ),
    ],
)
def test_action(run, tmp_path, args, expected):
    result, acted = run(*args)
    assert result.returncode == 0, result.stderr
    assert acted == [expected.format(dir=tmp_path / "qtile-vnc")]


def test_run_preserves_argument_boundaries_and_leading_dash(run):
    result, acted = run("run", "sh", "-c", "echo hello world")
    assert result.returncode == 0, result.stderr
    spawn_arg = acted[0].split(" -a ", 1)[1]
    assert shlex.split(spawn_arg) == ["sh", "-c", "echo hello world"]

    result2, acted2 = run("run", "-dash-cmd", "a'b")
    assert result2.returncode == 0, result2.stderr
    spawn_arg2 = acted2[0].split(" -a ", 1)[1]
    assert not spawn_arg2.startswith("-")
    assert shlex.split(spawn_arg2) == ["-dash-cmd", "a'b"]


def test_drag_and_scroll_accept_leading_zero_numbers_as_decimal(run):
    result, acted = run("drag", "08", "09", "18", "19")
    assert result.returncode == 0, result.stderr
    assert "move 8 9 pause 0.2 mousedown 1 " in acted[0]
    assert acted[0].endswith("move 18 19 pause 0.02 mouseup 1 pause 0.1")

    result2, acted2 = run("scroll", "08", "09", "down", "08")
    assert result2.returncode == 0, result2.stderr
    assert acted2[0].count("click 5") == 8


def test_drag_holds_the_button_until_the_exact_end(run):
    _, acted = run("drag", "300", "300", "605", "401")
    steps = acted[0].split(" mousedown 1 ")[1]
    assert steps.endswith("move 605 401 pause 0.02 mouseup 1 pause 0.1")


def test_timeout_wraps_all_ipc_and_wayland_commands(run):
    for args in (
        ("screenshot", "-"),
        ("type", "hi"),
        ("key", "Escape"),
        ("resize", "1920x1080"),
        ("windows",),
        ("click", "10", "20"),
    ):
        result, _ = run(*args)
        assert result.returncode == 0, (args, result.stderr)
        timed = run.timeout_calls.read_text().splitlines()
        assert timed, f"expected timeout call for {args}"


@pytest.mark.parametrize(
    "args",
    [
        ("click", "10"),
        ("click", "10", "a[$(id)]"),
        ("key", "foo+a"),
        ("key", "super+"),
        ("key", "+a"),
        ("key", "super++a"),
        ("key", ""),
        ("log", "-f"),
        ("resize", "5x5"),
        ("start", "5x5"),
        ("scroll", "1", "2", "left"),
        ("screenshot",),
        ("unknown",),
    ],
)
def test_bad_input_does_nothing(run, args):
    result, acted = run(*args)
    assert result.returncode != 0
    assert "qtile-vnc" in result.stderr
    assert acted == []
    if args[0] == "start":
        assert run.calls.read_text() == ""


def test_log_accepts_decimal_lines(run, tmp_path):
    log_dir = tmp_path / ".local/share/qtile"
    log_dir.mkdir(parents=True)
    (log_dir / "qtile.log").write_text("\n".join(f"line-{i}" for i in range(20)) + "\n")
    result, _ = run("log", "08")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 8


def test_action_without_a_session_says_how_to_start(run):
    result, acted = run("type", "text", fail="systemctl")
    assert result.returncode != 0
    assert "qtile-vnc start" in result.stderr
    assert acted == []


def test_session_requires_env_file_and_wayland_display(run, tmp_path):
    env_file = tmp_path / "qtile-vnc/env"
    env_file.unlink()
    res_missing, acted = run("windows", extra_env={"WAYLAND_DISPLAY": "wayland-0"})
    assert res_missing.returncode != 0
    assert "environment file is missing" in res_missing.stderr
    assert acted == []

    env_file.write_text("# empty\n")
    res_unset, acted = run("windows", extra_env={"WAYLAND_DISPLAY": "wayland-0"})
    assert res_unset.returncode != 0
    assert "WAYLAND_DISPLAY is not set" in res_unset.stderr
    assert acted == []


def test_status_reports_focused_window_and_degraded_child_unit(run):
    focused = json.dumps({"id": 7, "wm_class": ["Alacritty", "Alacritty"], "name": "shell"})
    ok, _ = run("status", extra_env={"FAKE_FOCUSED": focused})
    assert ok.returncode == 0, ok.stderr
    assert "session, keyboard, VNC: active active active" in ok.stdout
    assert "size: 1920x1080, group: coding" in ok.stdout
    assert "focused: 7 Alacritty shell" in ok.stdout
    assert "windows: 1" in ok.stdout

    # Child unit activating/failed: prints all info, does not abort with exit 3.
    degraded, _ = run("status", unit_states=["active activating active"])
    assert degraded.returncode == 1
    assert degraded.stderr == ""
    assert "session, keyboard, VNC: active activating active" in degraded.stdout
    assert "size: 1920x1080, group: coding" in degraded.stdout
    assert "focused: none" in degraded.stdout


@contextmanager
def _unix_listener(path: Path, *, delay: float = 0.0):
    ready = threading.Event()
    accepted = threading.Event()
    stop = threading.Event()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    def _serve():
        if delay and stop.wait(delay):
            return
        sock.bind(str(path))
        sock.listen(4)
        sock.settimeout(0.05)
        ready.set()
        while not stop.is_set():
            try:
                conn, _ = sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            accepted.set()
            conn.close()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    if not delay:
        ready.wait(timeout=2)
    try:
        yield ready, accepted
    finally:
        stop.set()
        sock.close()
        thread.join(timeout=2)
        path.unlink(missing_ok=True)


def test_start_starts_and_waits_for_all_three_units(run, tmp_path):
    with _unix_listener(tmp_path / "qtile-vnc/vnc"):
        res, _ = run(
            "start",
            unit_states=[
                "active activating active",
                "active active active",
                "active active active",
            ],
        )
    assert res.returncode == 0, res.stderr
    sys_calls = [
        line for line in run.calls.read_text().splitlines() if line.startswith("systemctl")
    ]
    assert any(
        "start qtile-vnc.service qtile-vnc-keyboard.service qtile-vnc-server.service" in c
        for c in sys_calls
    )


def test_start_waits_for_late_vnc_socket(run, tmp_path):
    with _unix_listener(tmp_path / "qtile-vnc/vnc", delay=0.5) as (ready, accepted):
        res, _ = run("start", unit_states=["active active active"])
    assert res.returncode == 0, res.stderr
    assert ready.is_set()
    assert accepted.is_set()


def test_start_fails_with_unit_states_on_systemctl_or_socket_error(run, tmp_path):
    res_start, _ = run(
        "start",
        fail="systemctl-start",
        unit_states=["active failed inactive"],
    )
    assert res_start.returncode != 0
    assert "active failed inactive" in res_start.stderr

    # The limit is a deadline: slow checks must not make the wait longer.
    short = {"QTILE_VNC_START_TIMEOUT": "1"}
    started = time.monotonic()

    res_no_sock, _ = run(
        "start",
        unit_states=["active active active"],
        extra_env=short,
    )
    assert time.monotonic() - started < 5
    assert res_no_sock.returncode != 0
    assert "active active active" in res_no_sock.stderr

    # Stale socket file with no listener must also fail with the three unit states.
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(tmp_path / "qtile-vnc/vnc"))
    stale.close()
    res_stale, _ = run(
        "start",
        unit_states=["active active active"],
        extra_env=short,
    )
    assert res_stale.returncode != 0
    assert "active active active" in res_stale.stderr


@pytest.mark.parametrize("fail", ["wlr-randr", "qtile"])
def test_start_with_a_failed_resize_prints_the_unit_states(run, tmp_path, fail):
    with _unix_listener(tmp_path / "qtile-vnc/vnc"):
        result, _ = run("start", "1280x800", fail=fail, unit_states=["active active active"])
    assert result.returncode != 0
    assert "the size is not set: active active active" in result.stderr


def test_start_with_a_size_resizes(run, tmp_path):
    with _unix_listener(tmp_path / "qtile-vnc/vnc"):
        result, acted = run("start", "1920x1080", unit_states=["active active active"])
    assert result.returncode == 0, result.stderr
    assert any("--custom-mode 1920x1080" in call for call in acted)


@pytest.mark.parametrize(
    "args",
    [
        ("click", "18446744073709551616", "10"),
        ("click", "10", "18446744073709551616"),
        ("click", "10", "20", "18446744073709551616"),
        ("click", "10", "20", "0"),
        ("click", "10", "20", "9"),
        ("click", "100000", "20"),
        ("move", "18446744073709551616", "10"),
        ("drag", "18446744073709551616", "0", "10", "10"),
        ("scroll", "10", "10", "down", "18446744073709551616"),
        ("scroll", "10", "10", "down", "1000"),
        ("scroll", "10", "10", "down", "0"),
        ("log", "18446744073709551616"),
    ],
)
def test_large_or_out_of_range_numbers_are_refused(run, args):
    result, acted = run(*args)
    assert result.returncode != 0
    assert "qtile-vnc" in result.stderr
    assert acted == []


def test_prepare_skips_github_token_cleans_stale_dir_and_fails_on_copy_error(run, tmp_path):
    source = tmp_path / ".local/state/nix/profiles/home-manager/home-files/.config/qtile"
    source.mkdir(parents=True)
    (source / "config.py").write_text("# ok\n")
    secret = tmp_path / "real_secret"
    secret.write_text("ghp_secret_value\n")
    (source / "github_token").symlink_to(secret)

    stale = tmp_path / "qtile-vnc/config"
    stale.mkdir(parents=True)
    (stale / "stale.py").write_text("# old\n")

    res, _ = run("_prepare")
    assert res.returncode == 0, res.stderr
    assert (stale / "config.py").is_file()
    assert not (stale / "stale.py").exists()
    assert not (stale / "github_token").exists()

    # Broken non-token symlink causes _prepare to fail instead of hiding errors.
    (source / "broken.py").symlink_to(tmp_path / "does_not_exist")
    res_err, _ = run("_prepare")
    assert res_err.returncode != 0


def test_ready_exits_fast_when_mainpid_stopped_and_writes_env_atomically(run, tmp_path):
    # Spawn a short-lived process and wait for it so its PID is definitely dead.
    dead = subprocess.Popen(["true"])
    dead.wait()
    start = time.monotonic()
    res, _ = run("_ready", extra_env={"MAINPID": str(dead.pid)})
    elapsed = time.monotonic() - start
    assert res.returncode != 0
    assert "stopped before it was ready" in res.stderr
    assert elapsed < 3.0

    # Successful _ready writes env atomically with no leftover temp files.
    env_file = tmp_path / "qtile-vnc/env"
    env_file.unlink()
    res_ok, _ = run("_ready", extra_env={"FAKE_DISPLAY": "wayland-9"})
    assert res_ok.returncode == 0, res_ok.stderr
    assert env_file.read_text() == "WAYLAND_DISPLAY=wayland-9\n"
    assert not list((tmp_path / "qtile-vnc").glob(".env.*"))


def test_nix_profile_package_and_skill_hardening():
    profile = PROFILE_NIX.read_text()
    assert "gnugrep" not in profile
    assert 'UMask = "0077";' in profile
    assert profile.count('UMask = "0077";') >= 2
    assert 'Restart = "always";' in profile
    assert "-s 3600000" in profile
    assert "2000000000" not in profile

    script = SCRIPT.read_text()
    assert " sed " not in script
    assert "| sed " not in script

    qtile_nix = QTILE_NIX.read_text()
    assert "python3 -s" in qtile_nix
    assert 'sys.argv[1:2] == ["start"]' in qtile_nix
    for dropped in ("notify2", "pyinotify", "aiohttp", "dbus-fast", "psutil", "pyxdg"):
        assert dropped not in qtile_nix

    skill = SKILL_MD.read_text()
    assert "validate_config" not in skill
    assert "foot" not in skill
    assert "qtile check -c" in skill
    assert "load check" in skill
    assert "/run/user/1000/" not in skill
    assert "mkdir -p tmp" in skill
    assert "alacritty" in skill
    assert "ssh lenovo '~/.nix-profile/bin/qtile-vnc type \"two words\"'" in skill
    assert "focused window" in skill
    assert "process list" in skill
    assert "local program on the client" in skill


def _load(name, modules):
    spec = importlib.util.spec_from_file_location(f"modules.{name}", MODULES / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("headless", "timers"), [("1", 0), ("", 3)])
def test_headless_session_never_locks_or_suspends(headless, timers):
    settings = types.SimpleNamespace(
        IS_WAYLAND=True,
        is_headless=lambda: os.environ.get("QTILE_HEADLESS") == "1",
        settings=MagicMock(),
    )
    with patch.dict(os.environ, {"QTILE_HEADLESS": headless}):
        idle = _load(
            "idle",
            {
                "libqtile": MagicMock(),
                "libqtile.config": MagicMock(),
                "libqtile.lazy": MagicMock(),
                "modules": types.ModuleType("modules"),
                "modules.settings": settings,
            },
        )
    assert len(idle.idle_timers) == timers


def test_headless_skips_autostart_and_host_wallpaper_hooks(tmp_path):
    hook = MagicMock()
    hook.subscribe.startup_once = lambda fn: fn
    hook.subscribe.screen_change = lambda fn: fn
    hook.subscribe.client_urgent_hint_changed = lambda fn: fn
    hook.subscribe.startup = lambda fn: fn
    hook.subscribe.screens_reconfigured = lambda fn: fn

    create_task = MagicMock()
    send_notification = MagicMock()
    settings = types.SimpleNamespace(
        IS_WAYLAND=True,
        config_path=str(tmp_path),
        is_headless=lambda: os.environ.get("QTILE_HEADLESS") == "1",
    )
    base_mods = {
        "libqtile": types.SimpleNamespace(hook=hook, qtile=types.SimpleNamespace(core=None)),
        "libqtile.log_utils": types.SimpleNamespace(logger=MagicMock()),
        "libqtile.utils": types.SimpleNamespace(
            create_task=create_task, send_notification=send_notification
        ),
        "modules": types.ModuleType("modules"),
        "modules.settings": settings,
    }
    apps = _load("hooks/apps", base_mods)
    misc = _load("hooks/misc", base_mods)

    with (
        patch.dict(os.environ, {"QTILE_HEADLESS": "1", "HOME": str(tmp_path)}),
        patch.object(misc.subprocess, "Popen") as popen,
    ):
        apps.autostart()
        misc.change_wallpaper(None)
        misc.client_urgency_change(types.SimpleNamespace(name="win"))
        assert not create_task.called
        assert not popen.called
        assert not send_notification.called
        assert not (tmp_path / ".local/share/wallpaper").exists()

    with patch.dict(os.environ, {"QTILE_HEADLESS": ""}):
        apps.autostart()
        assert create_task.called
        create_task.call_args.args[0].close()


@pytest.mark.parametrize(("headless", "has_wallpaper"), [("1", False), ("", True)])
def test_headless_omits_wallpaper_widget_from_bars(headless, has_wallpaper):
    class _StubWidget:
        def __init__(self, **kwargs):
            self.name = kwargs.get("name", type(self).__name__.lower())
            self.widgets = list(kwargs.get("widgets", ()))
            self.decorations = None
            for key, value in kwargs.items():
                setattr(self, key, value)

    def _cls(name):
        return type(name, (_StubWidget,), {})

    widget_ns = types.SimpleNamespace(
        BatteryIcon=_cls("BatteryIcon"),
        Chord=_cls("Chord"),
        CurrentLayoutIcon=_cls("CurrentLayoutIcon"),
        GithubNotifications=_cls("GithubNotifications"),
        GroupBox=_cls("GroupBox"),
        Image=_cls("Image"),
        KeyboardLayout=_cls("KeyboardLayout"),
        Sep=_cls("Sep"),
        Spacer=_cls("Spacer"),
        StatusNotifier=_cls("StatusNotifier"),
        Systray=_cls("Systray"),
        TaskList=_cls("TaskList"),
        TextBox=_cls("TextBox"),
        WidgetBox=_cls("WidgetBox"),
    )
    extras_widgets = types.SimpleNamespace(
        Battery=_cls("Battery"),
        BatteryIcon=widget_ns.BatteryIcon,
        BtBattery=_cls("BtBattery"),
        CPUTemp=_cls("CPUTemp"),
        CheckUpdates=_cls("CheckUpdates"),
        MouseOverClock=_cls("MouseOverClock"),
        Systray=widget_ns.StatusNotifier,
        TaskList=widget_ns.TaskList,
        Uptime=_cls("Uptime"),
        Weather=_cls("Weather"),
        WidgetBox=widget_ns.WidgetBox,
    )
    settings_obj = types.SimpleNamespace(
        bar_height=36,
        cmds=types.SimpleNamespace(menu=["rofi"], nwgbar=["nwgbar"]),
        font_size=14,
        icon_font="Icons",
        icon_fontsize=16,
        margin_size=10,
        openweather_api_key=None,
        text_font="Sans",
    )
    colors = {
        k: "#000000" for k in ("bg0", "bg1", "bg2", "bg3", "fg2", "darkblue", "red", "yellow")
    }
    decor = {"decorations": []}
    settings_mod = types.SimpleNamespace(
        IS_WAYLAND=True,
        colors=colors,
        config_path="/tmp/qtile",
        is_headless=lambda: os.environ.get("QTILE_HEADLESS") == "1",
        settings=settings_obj,
    )
    mods = {
        "distro": types.SimpleNamespace(id=lambda: "arch"),
        "psutil": types.SimpleNamespace(sensors_temperatures=dict),
        "extras": types.ModuleType("extras"),
        "extras.widgets": extras_widgets,
        "libqtile": types.ModuleType("libqtile"),
        "libqtile.lazy": types.SimpleNamespace(lazy=MagicMock()),
        "libqtile.widget": types.ModuleType("libqtile.widget"),
        "libqtile.widget.base": types.SimpleNamespace(_Widget=_StubWidget),
        "qtile_extras": types.SimpleNamespace(widget=widget_ns),
        "qtile_extras.widget": widget_ns,
        "modules": types.ModuleType("modules"),
        "modules.decorations": types.SimpleNamespace(
            decorations={"single_decor": decor, "group_single_decor": decor, "systray_decor": {}}
        ),
        "modules.functions": types.SimpleNamespace(
            location=lambda: "Bucharest,RO", set_layout_all=lambda: None
        ),
        "modules.popups": types.SimpleNamespace(weather_popup=lambda: None),
        "modules.settings": settings_mod,
        "modules.widget_names": types.SimpleNamespace(
            BATTERY_SEP="battery_sep", WEATHER="weather"
        ),
    }

    with patch.dict(os.environ, {"QTILE_HEADLESS": headless}):
        widgets_mod = _load("widgets", mods)
        bars = widgets_mod.build_widget_lists()

    for bar_widgets in bars:
        names = [w.name for w in bar_widgets]
        assert ("wallpaper" in names) is has_wallpaper
        assert "powermenu" in names


class _Widget:
    def __init__(self, name, widgets=()):
        self.name = name
        self.widgets = list(widgets)
        self.configured = True
        self.finalized = False

    def finalize(self):
        self.finalized = True
        self.configured = False


class _Bar:
    def __init__(self, widgets=()):
        self.widgets = list(widgets)


class _Screen:
    """Like libqtile.config.Screen: equal when the output is the same."""

    def __init__(self, bottom=None, port=None):
        self.top = None
        self.bottom = bottom
        self.left = None
        self.right = None
        self.port = port
        self.qtile = None
        self.finalized = False

    def configure(self, qtile):
        self.qtile = qtile
        if self.bottom:
            for w in self.bottom.widgets:
                qtile.register_widget(w)
                for child in getattr(w, "widgets", ()):
                    qtile.register_widget(child)

    def __eq__(self, other):
        return self.port == other.port

    __hash__ = None

    def finalize_gaps(self):
        if self.qtile is None:
            raise AttributeError("drawer")
        self.finalized = True
        if self.bottom:
            for w in self.bottom.widgets:
                w.finalize()


class _FakeQtile:
    def __init__(self):
        self.screens = []
        self.current_screen = None
        self.widgets_map = {}
        self.renamed_widgets = []

    def register_widget(self, w):
        name = w.name
        i = 0
        while name in self.widgets_map:
            i += 1
            name = f"{w.name}_{i}"
        if name != w.name:
            self.renamed_widgets.append(name)
        self.widgets_map[name] = w


def _load_screens_module(qtile):
    hook = MagicMock()
    hook.subscribe.screens_reconfigured = lambda function: function
    bar_mod = types.SimpleNamespace(Bar=lambda widgets, **_kw: _Bar(widgets))
    return _load(
        "screens",
        {
            "libqtile": types.SimpleNamespace(
                bar=bar_mod, confreader=MagicMock(), hook=hook, qtile=qtile
            ),
            "libqtile.config": types.SimpleNamespace(Screen=_Screen),
            "modules": types.ModuleType("modules"),
            "modules.settings": types.SimpleNamespace(
                IS_WAYLAND=True, bar_bg="", settings=MagicMock(bar_height=36, margin_size=10)
            ),
            "modules.widgets": types.SimpleNamespace(
                build_widget_lists=lambda: (
                    [
                        _Widget("first_widgetbox", widgets=[_Widget("cputemp")]),
                        _Widget("second_widgetbox"),
                        _Widget("keyboardlayout"),
                    ],
                    [],
                    [],
                )
            ),
        },
    )


def test_replaced_screens_lose_their_bar_and_reregister_widgets():
    qtile = _FakeQtile()
    screens = _load_screens_module(qtile)
    output = [types.SimpleNamespace(port="HEADLESS-1", serial=None)]

    old = screens.generate_screens(output)[0]
    old.configure(qtile)
    qtile.screens, qtile.current_screen = [old], old

    new = screens.generate_screens(output)[0]
    new.configure(qtile)
    qtile.screens = [new]
    assert "keyboardlayout_1" in qtile.widgets_map
    assert qtile.widgets_map["keyboardlayout"] is old.bottom.widgets[2]

    screens.drop_replaced_screens()

    assert old.finalized
    assert old.bottom.widgets[0].widgets[0].finalized
    assert not new.finalized
    assert qtile.current_screen is new
    assert qtile.widgets_map["first_widgetbox"] is new.bottom.widgets[0]
    assert qtile.widgets_map["second_widgetbox"] is new.bottom.widgets[1]
    assert qtile.widgets_map["keyboardlayout"] is new.bottom.widgets[2]
    assert "keyboardlayout_1" not in qtile.widgets_map
    assert qtile.renamed_widgets == []


def test_drop_replaced_screens_handles_empty_and_unconfigured_screens():
    qtile = _FakeQtile()
    screens = _load_screens_module(qtile)

    # Empty qtile.screens must not raise IndexError.
    screens.drop_replaced_screens()

    # 0 outputs: generate_screens returns an unconfigured fallback Screen while
    # Qtile replaces qtile.screens with a fresh dummy Screen().
    output = [types.SimpleNamespace(port="HEADLESS-1", serial=None)]
    old = screens.generate_screens(output)[0]
    old.configure(qtile)
    qtile.screens, qtile.current_screen = [old], old

    unconfigured = screens.generate_screens([])[0]
    assert unconfigured.qtile is None
    dummy = _Screen()
    qtile.screens = [dummy]

    screens.drop_replaced_screens()

    assert old.finalized
    assert not unconfigured.finalized
    assert qtile.current_screen is dummy
    assert screens._generated_screens == [dummy]

    # Later output reconnect still works cleanly.
    reconnected = screens.generate_screens(output)[0]
    reconnected.configure(qtile)
    qtile.screens = [reconnected]
    screens.drop_replaced_screens()
    assert qtile.current_screen is reconnected
    assert qtile.widgets_map["keyboardlayout"] is reconnected.bottom.widgets[2]
