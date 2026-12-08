#!/usr/bin/env python3

import argparse
import contextlib
import shlex
import subprocess
from time import sleep

import psutil
from libqtile.command.client import InteractiveCommandClient


def check_if_process_running(process_name):
    """
    Check if there is any running process that contains the given name processName.
    """
    # Iterate over the all the running process
    for proc in psutil.process_iter():
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            # Check if process name contains the given name string.
            if process_name.lower() in proc.name().lower():
                return True
    return False


def main():
    parser = argparse.ArgumentParser(description="open Markdown preview in qt window")
    parser.add_argument(
        "url",
        nargs="?",
        default=None,
        help="url to open in qt window",
    )
    parser.add_argument(
        "-f",
        "--file",
        dest="file",
        default=None,
        help="file to open in qt window",
    )
    args = parser.parse_args()
    if not args.url and not args.file:
        parser.error("either url or --file is required")

    c = InteractiveCommandClient()
    if check_if_process_running("qt_html.py"):
        subprocess.run(["pkill", "-9", "qt_html.py"])
    cmd = ["qt_html.py"]
    if args.file is not None:
        cmd.extend(["-f", args.file])
    else:
        cmd.extend(["-u", args.url])
    c.spawn(shlex.join(cmd))
    c.group.setlayout("monadtall")
    sleep(1)
    c.group.focus_back()


if __name__ == "__main__":
    main()
