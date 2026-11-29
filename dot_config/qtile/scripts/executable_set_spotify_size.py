#!/usr/bin/env python3
from time import sleep

from libqtile.command.client import InteractiveCommandClient


def apply_spotify_ratio(client: InteractiveCommandClient) -> bool:
    for win in client.windows():
        wm_class = win.get("wm_class") or []
        classes = [wm_class] if isinstance(wm_class, str) else wm_class
        if any(isinstance(cls, str) and "spotify" in cls.lower() for cls in classes):
            client.group["media"].layout.set_ratio(0.85)
            return True
    return False


def main() -> None:
    sleep(5)
    apply_spotify_ratio(InteractiveCommandClient())


if __name__ == "__main__":
    main()
