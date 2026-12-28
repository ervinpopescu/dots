import inspect
from typing import Any

from libqtile import bar, confreader, hook, qtile
from libqtile.config import Screen

from modules.settings import IS_WAYLAND, bar_bg, settings
from modules.widgets import build_widget_lists

bh = settings.bar_height
ms = settings.margin_size

# Qtile 0.38 renamed x11_drag_polling_rate to drag_polling_rate; Nix pins 0.37.1.
_DRAG_POLLING_KWARG = (
    "drag_polling_rate"
    if "drag_polling_rate" in inspect.signature(Screen.__init__).parameters
    else "x11_drag_polling_rate"
)
_X11_SCREEN_KWARGS = {} if IS_WAYLAND else {_DRAG_POLLING_KWARG: 60}

# Known Lenovo Wayland displays (from wlr-randr)
PORT_INTERNAL = "eDP-1"
SERIAL_DP = "CN41010NQC"
SERIAL_HDMI = "CN410825SN"


def _statusbar(widgets, margin, size):
    return bar.Bar(widgets, size=size, margin=margin, background=bar_bg)


def _primary_screen(widgets):
    return Screen(
        bottom=_statusbar(widgets=widgets, size=bh, margin=[0, ms, ms, ms]),
        **_X11_SCREEN_KWARGS,
    )


def _secondary_screen(widgets):
    if IS_WAYLAND:
        size = bh * 2 // 3
        margin = [0, ms - 5, ms - 5, ms - 5]
    else:
        size = bh
        margin = [0, ms, ms, ms]
    return Screen(
        bottom=_statusbar(widgets=widgets, size=size, margin=margin), **_X11_SCREEN_KWARGS
    )


_generated_screens: list[Screen] = []


def _screen_widgets(screen: Screen) -> list[Any]:
    widgets: list[Any] = []
    for position in ("top", "bottom", "left", "right"):
        gap = getattr(screen, position, None)
        for widget in getattr(gap, "widgets", ()):
            widgets.append(widget)
            widgets.extend(getattr(widget, "widgets", ()))
    return widgets


@hook.subscribe.screens_reconfigured
def drop_replaced_screens():
    """Finish the change to the screens that generate_screens made.

    Screen.__eq__ compares outputs, so after a mode change Qtile sees the old
    Screen of an output as still in use. It keeps the old bar on the display
    and the old Screen, with the old size, as the current one.
    """
    if not qtile.screens:
        return

    previous = list(_generated_screens)
    _generated_screens[:] = qtile.screens
    qtile.current_screen = next(
        (screen for screen in qtile.screens if screen == qtile.current_screen),
        qtile.screens[0],
    )
    current = {id(screen) for screen in qtile.screens}
    replaced_widgets: set[int] = set()
    for screen in previous:
        if id(screen) not in current and getattr(screen, "qtile", None) is not None:
            screen.finalize_gaps()
            for widget in _screen_widgets(screen):
                replaced_widgets.add(id(widget))
                if getattr(widget, "configured", False) and not getattr(
                    widget, "finalized", False
                ):
                    widget.finalize()

    if replaced_widgets and hasattr(qtile, "widgets_map"):
        active = [w for w in qtile.widgets_map.values() if id(w) not in replaced_widgets]
        qtile.widgets_map.clear()
        for widget in active:
            qtile.register_widget(widget)
        if hasattr(qtile, "renamed_widgets"):
            qtile.renamed_widgets.clear()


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

    result = result or [_primary_screen(w1)]
    _generated_screens.extend(result)
    return result


# Fallback for Qtile < 0.35 which does not support generate_screens
if "generate_screens" not in getattr(confreader.Config, "__annotations__", {}):
    _w1, _w2, _w3 = build_widget_lists()
    screens = [
        _primary_screen(_w1),
        _secondary_screen(_w2),
        _secondary_screen(_w3),
    ]
