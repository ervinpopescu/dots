"""Comprehensive regression tests for unified dot_config/qtile audit fixes."""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
QTILE_DIR = REPO_ROOT / "dot_config" / "qtile"


def _load_module(rel_path: str, name: str, module_overrides: dict | None = None):
    path = QTILE_DIR / rel_path
    overrides = module_overrides or {}
    with (
        patch.dict(sys.modules, overrides),
        patch.object(sys, "path", [str(QTILE_DIR), *sys.path]),
    ):
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def _lazy_stub():
    class _Lazy:
        @staticmethod
        def function(fn):
            return fn

        @staticmethod
        def window_function(fn):
            return fn

    lazy_obj = _Lazy()
    lazy_obj.window = types.SimpleNamespace(function=lazy_obj.window_function)
    return lazy_obj


def test_no_hardcoded_home_ervin_paths_in_qtile():
    for path in QTILE_DIR.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or ".venv" in path.parts:
            continue
        if path.suffix in {".png", ".svg", ".pyc"} or path.name == "encrypted_github_token":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert "/home/ervin" not in text, f"Hardcoded /home/ervin in {path}"


def test_scripts_executable_and_dead_alt_listener_removed():
    assert not (QTILE_DIR / "scripts" / "listen_for_alt_release.py").exists()
    for rel in (
        "scripts/executable_qchanger.py",
        "scripts/executable_rofi_layout.py",
        "scripts/executable_set_spotify_size.py",
        "firefox_themes/executable_get_firefox_theme.py",
    ):
        target = QTILE_DIR / rel
        assert target.exists(), rel
        assert os.access(target, os.X_OK), f"{rel} must be executable"


def test_functions_fixes():
    bar_mod = types.ModuleType("libqtile.bar")
    bar_mod.Bar = type("Bar", (), {})
    core_mgr = types.ModuleType("libqtile.core.manager")
    core_mgr.Qtile = object
    floating_mod = types.ModuleType("libqtile.layout.floating")
    floating_mod.Floating = type("Floating", (), {})
    lazy_mod = types.ModuleType("libqtile.lazy")
    lazy_mod.lazy = _lazy_stub()
    log_mod = types.ModuleType("libqtile.log_utils")
    log_mod.logger = types.SimpleNamespace(info=lambda *_a: None)
    utils_mod = types.ModuleType("libqtile.utils")
    notifications = []
    utils_mod.send_notification = lambda title, msg: notifications.append((title, msg))
    settings_mod = types.ModuleType("modules.settings")
    settings_mod.settings = types.SimpleNamespace(
        margin_size=10,
        groups=[
            types.SimpleNamespace(name="coding", layout="bsp"),
            types.SimpleNamespace(name="www", layout="max"),
        ],
    )
    names_mod = types.ModuleType("modules.widget_names")
    names_mod.GROUPBOX = "groupbox"

    overrides = {
        "libqtile": types.ModuleType("libqtile"),
        "libqtile.bar": bar_mod,
        "libqtile.core.manager": core_mgr,
        "libqtile.layout.floating": floating_mod,
        "libqtile.lazy": lazy_mod,
        "libqtile.log_utils": log_mod,
        "libqtile.utils": utils_mod,
        "modules.settings": settings_mod,
        "modules.widget_names": names_mod,
    }
    fn = _load_module("modules/functions.py", "qtile_functions_audit", overrides)

    # toggle_minimize_all(current_group=True)
    win = types.SimpleNamespace(minimized=True)
    layout_calls = []
    cur_group = types.SimpleNamespace(
        name="coding",
        windows=[win],
        layout_all=lambda: layout_calls.append("laid_out"),
    )
    fn.toggle_minimize_all(
        types.SimpleNamespace(current_group=cur_group, groups=[cur_group]), True
    )
    assert win.minimized is False
    assert layout_calls == ["laid_out"]

    # window_to_next_group stops at len(settings.groups) - 1 (doesn't enter scratchpad)
    moved = []
    screen_toggles = []
    g0 = types.SimpleNamespace(name="coding")
    g1 = types.SimpleNamespace(name="www")
    g_sp = types.SimpleNamespace(name="scratchpad")
    cur_win = types.SimpleNamespace(togroup=moved.append)
    qt = types.SimpleNamespace(
        groups=[g0, g1, g_sp],
        current_group=g1,
        current_window=cur_win,
        current_screen=types.SimpleNamespace(toggle_group=screen_toggles.append),
    )
    fn.window_to_next_group(qt)
    assert moved == []
    assert screen_toggles == []

    # suspend_toggle uses sudo -n, timeout=5, and send_notification
    with patch.object(
        fn.subprocess,
        "run",
        return_value=types.SimpleNamespace(stdout=b"enabled\n", returncode=0),
    ) as mock_run:
        fn.suspend_toggle(qt)
    mock_run.assert_called_once_with(
        ["sudo", "-n", "suspend-toggle"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=5,
        check=False,
    )
    assert notifications[-1] == ("Suspend toggle", "enabled")

    with patch.object(
        fn.subprocess,
        "run",
        side_effect=subprocess.TimeoutExpired(["sudo", "-n", "suspend-toggle"], 5),
    ):
        fn.suspend_toggle(qt)
    assert "timed out" in notifications[-1][1]


def test_set_spotify_size_guards_and_case_insensitive():
    client_mod = types.ModuleType("libqtile.command.client")
    client_mod.InteractiveCommandClient = object
    overrides = {
        "libqtile": types.ModuleType("libqtile"),
        "libqtile.command": types.ModuleType("libqtile.command"),
        "libqtile.command.client": client_mod,
    }
    mod = _load_module("scripts/executable_set_spotify_size.py", "set_spotify_audit", overrides)

    ratios = []
    client = types.SimpleNamespace(
        windows=lambda: [
            {"wm_class": None},
            {"wm_class": []},
            {"wm_class": ["Spotify"]},
        ],
        group={
            "media": types.SimpleNamespace(layout=types.SimpleNamespace(set_ratio=ratios.append))
        },
    )
    assert mod.apply_spotify_ratio(client) is True
    assert ratios == [0.85]


def test_qchanger_preserves_quotes_handles_rofi_and_psutil():
    client_mod = types.ModuleType("libqtile.command.client")
    client_mod.InteractiveCommandClient = MagicMock()
    rofi_mod = types.ModuleType("rofi")
    rofi_mod.Rofi = MagicMock()
    overrides = {
        "libqtile": types.ModuleType("libqtile"),
        "libqtile.command": types.ModuleType("libqtile.command"),
        "libqtile.command.client": client_mod,
        "pycritty": types.ModuleType("pycritty"),
        "rofi": rofi_mod,
    }
    mod = _load_module("scripts/executable_qchanger.py", "qchanger_audit", overrides)

    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        xsettings_dir = home / ".config" / "xsettingsd"
        xsettings_dir.mkdir(parents=True)
        xsettings = xsettings_dir / "xsettingsd.conf"
        xsettings.write_text('Net/IconThemeName "Papirus-Dark"\nNet/ThemeName "Nordic-darker"\n')

        rofi_dir = home / ".config" / "rofi"
        rofi_dir.mkdir(parents=True)
        rasi = rofi_dir / "config.rasi"
        rasi.write_text("configuration { }\n")

        bad_proc = MagicMock()
        bad_proc.name.side_effect = mod.psutil.NoSuchProcess(999)

        with (
            patch.dict(os.environ, {"HOME": str(home)}),
            patch.object(mod.psutil, "process_iter", return_value=[bad_proc]),
            patch.object(mod.subprocess, "Popen"),
        ):
            mod.set_gtk("catppuccin")
            mod.set_rofi("catppuccin")

        gtk_text = xsettings.read_text()
        assert 'Net/IconThemeName "Papirus-Dark"' in gtk_text
        assert 'Net/ThemeName "catppuccin-mocha-mauve-standard+default-dark"' in gtk_text
        assert '@theme "catppuccin"' in rasi.read_text()

        # Symlinked read-only config.rasi (Home Manager /nix/store) must be
        # atomically replaced without PermissionError.
        ro_store = home / "ro-store"
        ro_store.mkdir()
        ro_rasi = ro_store / "config.rasi"
        ro_rasi.write_text('configuration { }\n@theme "catppuccin"\n')
        ro_rasi.chmod(0o444)
        rasi.unlink()
        rasi.symlink_to(ro_rasi)
        with patch.dict(os.environ, {"HOME": str(home)}):
            mod.set_rofi("nord")
        assert not rasi.is_symlink()
        assert '@theme "nord"' in rasi.read_text()
        assert '@theme "catppuccin"' in ro_rasi.read_text()


def test_apps_hook_autostart_done_and_async_open():
    hook_mod = types.SimpleNamespace(subscribe=types.SimpleNamespace(startup_once=lambda fn: fn))
    libqtile = types.ModuleType("libqtile")
    libqtile.hook = hook_mod
    log_mod = types.ModuleType("libqtile.log_utils")
    errors = []
    infos = []
    log_mod.logger = types.SimpleNamespace(
        error=lambda msg, arg: errors.append(msg % arg),
        info=lambda msg, arg: infos.append(msg % arg),
        warning=lambda msg: None,
    )
    utils_mod = types.ModuleType("libqtile.utils")
    utils_mod.create_task = lambda coro: coro
    settings_mod = types.ModuleType("modules.settings")
    with tempfile.TemporaryDirectory() as tmp:
        settings_mod.IS_WAYLAND = True
        settings_mod.config_path = tmp
        settings_mod.is_headless = lambda: False

        mod = _load_module(
            "modules/hooks/apps.py",
            "apps_audit",
            {
                "libqtile": libqtile,
                "libqtile.log_utils": log_mod,
                "libqtile.utils": utils_mod,
                "modules.settings": settings_mod,
            },
        )

        # autostart_done handles both exception and result
        failed_task = MagicMock()
        failed_task.cancelled.return_value = False
        failed_task.exception.return_value = FileNotFoundError("missing")
        mod.autostart_done(failed_task)
        assert errors and "missing" in errors[0]

        ok_task = MagicMock()
        ok_task.cancelled.return_value = False
        ok_task.exception.return_value = None
        ok_task.result.return_value = 0
        mod.autostart_done(ok_task)
        assert infos == ["Autostart finished with return code 0"]

        # run_autostart writes log file asynchronously via to_thread
        async def _run():
            fake_proc = MagicMock()
            fake_proc.wait = MagicMock(return_value=asyncio.sleep(0, result=0))
            with patch.object(
                mod.asyncio, "create_subprocess_exec", return_value=fake_proc
            ) as mock_exec:
                rc = await mod.run_autostart()
            assert rc == 0
            assert mock_exec.called

        asyncio.run(_run())
        assert (Path(tmp) / "autostart.log").exists()


def test_window_rules_uses_output_rect_and_guards_group():
    libqtile = types.ModuleType("libqtile")
    libqtile.hook = types.SimpleNamespace(
        subscribe=types.SimpleNamespace(client_new=lambda fn: fn)
    )
    libqtile.qtile = types.SimpleNamespace(
        core=types.SimpleNamespace(
            running=True,
            get_output_info=lambda: [
                types.SimpleNamespace(rect=types.SimpleNamespace(width=2560, height=1440))
            ],
        )
    )
    core_mod = types.ModuleType("libqtile.core")
    core_mgr = types.ModuleType("libqtile.core.manager")
    core_mgr.Core = object
    backend_base = types.ModuleType("libqtile.backend.base")
    backend_base.Window = object
    log_mod = types.ModuleType("libqtile.log_utils")
    log_mod.logger = types.SimpleNamespace(debug=lambda *_a: None)
    matches_mod = types.ModuleType("modules.matches")
    matches_mod.matches = {"www": ["firefox"]}
    settings_mod = types.ModuleType("modules.settings")
    settings_mod.config_path = str(QTILE_DIR)
    settings_mod.settings = types.SimpleNamespace(margin_size=10, bar_height=36)

    mod = _load_module(
        "modules/hooks/window_rules.py",
        "window_rules_audit",
        {
            "libqtile": libqtile,
            "libqtile.core": core_mod,
            "libqtile.core.manager": core_mgr,
            "libqtile.backend": types.ModuleType("libqtile.backend"),
            "libqtile.backend.base": backend_base,
            "libqtile.log_utils": log_mod,
            "modules.matches": matches_mod,
            "modules.settings": settings_mod,
        },
    )

    assert mod.get_screen_width_safe() == 2560

    calls = []
    client = types.SimpleNamespace(
        get_wm_class=lambda: ["firefox", "gsimplecal"],
        get_wm_role=lambda: None,
        name="gsimplecal",
        group=None,
        togroup=lambda g: calls.append(("togroup", g)),
        set_position_floating=lambda **kw: calls.append(("pos", kw)),
        set_size_floating=lambda **kw: calls.append(("size", kw)),
        toggle_floating=lambda: calls.append(("float",)),
        center=lambda: calls.append(("center",)),
        keep_above=lambda: calls.append(("keep_above",)),
        toggle_fullscreen=lambda: calls.append(("fullscreen",)),
    )
    mod.window_rules(client)
    assert ("togroup", "www") in calls
    assert ("pos", {"x": 2560 - 482 - 10 - 5, "y": 36 + 20}) in calls


def test_qalttab_fixes():
    with (
        tempfile.TemporaryDirectory() as cache_dir,
        patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-7"}),
    ):
        subscribe = types.SimpleNamespace(
            user=lambda _name: (lambda fn: fn),
            client_focus=lambda fn: fn,
            group_window_remove=lambda fn: fn,
            client_killed=lambda fn: fn,
        )
        qt = types.SimpleNamespace(
            groups=[],
            current_screen=types.SimpleNamespace(set_group=lambda _g: None),
        )
        libqtile = types.ModuleType("libqtile")
        libqtile.hook = types.SimpleNamespace(subscribe=subscribe)
        libqtile.qtile = qt
        backend_win = types.ModuleType("libqtile.backend.base.window")
        backend_win.Window = object
        ipc_mod = types.ModuleType("libqtile.ipc")
        ipc_mod.Client = MagicMock()
        ipc_mod.IPCError = type("IPCError", (Exception,), {})
        log_mod = types.ModuleType("libqtile.log_utils")
        log_mod.logger = types.SimpleNamespace(debug=lambda *_a: None, error=lambda *_a: None)
        utils_mod = types.ModuleType("libqtile.utils")
        utils_mod.create_task = lambda coro: coro
        utils_mod.get_cache_dir = lambda: cache_dir
        settings_mod = types.ModuleType("modules.settings")
        settings_mod.IS_WAYLAND = True

        mod = _load_module(
            "modules/hooks/qalttab.py",
            "qalttab_audit",
            {
                "libqtile": libqtile,
                "libqtile.backend": types.ModuleType("libqtile.backend"),
                "libqtile.backend.base": types.ModuleType("libqtile.backend.base"),
                "libqtile.backend.base.window": backend_win,
                "libqtile.ipc": ipc_mod,
                "libqtile.log_utils": log_mod,
                "libqtile.utils": utils_mod,
                "modules.settings": settings_mod,
            },
        )

        assert mod.SOCKET_PATH == os.path.join(cache_dir, "qalttab.wayland-7")
        assert mod.SAVED_HISTORY_PATH == os.path.join(cache_dir, "focus_history.json")

        # reloaded resets to False even when True
        focused = []
        grp = types.SimpleNamespace(
            name="coding", label="code", focus=lambda w, warp=False: focused.append(w)
        )
        w1 = types.SimpleNamespace(wid=1, name="w1", group=grp, get_wm_class=list)
        w2 = types.SimpleNamespace(
            wid=2, name="w2", group=grp, get_wm_class=lambda: ["alacritty"]
        )
        detached = types.SimpleNamespace(wid=3, name="detached", group=None, get_wm_class=list)

        mod.reloaded = True
        mod.record_focus(w1)
        assert mod.reloaded is False
        assert mod.focus_history == [w1]

        mod.focus_history.append(detached)
        mod.record_focus(w2)
        assert mod.message["windows"][0]["class"] == "alacritty"
        assert mod.message["windows"][1]["class"] == "not set"

        mod.reloaded = True
        mod.cycle_windows(qt)
        assert mod.reloaded is False

        # remove_from_focus_history works even when window.group is None
        mod.focus_history.append(detached)
        mod.remove_from_focus_history(grp, detached)
        assert detached not in mod.focus_history

        # remove_from_history focuses focus_history[0]
        w3 = types.SimpleNamespace(
            wid=4, name="w3", group=grp, get_wm_class=lambda: ["term"], floating=False
        )
        mod.focus_history[:] = [w3, w2, w1]
        mod.remove_from_history(w3)
        assert focused[-1] is w2


def test_groups_popups_and_mutablescratch_fixes():
    qt = types.SimpleNamespace(
        core=types.SimpleNamespace(get_output_info=list),
        groups_map={},
        current_group=types.SimpleNamespace(name="coding"),
        current_window=None,
    )
    libqtile = types.ModuleType("libqtile")
    libqtile.qtile = qt
    libqtile.hook = types.SimpleNamespace(
        subscribe=types.SimpleNamespace(startup_complete=lambda f: f)
    )
    config_mod = types.ModuleType("libqtile.config")
    config_mod.DropDown = lambda *a, **kw: (a, kw)
    config_mod.EzKey = lambda *a, **kw: (a, kw)
    config_mod.Group = lambda *a, **kw: (a, kw)
    config_mod.Key = lambda *a, **kw: (a, kw)
    config_mod.ScratchPad = lambda *a, **kw: (a, kw)
    lazy_mod = types.ModuleType("libqtile.lazy")
    lazy_mod.lazy = _lazy_stub()
    log_mod = types.ModuleType("libqtile.log_utils")
    log_mod.logger = types.SimpleNamespace(warning=lambda *_a: None, info=lambda *_a: None)
    backend_base = types.ModuleType("libqtile.backend.base")
    backend_base.Window = object
    backend_mod = types.ModuleType("libqtile.backend")
    backend_mod.base = backend_base
    libqtile.backend = backend_mod

    ms_mod = _load_module(
        "extras/mutablescratch.py",
        "mutablescratch_audit",
        {
            "libqtile": libqtile,
            "libqtile.backend": backend_mod,
            "libqtile.backend.base": backend_base,
            "libqtile.lazy": lazy_mod,
            "libqtile.log_utils": log_mod,
        },
    )
    scratch = ms_mod.MutableScratch()
    assert not hasattr(scratch.qtile_startup, "func")  # not @lazy.function

    class _Win:
        def __init__(self):
            self.floating = False
            self.mutscratch = True
            self.groups = []

        def togroup(self, g):
            self.groups.append(g)

    w_a = _Win()
    qt.groups_map[""] = types.SimpleNamespace(windows=[w_a])
    scratch.qtile_startup(qt)
    assert w_a.floating is True
    assert scratch.win_stack == [w_a]

    # current_window is None returns safely without crashing
    scratch.add_current_window()(qt)
    scratch.remove()(qt)

    # set(win_stack) == set(group.windows) avoids spurious mismatch warning
    scratch.win_stack = [w_a]
    with patch.object(ms_mod.logger, "warning") as mock_warn:
        scratch._pop(qt, None)
    mock_warn.assert_not_called()

    # Weather popup & kill_window_popup
    popup_calls = []

    class _FakePopupLayout:
        def __init__(self, *args, **kwargs):
            self.configured = False
            self.width = 500
            self.height = 300
            self.controls = [MagicMock(), MagicMock(), MagicMock()]
            self.popup = types.SimpleNamespace(win=types.SimpleNamespace(window=MagicMock()))

        def _configure(self, _qtile):
            popup_calls.append("configure")
            self.configured = True

        def update_controls(self, **_kw):
            pass

        def show(self, **kw):
            popup_calls.append(("show", kw))

        def hide(self):
            popup_calls.append("hide")

    qe_mod = types.ModuleType("qtile_extras")
    qe_popup = types.ModuleType("qtile_extras.popup")
    qe_toolkit = types.ModuleType("qtile_extras.popup.toolkit")
    qe_toolkit.PopupAbsoluteLayout = _FakePopupLayout
    qe_toolkit.PopupRelativeLayout = _FakePopupLayout
    qe_toolkit.PopupText = lambda **_kw: types.SimpleNamespace()
    settings_mod = types.ModuleType("modules.settings")
    settings_mod.colors = {"darkblue": "#81a1c1"}
    settings_mod.settings = types.SimpleNamespace(text_font="mono", margin_size=10)
    funcs_mod = types.ModuleType("modules.functions")
    funcs_mod.location = lambda: "Bucharest,RO"

    popup_overrides = {
        "libqtile": libqtile,
        "libqtile.lazy": lazy_mod,
        "libqtile.log_utils": log_mod,
        "qtile_extras": qe_mod,
        "qtile_extras.popup": qe_popup,
        "qtile_extras.popup.toolkit": qe_toolkit,
        "modules.settings": settings_mod,
        "modules.functions": funcs_mod,
    }
    weather_popup_mod = _load_module(
        "modules/popups/weather.py", "weather_popup_audit", popup_overrides
    )
    qt_popup = types.SimpleNamespace(
        widgets_map={
            "weather": types.SimpleNamespace(foreground="#fff", info=lambda: {"offset": 10})
        },
        current_screen=types.SimpleNamespace(
            height=1080, bottom=types.SimpleNamespace(info=lambda: {"size": 36})
        ),
    )
    with (
        patch.dict(os.environ, {"HOME": "/synthetic-home"}),
        patch.object(
            weather_popup_mod.subprocess, "check_output", return_value=b"only one line\n"
        ) as co,
    ):
        weather_popup_mod.weather_popup(qt_popup)
    assert co.call_args.kwargs["timeout"] == 10
    assert co.call_args.args[0][0] == "/synthetic-home/bin/wttr.sh"
    assert not co.call_args.args[0][0].startswith("/home/ervin/")

    kill_popup_mod = _load_module(
        "modules/popups/kill_window_popup.py", "kill_popup_audit", popup_overrides
    )
    popup_calls.clear()
    win_obj = types.SimpleNamespace(name="term", kill=lambda: None)
    kill_popup_mod.close_app_with_warning_window(win_obj)
    kill_popup_mod.close_app_with_warning_window(win_obj)
    assert popup_calls.count("configure") == 1


def test_widget_fixes_checkupdates_bt_cputemp_uptime():
    class _FakeBackgroundPoll:
        def __init__(self, text="N/A", **_kw):
            self.text = text
            self.layout = types.SimpleNamespace(colour=None, font_size=None, width=10)
            self.bar = types.SimpleNamespace(horizontal=True, draw=lambda: None)
            self.callbacks = {}

        def add_defaults(self, defaults):
            for key, val, *_rest in defaults:
                if not hasattr(self, key):
                    setattr(self, key, val)

        def add_callbacks(self, cb):
            self.callbacks.update(cb)

        def can_draw(self):
            return True

        def draw(self):
            pass

        def force_update(self):
            pass

        def update(self, text):
            self.text = text

    class _FakeGenPollText(_FakeBackgroundPoll):
        pass

    base_mod = types.ModuleType("libqtile.widget.base")
    base_mod.BackgroundPoll = _FakeBackgroundPoll
    qe_mod = types.ModuleType("qtile_extras")
    qe_mod.widget = types.SimpleNamespace(GenPollText=_FakeGenPollText)
    qe_widget_mod = types.ModuleType("qtile_extras.widget")
    qe_widget_mod.modify = lambda *_a, **_kw: None
    psutil_mod = types.ModuleType("psutil")
    psutil_mod.sensors_temperatures = lambda: {
        "nvme": [types.SimpleNamespace(current=35.0)],
        "acpitz": [types.SimpleNamespace(current=48.0)],
    }
    settings_mod = types.ModuleType("modules.settings")
    settings_mod.colors = {
        "fg0": "#f5e0dc",
        "fg2": "#d9e0ee",
        "lightgreen": "#abe9b3",
        "red": "#f28fad",
        "darkblue": "#81a1c1",
    }
    settings_mod.settings = types.SimpleNamespace(font_size=20, text_font="mono")

    overrides = {
        "libqtile": types.ModuleType("libqtile"),
        "libqtile.widget": types.ModuleType("libqtile.widget"),
        "libqtile.widget.base": base_mod,
        "qtile_extras": qe_mod,
        "qtile_extras.widget": qe_widget_mod,
        "psutil": psutil_mod,
        "modules.settings": settings_mod,
    }

    chk = _load_module("extras/widgets/checkupdates.py", "chk_audit", overrides)
    w_chk = chk.CheckUpdates()
    w_chk.foreground = "initial"
    with patch.object(chk, "chkup", return_value="5"):
        res = w_chk.poll()
    assert res == "5"
    assert w_chk.foreground == "initial"  # poll() did not mutate on worker thread
    w_chk.update(res)
    assert w_chk.foreground == settings_mod.colors["red"]
    assert w_chk.layout.colour == settings_mod.colors["red"]

    bt = _load_module("extras/widgets/bt_bat.py", "bt_audit", overrides)
    w_bt = bt.BtBattery()
    w_bt.foreground = "initial"
    with patch.object(bt.subprocess, "check_output", return_value=b"L:5,R:80,C:-1"):
        res = w_bt.poll()
    assert res == " L:5,R:80"
    assert w_bt.foreground == "initial"  # poll() did not mutate on worker thread
    w_bt.update(res)
    assert w_bt.foreground == settings_mod.colors["red"]  # low battery stays red when case == -1

    w_bt.update(" L:80,R:80")
    assert w_bt.foreground == settings_mod.colors["lightgreen"]

    cpu = _load_module("extras/widgets/cputemp.py", "cputemp_audit", overrides)
    assert cpu.cpu_temp() == 48.0  # acpitz preferred over nvme
    with patch.object(cpu, "sensors_temperatures", return_value={}):
        assert cpu.CPUTemp().poll() == "N/A"

    up = _load_module("extras/widgets/uptime.py", "uptime_audit", overrides)
    with patch("builtins.open", MagicMock()) as m_open:
        m_open.return_value.__enter__.return_value.readline.return_value = "86400.0 0.0\n"
        assert up.get_uptime() == "up 1d"


def test_settings_theme_sync_screens_widgets_and_templates():
    # settings.py syncs theme with json/config.json
    with tempfile.TemporaryDirectory() as tmp:
        qdir = Path(tmp)
        (qdir / "json").mkdir()
        (qdir / "themes").mkdir()
        (qdir / "themes" / "catppuccin.json").write_text(
            (QTILE_DIR / "themes" / "catppuccin.json").read_text()
        )
        (qdir / "themes" / "nord.json").write_text(
            (QTILE_DIR / "themes" / "nord.json").read_text()
        )
        (qdir / "json" / "config.json").write_text(json.dumps({"theme": "nord"}))
        raw_settings = subprocess.check_output(
            [
                "chezmoi",
                "-S",
                str(REPO_ROOT),
                "execute-template",
                "--override-data",
                json.dumps(
                    {
                        "is_cloudtop": False,
                        "is_lenovo": True,
                        "openweather_api_key": 'a"b\\c\nd',
                    }
                ),
                "--file",
                str(QTILE_DIR / "json" / "settings.json.tmpl"),
            ],
            text=True,
        )
        parsed_settings = json.loads(raw_settings)
        assert parsed_settings["openweather_api_key"] == 'a"b\\c\nd'
        (qdir / "json" / "settings.json").write_text(raw_settings)

        matches_data = json.loads((QTILE_DIR / "json" / "matches.json").read_text())
        group_names = {g["name"] for g in parsed_settings["groups"]}
        assert group_names == set(matches_data.keys())

        models_mod = _load_module("modules/models.py", "models_audit")
        qtile_stub = types.SimpleNamespace(
            qtile_info=lambda: {"config_path": str(qdir / "config.py")},
            core=types.SimpleNamespace(name="x11"),
        )
        libqtile = types.ModuleType("libqtile")
        libqtile.qtile = qtile_stub
        config_mod = types.ModuleType("libqtile.config")
        config_mod.Match = lambda **kw: kw
        utils_mod = types.ModuleType("libqtile.utils")
        utils_mod.rgb = lambda c: (0, 0, 0, 1)
        borders_mod = types.ModuleType("qtile_extras.layout.decorations.borders")
        borders_mod.ConditionalBorderWidth = lambda **kw: kw
        borders_mod.CustomBorder = lambda **kw: kw

        settings_mod = _load_module(
            "modules/settings.py",
            "settings_audit",
            {
                "libqtile": libqtile,
                "libqtile.config": config_mod,
                "libqtile.utils": utils_mod,
                "qtile_extras": types.ModuleType("qtile_extras"),
                "qtile_extras.layout": types.ModuleType("qtile_extras.layout"),
                "qtile_extras.layout.decorations": types.ModuleType(
                    "qtile_extras.layout.decorations"
                ),
                "qtile_extras.layout.decorations.borders": borders_mod,
                "modules.models": models_mod,
            },
        )
        assert settings_mod.settings.theme == "nord"
        assert settings_mod.colors["bg0"] == "#2e3440"

    # screens.py generates distinct widget lists for 4+ X11 monitors and picks
    # the drag polling Screen kwarg supported by the installed Qtile version.
    bar_mod = types.ModuleType("libqtile.bar")
    bar_mod.Bar = lambda widgets, **_kw: types.SimpleNamespace(widgets=widgets)
    confreader_mod = types.ModuleType("libqtile.confreader")
    confreader_mod.Config = types.SimpleNamespace(__annotations__={"generate_screens": object})

    class _Screen037:
        def __init__(self, bottom, x11_drag_polling_rate=None):
            self.bottom = bottom
            self.x11_drag_polling_rate = x11_drag_polling_rate

    class _Screen038:
        def __init__(self, bottom, drag_polling_rate=None):
            self.bottom = bottom
            self.drag_polling_rate = drag_polling_rate

    config_mod = types.ModuleType("libqtile.config")
    config_mod.Screen = _Screen037
    libqtile = types.ModuleType("libqtile")
    libqtile.bar = bar_mod
    libqtile.confreader = confreader_mod
    libqtile.hook = MagicMock()
    libqtile.qtile = MagicMock()
    settings_stub = types.ModuleType("modules.settings")
    settings_stub.IS_WAYLAND = False
    settings_stub.bar_bg = "00000000"
    settings_stub.settings = types.SimpleNamespace(bar_height=36, margin_size=10)
    widgets_stub = types.ModuleType("modules.widgets")
    widgets_stub.build_widget_lists = lambda: ([object()], [object()], [object()])

    screens_mod = _load_module(
        "modules/screens.py",
        "screens_audit",
        {
            "libqtile": libqtile,
            "libqtile.bar": bar_mod,
            "libqtile.confreader": confreader_mod,
            "libqtile.config": config_mod,
            "modules.settings": settings_stub,
            "modules.widgets": widgets_stub,
        },
    )
    outputs = [types.SimpleNamespace(rect=types.SimpleNamespace(x=i * 1920)) for i in range(4)]
    screens = screens_mod.generate_screens(outputs)
    assert len(screens) == 4
    assert all(s.x11_drag_polling_rate == 60 for s in screens)
    widget_list_ids = {id(s.bottom.widgets) for s in screens}
    assert len(widget_list_ids) == 4

    config_mod.Screen = _Screen038
    screens_mod_038 = _load_module(
        "modules/screens.py",
        "screens_audit_038",
        {
            "libqtile": libqtile,
            "libqtile.bar": bar_mod,
            "libqtile.confreader": confreader_mod,
            "libqtile.config": config_mod,
            "modules.settings": settings_stub,
            "modules.widgets": widgets_stub,
        },
    )
    screens_038 = screens_mod_038.generate_screens(outputs[:2])
    assert all(s.drag_polling_rate == 60 for s in screens_038)

    # widgets.py: weather update_interval == 600 and distinct spacers in WidgetBox
    widgets_src = (QTILE_DIR / "modules" / "widgets.py").read_text()
    assert "update_interval=600" in widgets_src
    assert "children.extend([sm," not in widgets_src
    assert ", sm])" not in widgets_src

    # executable_get_firefox_theme.py resolves firefox_theme.json in the user's
    # config dir (avoiding hardcoded /home/ervin and read-only /nix/store paths)
    ff_src = (QTILE_DIR / "firefox_themes" / "executable_get_firefox_theme.py").read_text()
    assert "/home/ervin" not in ff_src
    assert 'os.environ.get("XDG_CONFIG_HOME")' in ff_src
    assert '"firefox_theme.json"' in ff_src


def test_config_reload_handles_symlinked_nix_store_submodules():
    """_reload_config_submodules_safe reloads symlinked submodules pointing into /nix/store."""
    confreader_mod = types.ModuleType("libqtile.confreader")
    confreader_mod.Config = types.SimpleNamespace(
        _reload_config_submodules=None,
        __annotations__={"generate_screens": object},
    )
    calls: list[tuple[list[object], bool]] = []

    class _FakeScreen:
        def __init__(self, bottom=None):
            self.bottom = bottom

        def _configure(self, qtile, index, x, y, width, height, group):
            # Mirror Qtile 0.37.1 layout_all() reading qtile.current_screen during _configure.
            assert qtile.current_screen is self
            self.qtile = qtile
            self.index = index
            self.rect = (x, y, width, height)
            self.group = group

    class _FakeQtile:
        def __init__(self, screens, outputs, available_group="g0"):
            self.screens = screens
            self._outputs = outputs
            self._available_group = available_group

        def get_output_info(self):
            return self._outputs

        def get_available_group(self, _index):
            return self._available_group

        def add_autogen_group(self, index):
            return f"autogen_{index + 1}"

        def _process_screens(self, reloading: bool = False) -> None:
            # Mirror Qtile 0.37.1 reading s.group on every existing screen.
            groups = [s.group for s in self.screens]
            calls.append((groups, reloading))
            if self._outputs:
                self.screens = [types.SimpleNamespace(group=groups[0] if groups else "g0")]
            else:
                self.screens = [types.SimpleNamespace()]

    config_mod = types.ModuleType("libqtile.config")
    config_mod.Output = lambda port, make, model, serial, rect: types.SimpleNamespace(
        port=port, make=make, model=model, serial=serial, rect=rect
    )
    config_mod.Screen = _FakeScreen
    config_mod.ScreenRect = lambda x, y, w, h: (x, y, w, h)
    core_mod = types.ModuleType("libqtile.core")
    manager_mod = types.ModuleType("libqtile.core.manager")
    manager_mod.Qtile = _FakeQtile
    libqtile = types.ModuleType("libqtile")
    libqtile.confreader = confreader_mod
    libqtile.config = config_mod
    libqtile.core = core_mod
    libqtile.hook = MagicMock()
    libqtile.qtile = MagicMock()
    modules_pkg = types.ModuleType("modules")
    for attr in (
        "apps_hooks",
        "extension_defaults",
        "floating_layout",
        "generate_screens",
        "groups",
        "idle_inhibitors",
        "idle_timers",
        "keys",
        "layouts",
        "misc_hooks",
        "mouse",
        "qalttab_hooks",
        "widget_defaults",
        "window_rules_hooks",
    ):
        setattr(modules_pkg, attr, None)
    settings_mod = types.ModuleType("modules.settings")
    settings_mod.IS_WAYLAND = False
    settings_mod.config_path = str(QTILE_DIR)
    settings_mod.load_runtime_config = lambda _path: {}

    cfg_mod = _load_module(
        "config.py",
        "qtile_config_reload_audit",
        {
            "libqtile": libqtile,
            "libqtile.confreader": confreader_mod,
            "libqtile.config": config_mod,
            "libqtile.core": core_mod,
            "libqtile.core.manager": manager_mod,
            "modules": modules_pkg,
            "modules.settings": settings_mod,
        },
    )

    # Guard is idempotent across config reloads.
    guarded = _FakeQtile._process_screens
    cfg_mod._install_process_screens_guard()
    assert _FakeQtile._process_screens is guarded

    # 1 -> 0 -> 1 keeps the configured screen and its group intact.
    configured = types.SimpleNamespace(group="media")
    qt = _FakeQtile([configured], [])
    qt._process_screens()
    assert qt.screens == [configured]
    assert calls == []
    qt._outputs = [object()]
    qt._process_screens()
    assert calls == [(["media"], False)]
    assert qt.screens[0].group == "media"

    # Start with 0 outputs creates one configured barless fallback screen, then recovers.
    calls.clear()
    qt_start = _FakeQtile([], [])
    qt_start._process_screens(reloading=False)
    assert calls == []
    assert len(qt_start.screens) == 1
    fallback = qt_start.screens[0]
    assert fallback.bottom is None
    assert fallback.qtile is qt_start
    assert fallback.index == 0
    assert fallback.rect == (0, 0, 1920, 1080)
    assert fallback.output.port == ""
    assert fallback.group == "g0"
    assert qt_start.current_screen is fallback
    qt_start._outputs = [object()]
    qt_start._process_screens()
    assert calls == [(["g0"], False)]
    assert qt_start.screens[0].group == "g0"

    # Reload with 0 outputs keeps previous screen size and uses add_autogen_group when needed.
    calls.clear()
    qt_reload = _FakeQtile([], [], available_group=None)
    qt_reload.current_screen = types.SimpleNamespace(width=1280, height=720)
    qt_reload._process_screens(reloading=True)
    assert calls == []
    assert len(qt_reload.screens) == 1
    assert qt_reload.screens[0].bottom is None
    assert qt_reload.screens[0].rect == (0, 0, 1280, 720)
    assert qt_reload.screens[0].output.port == ""
    assert qt_reload.screens[0].group == "autogen_1"
    assert qt_reload.screens[0].index == 0
    assert qt_reload.current_screen is qt_reload.screens[0]
    qt_reload._outputs = [object()]
    qt_reload._process_screens()
    assert calls == [(["autogen_1"], False)]
    assert qt_reload.screens[0].group == "autogen_1"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store_dir = root / "nix-store-pkg"
        store_dir.mkdir()
        qdir = root / "qtile"
        (qdir / "modules").mkdir(parents=True)

        store_cfg = store_dir / "config.py"
        store_cfg.write_text("# config\n")
        store_sub = store_dir / "keys.py"
        store_sub.write_text("X = 1\n")

        cfg_link = qdir / "config.py"
        cfg_link.symlink_to(store_cfg)
        sub_link = qdir / "modules" / "keys.py"
        sub_link.symlink_to(store_sub)

        fake_sub = types.ModuleType("_fake_qtile_symlink_sub")
        fake_sub.__file__ = str(sub_link)
        fake_sub.__spec__ = object()

        reloaded_mods: list[object] = []
        with (
            patch.dict(sys.modules, {"_fake_qtile_symlink_sub": fake_sub}),
            patch.object(cfg_mod.importlib, "reload", side_effect=reloaded_mods.append),
        ):
            cfg_mod._reload_config_submodules_safe(None, cfg_link)

        assert reloaded_mods == [fake_sub]


def test_qalttab_missing_history_does_not_mark_reloaded_or_warn():
    """First startup without focus_history.json leaves reloaded=False and logs no warning."""
    libqtile = types.ModuleType("libqtile")
    libqtile.hook = types.SimpleNamespace(
        subscribe=types.SimpleNamespace(
            user=lambda _name: (lambda fn: fn),
            client_focus=lambda fn: fn,
            group_window_remove=lambda fn: fn,
            client_killed=lambda fn: fn,
        )
    )
    libqtile.qtile = types.SimpleNamespace(groups=[], current_window=None)
    win_mod = types.ModuleType("libqtile.backend.base.window")
    win_mod.Window = object
    ipc_mod = types.ModuleType("libqtile.ipc")
    ipc_mod.Client = MagicMock()
    ipc_mod.IPCError = type("IPCError", (Exception,), {})
    warnings: list[object] = []
    log_mod = types.ModuleType("libqtile.log_utils")
    log_mod.logger = types.SimpleNamespace(
        warning=lambda *a, **kw: warnings.append((a, kw)),
        exception=lambda *a, **kw: None,
        error=lambda *a, **kw: None,
        debug=lambda *a, **kw: None,
    )
    utils_mod = types.ModuleType("libqtile.utils")
    with tempfile.TemporaryDirectory() as tmp:
        utils_mod.get_cache_dir = lambda: tmp
        utils_mod.create_task = MagicMock()
        settings_mod = types.ModuleType("modules.settings")
        settings_mod.IS_WAYLAND = True

        mod = _load_module(
            "modules/hooks/qalttab.py",
            "qalttab_missing_audit",
            {
                "libqtile": libqtile,
                "libqtile.backend": types.ModuleType("libqtile.backend"),
                "libqtile.backend.base": types.ModuleType("libqtile.backend.base"),
                "libqtile.backend.base.window": win_mod,
                "libqtile.ipc": ipc_mod,
                "libqtile.log_utils": log_mod,
                "libqtile.utils": utils_mod,
                "modules.settings": settings_mod,
            },
        )
        mod.load_focus_history(libqtile.qtile)
        assert mod.reloaded is False
        assert warnings == []

        # Corrupt JSON logs a warning and still does not set reloaded=True.
        Path(mod.SAVED_HISTORY_PATH).write_text("{not valid json")
        mod.load_focus_history(libqtile.qtile)
        assert mod.reloaded is False
        assert len(warnings) == 1
