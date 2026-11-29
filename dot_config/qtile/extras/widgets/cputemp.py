from typing import Any, ClassVar

from modules.settings import colors, settings
from psutil import sensors_temperatures  # type: ignore
from qtile_extras import widget


def cpu_temp():
    temps = sensors_temperatures()
    for key in ("k10temp", "coretemp", "acpitz"):
        if temps.get(key):
            return temps[key][0].current
    for entries in temps.values():
        if entries:
            return entries[0].current
    return None


class CPUTemp(widget.GenPollText):
    defaults: ClassVar[list[tuple[str, Any, str]]] = [
        ("update_interval", 5, ""),
        ("padding", 10, ""),
        ("font", settings.text_font, ""),
        ("fontsize", 34, ""),
        ("foreground", colors["darkblue"], ""),
    ]

    def __init__(self, **config):
        widget.GenPollText.__init__(self, **config)
        self.add_defaults(CPUTemp.defaults)

    def poll(self):
        temp = cpu_temp()
        if temp is None:
            return "N/A"
        data = int(temp)
        self.foreground = colors["red"] if data > 65 else colors["lightgreen"]
        return f"{data}°C"
