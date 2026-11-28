#!/usr/bin/env python3
"""Regression test for the dictionary-shaped Qtile get_groups API."""

import importlib.util
import inspect
import sys
import tempfile
import types
from pathlib import Path


class Client:
    def __init__(self):
        self.group = types.SimpleNamespace(setlayout=lambda _layout: None)

    def get_groups(self):
        return {"coding": {"layouts": ["columns", "max"]}}


class Rofi:
    def __init__(self, **_kwargs):
        pass

    def select(self, **_kwargs):
        return 0, 0


class Notification:
    def __init__(self, _message):
        pass

    def show(self):
        pass


with tempfile.TemporaryDirectory() as temp_dir:
    resource_dir = Path(temp_dir) / "resources/layout-icons"
    resource_dir.mkdir(parents=True)
    (resource_dir / "columns.png").touch()

    client_module = types.ModuleType("libqtile.command.client")
    Client.__module__ = client_module.__name__
    client_module.InteractiveCommandClient = Client
    command_module = types.ModuleType("libqtile.command")
    command_module.client = client_module
    libqtile = types.ModuleType("libqtile")
    libqtile.command = command_module
    notify2 = types.ModuleType("notify2")
    notify2.Notification = Notification
    rofi = types.ModuleType("rofi")
    rofi.Rofi = Rofi
    sys.modules.update(
        {
            "libqtile": libqtile,
            "libqtile.command": command_module,
            "libqtile.command.client": client_module,
            "notify2": notify2,
            "rofi": rofi,
        }
    )

    original_getfile = inspect.getfile
    inspect.getfile = lambda _object: str(Path(temp_dir) / "command/client.py")
    try:
        path = Path(__file__).parents[1] / "dot_config/qtile-wl/scripts/rofi_layout.py"
        spec = importlib.util.spec_from_file_location("rofi_layout", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.layouts == ["columns", "max"]
    finally:
        inspect.getfile = original_getfile

print("PASS: rofi layout handles dictionary-shaped groups")
