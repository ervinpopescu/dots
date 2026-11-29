from .groups import groups
from .hooks import apps as apps_hooks
from .hooks import misc as misc_hooks
from .hooks import qalttab as qalttab_hooks
from .hooks import window_rules as window_rules_hooks
from .idle import idle_inhibitors, idle_timers
from .keys import keys
from .layouts import floating_layout, layouts
from .mouse import mouse
from .screens import generate_screens
from .settings import colors, extension_defaults, widget_defaults

__all__ = [
    "apps_hooks",
    "colors",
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
]
