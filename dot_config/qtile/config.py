import importlib
import site
import sys
from pathlib import Path

from libqtile import confreader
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
