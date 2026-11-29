"""Regression test for the dictionary-shaped Qtile get_groups API and rofi layout script."""

import importlib.util
import inspect
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch


class _Client:
    def __init__(self):
        self.selected_layouts = []
        self.group = types.SimpleNamespace(setlayout=self.selected_layouts.append)

    def get_groups(self):
        return {"coding": {"layouts": ["columns", "max"]}}


def test_rofi_layout_handles_dictionary_groups_and_flags():
    captured_rofi = {}

    class _Rofi:
        def __init__(self, **kwargs):
            captured_rofi["init"] = kwargs

        def select(self, **kwargs):
            captured_rofi["select"] = kwargs
            return 0, 0

    with tempfile.TemporaryDirectory() as temp_dir:
        resource_dir = Path(temp_dir) / "resources/layout-icons"
        resource_dir.mkdir(parents=True)
        (resource_dir / "columns.png").touch()

        client_module = types.ModuleType("libqtile.command.client")
        _Client.__module__ = client_module.__name__
        client_module.InteractiveCommandClient = _Client
        command_module = types.ModuleType("libqtile.command")
        command_module.client = client_module
        libqtile = types.ModuleType("libqtile")
        libqtile.command = command_module
        rofi = types.ModuleType("rofi")
        rofi.Rofi = _Rofi

        overrides = {
            "libqtile": libqtile,
            "libqtile.command": command_module,
            "libqtile.command.client": client_module,
            "rofi": rofi,
        }

        path = Path(__file__).parents[1] / "dot_config/qtile/scripts/executable_rofi_layout.py"
        with (
            patch.dict(sys.modules, overrides),
            patch.object(
                inspect, "getfile", return_value=str(Path(temp_dir) / "command/client.py")
            ),
            patch("subprocess.run") as mock_run,
        ):
            spec = importlib.util.spec_from_file_location("rofi_layout", path)
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            layouts = module.main()

        assert layouts == ["columns", "max"]
        assert "-show-icons" in captured_rofi["init"]["rofi_args"]
        assert "show-icons" not in captured_rofi["init"]["rofi_args"]
        options = captured_rofi["select"]["options"]
        assert options[0].startswith(" columns\x00icon\x1f")
        assert options[1] == " max"
        mock_run.assert_called_once_with(["notify-send", "columns"], check=False)


if __name__ == "__main__":
    test_rofi_layout_handles_dictionary_groups_and_flags()
    print("PASS: rofi layout handles dictionary-shaped groups")
