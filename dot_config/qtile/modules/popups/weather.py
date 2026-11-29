import contextlib
import os
import subprocess

from libqtile.lazy import lazy
from qtile_extras.popup.toolkit import PopupAbsoluteLayout, PopupText

from modules.functions import location
from modules.settings import settings


@lazy.function
def weather_popup(qtile):
    try:
        lines = (
            subprocess.check_output(
                [
                    os.path.expanduser("~/bin/wttr.sh"),
                    location(),
                    "?M?T?0",
                ],
                timeout=10,
            )
            .decode("utf-8")
            .splitlines()
        )
        wttr = "\n".join(lines[2:] if len(lines) >= 2 else lines) or "Weather unavailable"
    except (OSError, subprocess.SubprocessError):
        wttr = "Weather unavailable"

    controls = [
        PopupText(
            font=settings.text_font,
            pos_x=10,
            pos_y=10,
            fontsize=25,
            foreground="000000",
            text=wttr,
            width=500,
            height=300,
        )
    ]
    layout = PopupAbsoluteLayout(
        qtile,
        width=500,
        height=300,
        controls=controls,
        opacity=0.96,
        background=qtile.widgets_map["weather"].foreground,
        initial_focus=None,
    )
    widget_offset = qtile.widgets_map["weather"].info()["offset"]
    screen_height = qtile.current_screen.height
    if not layout.configured:
        layout._configure(qtile)
    with contextlib.suppress(AttributeError):
        layout.popup.win.window.set_property("ROUNDED_CORNERS_EXCLUDE", 0, "CARDINAL", 32)
    layout.show(
        x=widget_offset + settings.margin_size,
        y=screen_height
        - layout.height
        - qtile.current_screen.bottom.info()["size"]
        - settings.margin_size,
        warp_pointer=True,
    )
