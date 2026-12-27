import asyncio
import os
import subprocess

from libqtile import hook
from libqtile.log_utils import logger
from libqtile.utils import create_task

from modules.settings import IS_WAYLAND, config_path, is_headless


@hook.subscribe.startup_once
def autostart():
    if is_headless():
        return
    create_task(run_autostart()).add_done_callback(autostart_done)  # type: ignore


async def run_autostart():
    script = "~/bin/autostart-wl.sh" if IS_WAYLAND else "~/bin/autostart.sh"
    autostart_script = os.path.expanduser(script)
    log_path = os.path.join(config_path, "autostart.log")
    log_file = await asyncio.to_thread(open, log_path, "w")
    try:
        proc = await asyncio.create_subprocess_exec(
            autostart_script,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        return await proc.wait()
    finally:
        await asyncio.to_thread(log_file.close)


def autostart_done(task):
    if task.cancelled():
        logger.warning("Autostart task was cancelled")
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Autostart failed: %s", exc)
        return
    logger.info("Autostart finished with return code %s", task.result())
