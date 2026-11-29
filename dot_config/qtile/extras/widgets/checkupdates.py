import shutil
import subprocess
from typing import Any, ClassVar

from libqtile.widget.base import BackgroundPoll
from modules.settings import colors
from qtile_extras.widget import modify


def chkup():
    try:
        num = len(subprocess.check_output("checkupdates").decode("utf-8").splitlines())
        return str(num)
    except subprocess.CalledProcessError as e:
        if e.returncode in (0, 2):
            return "0"
        shutil.rmtree("/tmp/checkup-db-1000", ignore_errors=True)
        return "0"
    except OSError:
        return "0"


class CheckUpdates(BackgroundPoll):
    defaults: ClassVar[list[tuple[str, Any, str]]] = [
        ("update_interval", 3600, "Update interval in seconds"),
        ("padding", 5, ""),
        ("fontsize", 12, ""),
        ("foreground", colors["fg2"], ""),
    ]

    def __init__(self, **config):
        super().__init__("0", **config)
        modify(CheckUpdates, initialise=False)
        self.add_defaults(CheckUpdates.defaults)

    def poll(self):
        return chkup()

    def update(self, text):
        self.foreground = colors["lightgreen"] if text == "0" else colors["red"]
        if getattr(self, "layout", None):
            self.layout.colour = self.foreground
        super().update(text)
