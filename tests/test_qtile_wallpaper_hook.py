"""Exercise wallpaper hook state handling without a display or wallpaper process."""

import importlib.util
import os
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch


class _Subscribe:
    def __getattr__(self, _name):
        return lambda function: function


class _Qtile:
    def __init__(self):
        self.calls = []

    def get_screens(self):
        return [object(), object()]

    def reconfigure_screens(self):
        self.calls.append("reconfigure_screens")

    def reload_config(self):
        self.calls.append("reload_config")


def test_wallpaper_hook_state_handling():
    qtile = _Qtile()
    libqtile = types.ModuleType("libqtile")
    libqtile.hook = types.SimpleNamespace(subscribe=_Subscribe())
    libqtile.qtile = qtile
    utils = types.ModuleType("libqtile.utils")
    utils.send_notification = lambda *_args: None
    settings_mod = types.ModuleType("modules.settings")
    settings_mod.is_headless = lambda: False

    path = Path(__file__).parents[1] / "dot_config/qtile/modules/hooks/misc.py"
    with patch.dict(
        sys.modules,
        {
            "libqtile": libqtile,
            "libqtile.utils": utils,
            "modules": types.ModuleType("modules"),
            "modules.settings": settings_mod,
        },
    ):
        spec = importlib.util.spec_from_file_location("qtile_misc", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

    with tempfile.TemporaryDirectory() as temp_dir, patch.dict(os.environ, {"HOME": temp_dir}):
        state_dir = Path(temp_dir) / ".local/share/wallpaper"
        calls = []
        with (
            patch.object(module.subprocess, "Popen", side_effect=lambda argv: calls.append(argv)),
            patch.object(
                module.subprocess,
                "check_output",
                side_effect=lambda _argv, text: str(Path(temp_dir) / "Pictures"),
            ),
        ):
            module.change_wallpaper(None)
            assert calls == []
            assert state_dir.is_dir()

            fallback = Path(temp_dir) / "Pictures/wallpapers/fallback.png"
            fallback.parent.mkdir(parents=True)
            fallback.touch()
            module.change_wallpaper(None)
            assert calls[-1] == ["run_wall_wl.sh", str(fallback), "all"]

            wallpaper = Path(temp_dir) / "wallpaper with spaces.png"
            wallpaper.touch()
            (state_dir / "lockscreen").symlink_to(wallpaper)
            module.change_wallpaper(None)
            assert calls[-1] == ["run_wall_wl.sh", str(wallpaper), "all"]


if __name__ == "__main__":
    test_wallpaper_hook_state_handling()
    print("PASS: wallpaper hook handles missing and space-containing state")
