import importlib
import site
import sys
from pathlib import Path

from libqtile import confreader
from libqtile.config import Output, Screen, ScreenRect
from libqtile.core.manager import Qtile
from modules import (  # noqa: F401
    apps_hooks,
    extension_defaults,
    floating_layout,
    generate_screens,
    groups,
    idle_inhibitors,
    idle_timers,
    keys,
    layouts,
    misc_hooks,
    mouse,
    qalttab_hooks,
    widget_defaults,
    window_rules_hooks,
)
from modules.settings import IS_WAYLAND, config_path, load_runtime_config


def _reload_config_submodules_safe(self, path: Path) -> None:
    """Reload config submodules while skipping spec-less modules and site-packages/.venv.

    Upstream Qtile reloads every sys.modules entry whose __file__ lives under
    the config directory. When .venv is inside ~/.config/qtile/, that tries to
    reload __main__ (ModuleNotFoundError) and CFFI extensions like xcffib
    (TypeError from mixed FFI instances).
    """
    logical_folder = path.parent.absolute()
    folder = path.parent.resolve()
    config_file = path.resolve()
    logical_roots = {logical_folder, folder}
    managed_roots = {folder, config_file.parent}
    excluded_roots = {
        *(
            Path(p).resolve()
            for p in (*site.getsitepackages(), site.getusersitepackages(), sys.prefix)
            if p
        ),
        (folder / ".venv").resolve(),
    }
    for name, module in sys.modules.copy().items():
        module_file = getattr(module, "__file__", None)
        if name == "__main__" or module_file is None or getattr(module, "__spec__", None) is None:
            continue
        try:
            logical_path = Path(module_file).absolute()
            subpath = logical_path.resolve()
        except (OSError, TypeError, ValueError):
            continue
        in_config_tree = any(root in logical_path.parents for root in logical_roots) or any(
            root in subpath.parents for root in managed_roots
        )
        if subpath == config_file or not in_config_tree or not subpath.exists():
            continue
        if any(root == subpath or root in subpath.parents for root in excluded_roots):
            continue
        importlib.reload(module)


confreader.Config._reload_config_submodules = (  # type: ignore[method-assign]
    _reload_config_submodules_safe
)


def _install_process_screens_guard() -> None:
    """Keep configured screens when all outputs disappear.

    On Qtile 0.37.1, _process_screens() leaves an unconfigured Screen() without
    .group or .index when output_info is empty, which breaks reloads,
    get_screens, and later monitor reconnects. Qtile 0.38 keeps existing screens
    in that case, but still creates an unconfigured placeholder when
    self.screens is empty.
    """
    current = Qtile._process_screens
    if getattr(current, "_empty_output_guarded", False):
        return

    def _process_screens_safe(self, reloading: bool = False) -> None:
        if not self.get_output_info():
            if not self.screens:
                prev = getattr(self, "current_screen", None)
                width = getattr(prev, "width", 0) or 1920
                height = getattr(prev, "height", 0) or 1080
                grp = self.get_available_group(0) or self.add_autogen_group(0)
                scr = Screen()
                # Non-None port prevents Screen.__eq__ from matching a real output
                # of the same size and skipping group.set_screen() on reconnect.
                scr.output = Output("", None, None, None, ScreenRect(0, 0, width, height))
                scr.group = grp
                self.current_screen = scr
                self.screens = [scr]
                scr._configure(self, 0, 0, 0, width, height, grp)
            return
        return current(self, reloading=reloading)

    _process_screens_safe._empty_output_guarded = True  # type: ignore[attr-defined]
    Qtile._process_screens = _process_screens_safe  # type: ignore[method-assign]


_install_process_screens_guard()

config = load_runtime_config(config_path)
for key, val in config.items():
    if key != "theme":
        globals()[key] = val

focus_on_window_activation = "smart"

if IS_WAYLAND:
    from libqtile.backend.wayland.inputs import InputConfig

    wl_input_rules = {
        "type:touchpad": InputConfig(
            accel_profile="adaptive",
            pointer_accel=0.2,
            drag=True,
            natural_scroll=True,
            tap=True,
            middle_emulation=True,
        ),
    }

# Fallback for Qtile < 0.35 which does not support generate_screens
if "generate_screens" not in getattr(confreader.Config, "__annotations__", {}):
    from modules.screens import screens  # noqa: F401
