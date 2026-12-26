"""Test the headless Qtile session: its command and its Qtile changes."""

import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "nix/scripts/qtile-vnc.sh"
MODULES = REPO_ROOT / "dot_config/qtile/modules"


@pytest.fixture
def run(tmp_path):
    """Run qtile-vnc with fake programs that record their arguments."""
    calls = tmp_path / "calls"
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name in ("grim", "qtile", "systemctl", "vncdo", "wlr-randr", "wtype"):
        fake = fakes / name
        fake.write_text(
            f'#!/bin/sh\necho "{name} $*" >>"{calls}"\n[ "$FAIL" != {name} ] || exit 1\n'
            + ("echo 42\n" if name == "qtile" else "")
        )
        fake.chmod(0o755)
    # GNU timeout is not part of macOS.
    (fakes / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    (fakes / "timeout").chmod(0o755)
    session = tmp_path / "qtile-vnc"
    session.mkdir()
    (session / "env").write_text("WAYLAND_DISPLAY=wayland-7\n")

    def _run(*args, fail=""):
        calls.write_text("")
        result = subprocess.run(
            ["bash", "-euo", "pipefail", str(SCRIPT), *args],
            env={
                "FAIL": fail,
                "HOME": str(tmp_path),
                "PATH": f"{fakes}:{os.environ['PATH']}",
                "XDG_RUNTIME_DIR": str(tmp_path),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        acted = [
            line for line in calls.read_text().splitlines() if not line.startswith("systemctl")
        ]
        return result, acted

    return _run


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("key", "super+shift+Return"), "wtype -M logo -M shift -k Return -m shift -m logo"),
        (("key", "Escape"), "wtype -k Escape"),
        (("type", "-n a", "b"), "wtype -- -n a b"),
        (("screenshot", "-"), "grim -"),
        (("click", "10", "20", "3"), "vncdo -s {dir}/vnc move 10 20 pause 0.2 click 3 pause 0.1"),
        (("run", "foot", "-a", "x"), "qtile cmd-obj -s {dir}/ipc -o cmd -f spawn -a foot -a x"),
    ],
)
def test_action(run, tmp_path, args, expected):
    result, acted = run(*args)
    assert result.returncode == 0, result.stderr
    assert acted == [expected.format(dir=tmp_path / "qtile-vnc")]


def test_drag_holds_the_button_until_the_exact_end(run):
    _, acted = run("drag", "300", "300", "605", "401")
    steps = acted[0].split(" mousedown 1 ")[1]
    assert steps.endswith("move 605 401 pause 0.02 mouseup 1 pause 0.1")


@pytest.mark.parametrize(
    "args",
    [
        ("click", "10"),
        ("click", "10", "a[$(id)]"),
        ("key", "foo+a"),
        ("resize", "5x5"),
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


def test_action_without_a_session_says_how_to_start(run):
    result, acted = run("type", "text", fail="systemctl")
    assert result.returncode != 0
    assert "qtile-vnc start" in result.stderr
    assert acted == []


def _load(name, modules):
    spec = importlib.util.spec_from_file_location(f"modules.{name}", MODULES / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("headless", "timers"), [("1", 0), ("", 3)])
def test_headless_session_never_locks_or_suspends(headless, timers):
    settings = types.SimpleNamespace(IS_WAYLAND=True, settings=MagicMock())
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


class _Screen:
    """Like libqtile.config.Screen: equal when the output is the same."""

    def __init__(self, bottom=None, port=None):
        self.port = port
        self.finalized = False

    def __eq__(self, other):
        return self.port == other.port

    __hash__ = None

    def finalize_gaps(self):
        self.finalized = True


def test_replaced_screens_lose_their_bar_and_the_focus():
    hook = MagicMock()
    hook.subscribe.screens_reconfigured = lambda function: function
    qtile = types.SimpleNamespace(screens=[], current_screen=None)
    screens = _load(
        "screens",
        {
            "libqtile": types.SimpleNamespace(
                bar=MagicMock(), confreader=MagicMock(), hook=hook, qtile=qtile
            ),
            "libqtile.config": types.SimpleNamespace(Screen=_Screen),
            "modules": types.ModuleType("modules"),
            "modules.settings": types.SimpleNamespace(
                IS_WAYLAND=True, bar_bg="", settings=MagicMock(bar_height=36, margin_size=10)
            ),
            "modules.widgets": types.SimpleNamespace(build_widget_lists=lambda: ([], [], [])),
        },
    )
    output = [types.SimpleNamespace(port="HEADLESS-1", serial=None)]

    old = screens.generate_screens(output)[0]
    qtile.screens, qtile.current_screen = [old], old
    new = screens.generate_screens(output)[0]
    qtile.screens = [new]
    screens.drop_replaced_screens()

    assert old.finalized
    assert not new.finalized
    assert qtile.current_screen is new
