#!/usr/bin/env python3

import subprocess

from libqtile.command.client import InteractiveCommandClient

c = InteractiveCommandClient()
current_group = c.group.info()["name"]

if current_group != "media":
    c.screen.toggle_group("media")
subprocess.call("dex /usr/share/applications/spotify.desktop", shell=True)
