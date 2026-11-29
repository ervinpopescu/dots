import asyncio
import os
import subprocess

from libqtile import hook
from libqtile.log_utils import logger
from libqtile.utils import create_task

from modules.settings import IS_WAYLAND, config_path


@hook.subscribe.startup_once
def autostart():
    create_task(run_autostart()).add_done_callback(autostart_done)  # type: ignore


async def run_autostart():
    script = "~/bin/autostart-wl.sh" if IS_WAYLAND else "~/bin/autostart.sh"
    autostart_script = os.path.expanduser(script)
    with open(os.path.join(config_path, "autostart.log"), "w") as log_file:
        proc = await asyncio.create_subprocess_exec(
            autostart_script,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        return await proc.wait()


def autostart_done(return_code):
    logger.info(f"Autostart finished with return code {return_code}")
