from operator import mod
from typing import Any, ClassVar

from modules.settings import colors
from qtile_extras import widget


def get_uptime():
    with open("/proc/uptime", "r") as f:
        seconds = int(float(f.readline().split()[0]))
        days = seconds // 86400
        hours = mod(seconds, 86400) // 3600
    if days == 0:
        return f"up {hours}h"
    return f"up {days}d" if hours == 0 else f"up {days}d,{hours}h"


class Uptime(widget.GenPollText):
    defaults: ClassVar[list[tuple[str, Any, str]]] = [
        ("update_interval", 3600, "Update interval in seconds"),
        ("padding", 5, ""),
        ("fontsize", 13, ""),
        ("foreground", colors["fg2"], ""),
        (
            "func",
            lambda: str(get_uptime()),
        ),
    ]

    def __init__(self, **config):
        widget.GenPollText.__init__(self, **config)
        self.add_defaults(Uptime.defaults)
