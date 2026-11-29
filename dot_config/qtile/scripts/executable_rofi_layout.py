#!/usr/bin/env python3

import inspect
import os
import pathlib
import subprocess

from libqtile.command.client import InteractiveCommandClient
from rofi import Rofi


def main() -> list[str]:
    c = InteractiveCommandClient()
    groups = c.get_groups()
    first_group = next(iter(groups))
    layouts: list[str] = groups[first_group]["layouts"]

    folder = f"{pathlib.Path(inspect.getfile(InteractiveCommandClient)).parent.parent}/resources/layout-icons/"
    icons = sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    options = [f" {layout}" for layout in layouts]

    for icon in icons:
        for i, layout in enumerate(layouts):
            if layout in icon:
                options[i] = f" {layout}\x00icon\x1f{folder}{icon}"

    r = Rofi(
        lines=len(layouts),
        rofi_args=[
            "-config",
            os.path.join(
                os.path.expanduser("~"),
                ".config",
                "rofi",
                "layouts.rasi",
            ),
            "-show-icons",
        ],
    )
    index, key = r.select(
        prompt="Select layout",
        options=options,
    )

    if key == 0 and 0 <= index < len(layouts):
        subprocess.run(["notify-send", layouts[index]], check=False)
        c.group.setlayout(layouts[index])

    return layouts


if __name__ == "__main__":
    main()
