import contextlib
import json
import math
import os
import pathlib
import tempfile

from libqtile import qtile
from libqtile.config import Match
from libqtile.utils import rgb
from qtile_extras.layout.decorations.borders import ConditionalBorderWidth, CustomBorder

from modules.models import Settings

IS_WAYLAND = (
    getattr(getattr(qtile, "core", None), "name", None) == "wayland"
    or os.environ.get("QTILE_BACKEND") == "wayland"
)


def is_headless() -> bool:
    return os.environ.get("QTILE_HEADLESS") == "1"


DEFAULT_CONFIG = {
    "auto_fullscreen": True,
    "auto_minimize": True,
    "bring_front_click": False,
    "cursor_warp": True,
    "floats_kept_above": True,
    "follow_mouse_focus": True,
    "reconfigure_screens": True,
    "theme": "catppuccin",
    "wl_xcursor_size": 30,
    "wl_xcursor_theme": "Bibata-Modern-Ice",
    "wmname": "LG3D",
    "x11_fake_transparency": True,
}


def load_runtime_config(config_path: str) -> dict:
    config_file = os.path.join(config_path, "json", "config.json")
    try:
        with open(config_file) as f:
            return json.load(f)
    except FileNotFoundError:
        config_dir = os.path.dirname(config_file)
        os.makedirs(config_dir, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=config_dir, prefix=".config.json.", delete=False
            ) as temporary:
                temporary_path = temporary.name
                json.dump(DEFAULT_CONFIG, temporary, indent=2)
                temporary.write("\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.link(temporary_path, config_file)
            return DEFAULT_CONFIG.copy()
        except FileExistsError:
            with open(config_file) as f:
                return json.load(f)
        finally:
            if temporary_path is not None:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary_path)


def load_theme(path: str, theme: str) -> dict[str, str]:
    theme_file = os.path.join(path, "themes", f"{theme}.json")
    if not os.path.isfile(theme_file):
        raise FileNotFoundError(f'"{theme_file}" does not exist')
    try:
        with open(theme_file) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f'could not load theme "{theme}"') from error


try:
    qtile_info = qtile.qtile_info()  # type: ignore
    config_path = str(pathlib.Path(qtile_info["config_path"]).parent.resolve())
except AttributeError:
    config_path = str(pathlib.Path(__file__).parent.parent.resolve())

try:
    with open(os.path.join(config_path, "json", "settings.json")) as f:
        settings = Settings(**json.load(f))
except (OSError, json.JSONDecodeError, ValueError) as error:
    raise RuntimeError("could not load Qtile settings") from error

_config_file = os.path.join(config_path, "json", "config.json")
if os.path.isfile(_config_file):
    try:
        with open(_config_file) as f:
            _active_theme = json.load(f).get("theme")
    except (OSError, json.JSONDecodeError):
        _active_theme = None
    if isinstance(_active_theme, str) and _active_theme:
        settings.theme = _active_theme

if not settings.openweather_api_key:
    settings.openweather_api_key = os.environ.get("OPENWEATHER_API_KEY") or None

colors = load_theme(config_path, settings.theme)
bar_bg = "2e344000"
decor_bg = colors["bg0"]


def rounded_corners(color_hex: str):
    rgba = rgb(color_hex)

    def _draw(ctx, bw, width, height):
        radius = bw // 2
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
