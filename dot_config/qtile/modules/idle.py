import os

from libqtile.config import IdleInhibitor, IdleTimer, Match  # type: ignore
from libqtile.lazy import lazy

from .settings import IS_WAYLAND, settings

_LOCK_CMD = ["swaylock"] if IS_WAYLAND else settings.cmds.lock

# The qtile-vnc session has no screen to blank and no local user to lock out,
# and a suspend would take the whole host away from the remote user.
_IS_HEADLESS = os.environ.get("QTILE_HEADLESS") == "1"

idle_timers = (
    [
        IdleTimer(300, lazy.spawn(os.path.expandvars("$CARGO_HOME/bin/dpms-off"))),
        IdleTimer(301, lazy.spawn(_LOCK_CMD)),
        IdleTimer(330, lazy.spawn("systemctl suspend")),
    ]
    if IS_WAYLAND and not _IS_HEADLESS
    else []
)

idle_inhibitors = (
    [
        IdleInhibitor(match=Match(wm_class="vlc"), when="fullscreen"),
        IdleInhibitor(match=Match(wm_class="firefox"), when="fullscreen"),
    ]
    if IS_WAYLAND
    else []
)
