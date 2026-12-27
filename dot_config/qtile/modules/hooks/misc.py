import contextlib
import os
import random
import signal
import subprocess
from pathlib import Path

from libqtile import hook, qtile
from libqtile.utils import send_notification

from modules.settings import is_headless


def _is_wayland() -> bool:
    core = getattr(qtile, "core", None)
    if core is None:
        return True
    return getattr(core, "name", "wayland") == "wayland"


def wallpaper_folder() -> Path:
    try:
        pictures_dir = subprocess.check_output(["xdg-user-dir", "PICTURES"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        pictures_dir = os.path.expanduser("~/Pictures")
    if not pictures_dir:
        pictures_dir = os.path.expanduser("~/Pictures")
    base_folder = Path(pictures_dir) / "wallpapers"
    rand_folder = base_folder / "rand"
    return rand_folder if rand_folder.is_dir() else base_folder


@hook.subscribe.screen_change
def change_wallpaper(event):
    if is_headless():
        return
    state_dir = os.path.expanduser("~/.local/share/wallpaper")
    os.makedirs(state_dir, exist_ok=True)
    lockscreen = os.path.join(state_dir, "lockscreen")
    wallpaper = os.path.realpath(lockscreen) if os.path.exists(lockscreen) else None
    if wallpaper is None:
        files = [path for path in wallpaper_folder().glob("*") if path.is_file()]
        if files:
            wallpaper = str(random.choice(files))
    if wallpaper is not None:
        if _is_wayland():
            subprocess.Popen(["run_wall_wl.sh", wallpaper, "all"])
        else:
            subprocess.Popen([os.path.expanduser("~/bin/run_wall.sh"), wallpaper, "all"])


@hook.subscribe.client_urgent_hint_changed
def client_urgency_change(client):
    if is_headless():
        return
    send_notification("qtile", f"{client.name} has changed its urgency state")


@hook.subscribe.startup
@hook.subscribe.screens_reconfigured
def set_x11_properties():
    if _is_wayland() or is_headless():
        return
    import psutil  # type: ignore

    for screen in qtile.screens:
        with contextlib.suppress(AttributeError):
            screen.bottom.window.window.set_property("ROUNDED_CORNERS_EXCLUDE", 1, "CARDINAL", 32)
    for proc in psutil.process_iter():
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            if proc.name() == "picom":
                proc.send_signal(signal.SIGUSR1)
