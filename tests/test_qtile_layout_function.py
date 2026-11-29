"""Regression test for set_layout_all not mutating qtile.groups or scratch groups."""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch


class _Lazy:
    @staticmethod
    def function(function):
        return function


class _Group:
    def __init__(self, name, layout):
        self.name = name
        self.layout_name = layout
        self.layouts = []

    def eval(self, _expression):
        return (None, self.layout_name)

    def setlayout(self, layout):
        self.layout_name = layout
        self.layouts.append(layout)


def test_set_layout_all_preserves_qtile_groups():
    libqtile = types.ModuleType("libqtile")
    bar = types.ModuleType("libqtile.bar")
    bar.Bar = type("Bar", (), {})
    core_manager = types.ModuleType("libqtile.core.manager")
    core_manager.Qtile = object
    floating = types.ModuleType("libqtile.layout.floating")
    floating.Floating = type("Floating", (), {})
    lazy_module = types.ModuleType("libqtile.lazy")
    lazy_module.lazy = _Lazy()
    log_utils = types.ModuleType("libqtile.log_utils")
    log_utils.logger = types.SimpleNamespace(info=lambda *_args: None)
    utils_module = types.ModuleType("libqtile.utils")
    utils_module.send_notification = lambda *_args: None
    settings_module = types.ModuleType("modules.settings")
    settings_module.settings = types.SimpleNamespace(
        margin_size=10,
        groups=[
            types.SimpleNamespace(name="one", layout="columns"),
            types.SimpleNamespace(name="two", layout="tile"),
        ],
    )
    names_module = types.ModuleType("modules.widget_names")
    names_module.GROUPBOX = "groupbox"

    overrides = {
        "libqtile": libqtile,
        "libqtile.bar": bar,
        "libqtile.core.manager": core_manager,
        "libqtile.layout.floating": floating,
        "libqtile.lazy": lazy_module,
        "libqtile.log_utils": log_utils,
        "libqtile.utils": utils_module,
        "modules.settings": settings_module,
        "modules.widget_names": names_module,
    }

    path = Path(__file__).parents[1] / "dot_config/qtile/modules/functions.py"
    with patch.dict(sys.modules, overrides):
        spec = importlib.util.spec_from_file_location("qtile_functions", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

    qtile = types.SimpleNamespace(
        groups=[
            _Group("one", "columns"),
            _Group("two", "tile"),
            _Group("scratchpad", "scratchpad"),
            _Group("", "bsp"),
        ]
    )
    module.set_layout_all(qtile)
    module.set_layout_all(qtile)
    assert len(qtile.groups) == 4
    assert qtile.groups[2].layout_name == "scratchpad"
    assert qtile.groups[3].layout_name == "bsp"
    assert qtile.groups[0].layouts == ["max", "columns"]
    assert qtile.groups[1].layouts == ["max", "tile"]


if __name__ == "__main__":
    test_set_layout_all_preserves_qtile_groups()
    print("PASS: set_layout_all preserves qtile.groups across repeated calls")
