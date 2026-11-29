import os

from libqtile.config import IdleInhibitor, IdleTimer, Match  # type: ignore
from libqtile.lazy import lazy

from .settings import IS_WAYLAND, settings

_LOCK_CMD = ["swaylock"] if IS_WAYLAND else settings.cmds.lock

idle_timers = (
    [
        IdleTimer(300, lazy.spawn(os.path.expandvars("$CARGO_HOME/bin/dpms-off"))),
        IdleTimer(301, lazy.spawn(_LOCK_CMD)),
        IdleTimer(330, lazy.spawn("systemctl suspend")),
    ]
    if IS_WAYLAND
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
