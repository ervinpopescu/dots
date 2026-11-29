from typing import ClassVar

from libqtile.config import Match
from qtile_extras import widget


class TaskList(widget.TaskList):
    defaults: ClassVar[list] = []

    def __init__(self, **config):
        widget.TaskList.__init__(self, **config)
        self.add_defaults(TaskList.defaults)
        self.add_callbacks({"Button2": self.close_window})

    def close_window(self):
        if self.clicked:
            self.clicked.kill()

    def update(self, window=None):
        if not getattr(self, "configured", False) or not hasattr(self, "max_width"):
            return
        win = getattr(self.drawer, "_win", None)
        if win is not None and getattr(win, "scale", 1) == 0:
            return
        if not window or window in self.windows:
            self.draw()

    @property
    def windows(self):
        if self.qtile.core.name == "wayland":
            return [w for w in self.bar.screen.group.windows if w.match(~Match(title="qalttab"))]
        return self.bar.screen.group.windows
