from libqtile.command.base import expose_command
from qtile_extras import widget


class MouseOverClock(widget.Clock):
    defaults = [
        (
            "long_format",
            "%A %d %B %Y | %H:%M",
            "Format to show when mouse is over widget.",
        )
    ]

    def __init__(self, **config):
        widget.Clock.__init__(self, **config)
        self.add_defaults(MouseOverClock.defaults)
        self.short_format = self.format

    def mouse_enter(self, *args, **kwargs):
        self.format = self.long_format
        self.draw()

    def mouse_leave(self, *args, **kwargs):
        self.format = self.short_format
        self.draw()

    @expose_command()
    def toggle_format(self):
        if self.format == self.long_format:
            self.format = self.short_format
        else:
            self.format = self.long_format
        self.draw()
