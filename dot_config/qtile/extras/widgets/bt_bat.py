import os
import subprocess
from typing import Any, ClassVar

from libqtile.widget.base import BackgroundPoll
from modules.settings import colors, settings
from qtile_extras.widget import modify


class BtBattery(BackgroundPoll):
    defaults: ClassVar[list[tuple[str, Any, str]]] = [
        ("update_interval", 60, "Update interval in seconds"),
        ("fontsize", 20, ""),
        ("foreground", colors.get("fg2", "#ffffff"), ""),
    ]

    def __init__(self, **config):
        super().__init__("", **config)
        modify(BtBattery, initialise=False)
        self.add_defaults(BtBattery.defaults)
        self.add_callbacks({"Button3": self.force_update})

    def poll(self):
        try:
            data = (
                subprocess.check_output(
                    os.path.expanduser("~/bin/bt-bat.py"),
                    timeout=10,
                )
                .decode()
                .strip()
            )
        except (OSError, subprocess.SubprocessError):
            return " err"

        if data == "":
            return ""

        try:
            val = int(data)
            return f" {val}"
        except ValueError:
            if ",C:-1" in data:
                data = data.replace(",C:-1", "")
            return f" {data}"

    def _apply_style_for_text(self, text: str) -> None:
        payload = text.removeprefix("").strip()
        if payload == "":
            self.foreground = colors.get("fg0", "#ffffff")
            return
        if payload == "err":
            return

        try:
            val = int(payload)
        except ValueError:
            parts = {}
            for item in payload.split(","):
                if ":" not in item:
                    return
                key, raw_val = item.split(":", 1)
                try:
                    parts[key] = int(raw_val)
                except ValueError:
                    return

            left = parts.get("L", -1)
            right = parts.get("R", -1)
            case = parts.get("C", -1)

            low_left = left != -1 and left <= 10
            low_right = right != -1 and right <= 10
            low_case = case != -1 and case <= 30

            if low_left or low_right or low_case:
                self.foreground = colors.get("red", "#ff0000")
            elif left > 10 or right > 10 or case > 30:
                self.foreground = colors.get("lightgreen", "#00ff00")
        else:
            self.fontsize = settings.font_size + 4
            if val > 10:
                self.foreground = colors.get("lightgreen", "#00ff00")
            else:
                self.foreground = colors.get("red", "#ff0000")

    def update(self, text):
        self._apply_style_for_text(text)
        if getattr(self, "layout", None):
            self.layout.colour = self.foreground
            if getattr(self, "fontsize", None) is not None:
                self.layout.font_size = self.fontsize
        super().update(text)
