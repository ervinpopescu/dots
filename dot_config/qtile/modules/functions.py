import contextlib
import json
import os
import subprocess

import psutil  # type: ignore
from libqtile.bar import Bar
from libqtile.core.manager import Qtile
from libqtile.layout.floating import Floating
from libqtile.lazy import lazy
from libqtile.log_utils import logger
from libqtile.utils import send_notification

from modules.settings import settings
from modules.widget_names import GROUPBOX

ms = settings.margin_size
group_layouts = [g.layout for g in settings.groups]
MARGIN_SIZE_DELTA = ms


@lazy.function
def window_to_prev_group(qtile: Qtile):
    i = qtile.groups.index(qtile.current_group)
    if qtile.current_window is not None and i > 0:
        qtile.current_window.togroup(qtile.groups[i - 1].name)
        qtile.current_screen.toggle_group(qtile.groups[i - 1])  # type: ignore


@lazy.function
def window_to_next_group(qtile: Qtile):
    i = qtile.groups.index(qtile.current_group)
    if qtile.current_window is not None and i < len(settings.groups) - 1:
        qtile.current_window.togroup(qtile.groups[i + 1].name)
        qtile.current_screen.toggle_group(qtile.groups[i + 1])  # type: ignore


@lazy.function
def switch_win_in_group(qtile: Qtile):
    focus_history = [win for win in qtile.current_group.focus_history if win.name != "qalttab"]
    if len(focus_history) >= 2:
        qtile.current_group.focus(focus_history[-2])


@lazy.function
def toggle_minimize_all(qtile: Qtile, current_group: bool = False):
    target_groups = [qtile.current_group] if current_group else qtile.groups
    for group in target_groups:
        for win in group.windows:
            win.minimized = not win.minimized
            if not win.minimized:
                group.layout_all()


@lazy.function
def groupbox_disable_drag(qtile: Qtile):
    widget = qtile.widgets_map[GROUPBOX]
    widget.disable_drag = widget.disable_drag is not True  # type: ignore


@lazy.function
def set_layout_all(qtile: Qtile):
    """Toggle layout for all groups between max and default."""
    groups = list(qtile.groups)
    configured_names = {g.name for g in settings.groups if hasattr(g, "name")}
    if configured_names:
        groups = [g for g in groups if g.name in configured_names]
        default_layouts = {g.name: g.layout for g in settings.groups}
        if all(g.eval("self.layout.name")[1] == "max" for g in groups):
            for group in groups:
                group.setlayout(default_layouts[group.name])
        else:
            for g in groups:
                g.setlayout("max")
    else:
        groups = [g for g in groups if getattr(g, "name", "") not in ("", "scratchpad")]
        if all(g.eval("self.layout.name")[1] == "max" for g in groups):
            for group, layout in zip(groups, group_layouts):
                group.setlayout(layout)
        else:
            for g in groups:
                g.setlayout("max")


@lazy.function
def set_layout_current(qtile: Qtile):
    """Toggle layout for current group between max and default."""
    current_layout = qtile.current_screen.group.eval("self.layout.name")[1]
    current_group = qtile.current_screen.group.info()["name"]
    if all(hasattr(g, "name") for g in settings.groups):
        default_layouts = {g.name: g.layout for g in settings.groups}
        if current_group not in default_layouts:
            return
        target = default_layouts[current_group] if current_layout == "max" else "max"
    else:
        groups = [n for n in qtile.groups_map if n not in ("", "scratchpad")]
        if current_group not in groups:
            return
        target = group_layouts[groups.index(current_group)] if current_layout == "max" else "max"
    qtile.current_screen.group.setlayout(target)  # type: ignore


@lazy.function
def toggle_gaps(qtile: Qtile):
    bars = [x for x in qtile.current_screen.gaps if isinstance(x, Bar)]
    for group in qtile.groups:
        current_layout = group.layout
        if not hasattr(current_layout, "margin"):
            continue
        if current_layout.margin != 0:
            current_layout.margin = 0
            if hasattr(current_layout, "single_margin"):
                current_layout.single_margin = 0
            for bar in bars:
                bar.margin = [0] * 4  # type: ignore
                bar._configure(qtile, qtile.current_screen, reconfigure=True)
                bar.draw()
        else:
            current_layout.margin = ms
            if hasattr(current_layout, "single_margin"):
                current_layout.single_margin = ms
            for bar in bars:
                bar.margin = [0, ms, ms, ms]
                is_show = bar.is_show()  # type: ignore
                bar._configure(qtile, qtile.current_screen, reconfigure=True)
                bar.show(is_show)
        group.layout_all()


def _adjust_gaps(qtile: Qtile, delta: int):
    for group in qtile.groups:
        current_layout = group.layout
        if isinstance(current_layout, Floating):
            continue
        if isinstance(current_layout.margin, int):
            can_adjust = (
                0 < current_layout.margin <= 100
                if delta > 0
                else current_layout.margin > MARGIN_SIZE_DELTA + 1
            )
            if can_adjust:
                current_layout.margin += delta
                if hasattr(current_layout, "single_margin"):
                    current_layout.single_margin += delta
        elif isinstance(current_layout.margin, list):
            can_adjust = (
                all(0 < m <= 100 for m in current_layout.margin)
                if delta > 0
                else all(m > MARGIN_SIZE_DELTA + 1 for m in current_layout.margin)
            )
            if can_adjust:
                current_layout.margin = [m + delta for m in current_layout.margin]
                if hasattr(current_layout, "single_margin"):
                    current_layout.single_margin = [
                        m + delta for m in current_layout.single_margin
                    ]
        group.layout_all()


@lazy.function
def increase_gaps(qtile: Qtile):
    _adjust_gaps(qtile, MARGIN_SIZE_DELTA)


@lazy.function
def decrease_gaps(qtile: Qtile):
    _adjust_gaps(qtile, -MARGIN_SIZE_DELTA)


@lazy.function
def suspend_toggle(_):
    try:
        p = subprocess.run(
            ["sudo", "-n", "suspend-toggle"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=5,
            check=False,
        )
        message = p.stdout.decode(errors="replace").strip() or f"Exited with {p.returncode}"
    except (subprocess.TimeoutExpired, OSError) as exc:
        message = str(exc)
    send_notification("Suspend toggle", message)


@lazy.function
def toggle_idle_inhibitor(qtile: Qtile):
    if not hasattr(qtile.core, "get_idle_inhibitors"):
        logger.info("Idle inhibitors are only supported on Wayland")
        return
    active = qtile.core.get_idle_inhibitors(active_only=True)  # type: ignore[attr-defined]
    if active:
        qtile.core.remove_idle_inhibitor()  # type: ignore[attr-defined]
        msg = "Disabled"
    else:
        qtile.core.set_idle_inhibitor()  # type: ignore[attr-defined]
        msg = "Enabled"
    subprocess.Popen(["notify-send", "Idle inhibitor", msg])


def location() -> str:
    try:
        with open(os.path.expanduser("~/.local/share/location.json"), "r") as f:
            return json.load(f)["location"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return "Bucharest,RO"


def check_if_process_running(process_name: str) -> bool:
    for proc in psutil.process_iter():
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            if process_name.lower() in proc.name().lower():
                return True
    return False
