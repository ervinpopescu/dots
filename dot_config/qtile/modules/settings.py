import json
import math
import os
import pathlib

from libqtile import qtile
from libqtile.config import Match
from libqtile.utils import rgb
from qtile_extras.layout.decorations.borders import ConditionalBorderWidth, CustomBorder

from modules.models import Settings

IS_WAYLAND = (
    getattr(getattr(qtile, "core", None), "name", None) == "wayland"
    or os.environ.get("QTILE_BACKEND") == "wayland"
)


def load_theme(path: str, theme: str) -> dict[str, str]:
    theme_file = os.path.join(path, "themes", f"{theme}.json")
    if not os.path.isfile(theme_file):
        raise FileNotFoundError(f'"{theme_file}" does not exist')
    with open(theme_file) as f:
        return json.load(f)


try:
    qtile_info = qtile.qtile_info()  # type: ignore
    config_path = str(pathlib.Path(qtile_info["config_path"]).parent.resolve())
except AttributeError:
    config_path = str(pathlib.Path(__file__).parent.parent.resolve())

with open(os.path.join(config_path, "json", "settings.json")) as f:
    settings = Settings(**json.load(f))

_config_file = os.path.join(config_path, "json", "config.json")
if os.path.isfile(_config_file):
    with open(_config_file) as f:
        _active_theme = json.load(f).get("theme")
    if isinstance(_active_theme, str) and _active_theme:
        settings.theme = _active_theme

colors = load_theme(config_path, settings.theme)
bar_bg = "2e344000"
decor_bg = colors["bg0"]


def rounded_corners(color_hex: str):
    rgba = rgb(color_hex)

    def _draw(ctx, bw, width, height):
        radius = int(bw / 2)
        degrees = math.pi / 180.0
        ctx.new_sub_path()
        ctx.arc(width - bw, bw, radius, -90 * degrees, 0 * degrees)
        ctx.arc(width - bw, height - bw, radius, 0 * degrees, 90 * degrees)
        ctx.arc(bw, height - bw, radius, 90 * degrees, 180 * degrees)
        ctx.arc(bw, bw, radius, 180 * degrees, 270 * degrees)
        ctx.close_path()
        ctx.set_line_width(bw)
        ctx.set_source_rgba(*rgba)  # type: ignore
        ctx.stroke()

    return _draw


if IS_WAYLAND:
    layout_defaults = {
        "margin": settings.margin_size,
        "border_width": ConditionalBorderWidth(
            matches=[(Match(title="qalttab"), 0)],
            default=4,
        ),
        "border_normal": CustomBorder(func=rounded_corners(colors["bg0"])),
        "border_focus": CustomBorder(func=rounded_corners(colors["purple"])),
    }
else:
    layout_defaults = {
        "margin": settings.margin_size,
        "border_width": 4,
        "border_normal": colors["bg0"],
        "border_focus": colors["purple"],
    }

widget_defaults = settings.widget_defaults.model_dump()
extension_defaults = widget_defaults.copy()
