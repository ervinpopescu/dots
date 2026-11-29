import json
import os
from typing import TYPE_CHECKING, cast

from libqtile import hook, qtile
from libqtile.backend.base import Window  # type: ignore
from libqtile.log_utils import logger

if TYPE_CHECKING:
    from libqtile.core.manager import Core

from modules.matches import matches
from modules.settings import config_path, settings

with open(os.path.join(config_path, "json", "window_rules.json"), "r") as _f:
    _WINDOW_RULES: list[dict] = json.load(_f)


def get_screen_width_safe() -> int:
    if not TYPE_CHECKING and hasattr(qtile, "core") and getattr(qtile.core, "running", False):
        try:
            core = cast("Core", qtile.core)
            screen_info = core.get_output_info()
            if screen_info:
                return max(getattr(o, "rect", o).width for o in screen_info)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            logger.debug("Failed to query output width: %s", exc)
    return 1920


@hook.subscribe.client_new
def window_rules(client: Window):
    raw_wm_class = client.get_wm_class() or []
    wm_classes = [raw_wm_class] if isinstance(raw_wm_class, str) else list(raw_wm_class)
    role = client.get_wm_role() or None
    name = client.name or None

    for group, group_classes in matches.items():
        if any(cls in group_classes for cls in wm_classes):
            client.togroup(group)
            if client.group is not None:
                client.group.toscreen(toggle=False)
            break

    identifiers = {*wm_classes, role, name}
    for entry in _WINDOW_RULES:
        rule_class = entry.get("wm_class")
        rule_name = entry.get("name")
        class_ok = rule_class is None or rule_class in identifiers
        name_ok = rule_name is None or rule_name == name or rule_name in identifiers
        if not (class_ok and name_ok and (rule_class is not None or rule_name is not None)):
            continue

        rules = entry.get("rules", {})
        if "set_position_floating" in rules and rule_class == "gsimplecal":
            client.set_position_floating(
                x=get_screen_width_safe() - rules["w"] - settings.margin_size - 5,
                y=settings.bar_height + 2 * settings.margin_size,
            )
        if "set_size_floating" in rules:
            client.set_size_floating(w=rules["w"], h=rules["h"])
        if "toggle_floating" in rules:
            client.toggle_floating()
        if "center" in rules:
            client.center()
        if "keep_above" in rules:
            client.keep_above()
        if "toggle_fullscreen" in rules:
            client.toggle_fullscreen()
        return
