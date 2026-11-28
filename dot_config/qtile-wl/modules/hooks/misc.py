import os
import random
import subprocess
from pathlib import Path

from libqtile import hook, qtile
from libqtile.utils import send_notification


def wallpaper_folder() -> Path:
    try:
        pictures_dir = subprocess.check_output(
            ["xdg-user-dir", "PICTURES"], text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        pictures_dir = os.path.expanduser("~/Pictures")
    if not pictures_dir:
        pictures_dir = os.path.expanduser("~/Pictures")
    base_folder = Path(pictures_dir) / "wallpapers"
    rand_folder = base_folder / "rand"
    return rand_folder if rand_folder.is_dir() else base_folder


@hook.subscribe.screen_change
def change_wallpaper(event):
    state_dir = os.path.expanduser("~/.local/share/wallpaper")
    os.makedirs(state_dir, exist_ok=True)
    lockscreen = os.path.join(state_dir, "lockscreen")
    wallpaper = os.path.realpath(lockscreen) if os.path.exists(lockscreen) else None
    if wallpaper is None:
        files = [path for path in wallpaper_folder().glob("*") if path.is_file()]
        if files:
            wallpaper = str(random.choice(files))
    if wallpaper is not None:
        subprocess.Popen(["run_wall_wl.sh", wallpaper, "all"])
    n_screens = len(qtile.get_screens())
    if n_screens == 3 or n_screens == 1:
        qtile.reconfigure_screens()
        qtile.reload_config()


@hook.subscribe.client_urgent_hint_changed
def client_urgency_change(client):
    send_notification("qtile", f"{client.name} has changed its urgency state")
