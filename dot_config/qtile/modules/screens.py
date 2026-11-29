from typing import Any

from libqtile import bar, confreader
from libqtile.config import Screen

from modules.settings import IS_WAYLAND, bar_bg, settings
from modules.widgets import build_widget_lists

bh = settings.bar_height
ms = settings.margin_size

# Known Lenovo Wayland displays (from wlr-randr)
PORT_INTERNAL = "eDP-1"
SERIAL_DP = "CN41010NQC"
SERIAL_HDMI = "CN410825SN"


def _statusbar(widgets, margin, size):
    return bar.Bar(widgets, size=size, margin=margin, background=bar_bg)


def _primary_screen(widgets):
    kwargs = {} if IS_WAYLAND else {"drag_polling_rate": 60}
    return Screen(
        bottom=_statusbar(widgets=widgets, size=bh, margin=[0, ms, ms, ms]),
        **kwargs,
    )


def _secondary_screen(widgets):
    if IS_WAYLAND:
        size = bh * 2 // 3
        margin = [0, ms - 5, ms - 5, ms - 5]
        kwargs = {}
    else:
        size = bh
        margin = [0, ms, ms, ms]
        kwargs = {"drag_polling_rate": 60}
    return Screen(bottom=_statusbar(widgets=widgets, size=size, margin=margin), **kwargs)


def generate_screens(outputs: list[Any]) -> list[Screen]:
    """Return one Screen per connected output (Wayland port/serial or X11 left-to-right)."""
    w1, w2, w3 = build_widget_lists()
    result: list[Screen] = []

    if IS_WAYLAND:
        if any(o.port == PORT_INTERNAL for o in outputs):
            result.append(_primary_screen(w1))
        if any(o.serial == SERIAL_DP for o in outputs):
            result.append(_secondary_screen(w2))
        if any(o.serial == SERIAL_HDMI for o in outputs):
            result.append(_secondary_screen(w3))
        for o in outputs:
            if o.port != PORT_INTERNAL and o.serial not in (SERIAL_DP, SERIAL_HDMI):
                if not result:
                    result.append(_primary_screen(w1))
                else:
                    _, w_extra, _ = build_widget_lists()
                    result.append(_secondary_screen(w_extra))
    else:
        for i, _o in enumerate(sorted(outputs, key=lambda o: o.rect.x)):
            if i == 0:
                result.append(_primary_screen(w1))
            elif i == 1:
                result.append(_secondary_screen(w2))
            elif i == 2:
                result.append(_secondary_screen(w3))
            else:
                _, w_extra, _ = build_widget_lists()
                result.append(_secondary_screen(w_extra))

    return result if result else [_primary_screen(w1)]


# Fallback for Qtile < 0.35 which does not support generate_screens
if "generate_screens" not in getattr(confreader.Config, "__annotations__", {}):
    _w1, _w2, _w3 = build_widget_lists()
    screens = [
        _primary_screen(_w1),
        _secondary_screen(_w2),
        _secondary_screen(_w3),
    ]
