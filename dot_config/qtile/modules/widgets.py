import copy
import os
import shutil
from pathlib import Path

import distro
import psutil  # type: ignore
from extras.widgets import (
    Battery,
    BatteryIcon,
    BtBattery,
    CheckUpdates,
    CPUTemp,
    MouseOverClock,
    Systray,
    TaskList,
    Uptime,
    Weather,
    WidgetBox,
)
from libqtile.lazy import lazy
from libqtile.widget.base import _Widget
from qtile_extras import widget
from qtile_extras.widget import GithubNotifications

from modules.decorations import decorations
from modules.functions import location, set_layout_all
from modules.popups import weather_popup
from modules.settings import IS_WAYLAND, colors, config_path, is_headless, settings
from modules.widget_names import BATTERY_SEP, WEATHER

MARGIN_SIZE = settings.margin_size // 2
SINGLE_DECORATION = decorations["single_decor"]
GROUP_DECORATION = decorations["group_single_decor"]

_OS_LOGO_FILE = (
    "/usr/share/pixmaps/debian-logo.png"
    if distro.id() == "debian"
    else "/usr/share/pixmaps/archlinux-logo.svg"
)
_WALLPAPER_CMD = os.path.expanduser("~/bin/run_wall_wl.sh" if IS_WAYLAND else "~/bin/run_wall.sh")


def small_spacer(**config):
    return widget.Spacer(**config)


def stretch_spacer(**config):
    return widget.Spacer(**config)


def pipe(**config):
    return widget.Sep(padding=10, linewidth=5, size_percent=100, **config)


def os_logo():
    return widget.Image(
        name="arch_logo",
        filename=_OS_LOGO_FILE,
        margin=6,
        margin_x=8,
        mouse_callbacks={"Button1": lazy.spawn(settings.cmds.menu)},
    )


def group_box():
    return widget.GroupBox(
        disable_drag=True,
        font=settings.icon_font,
        fontsize=settings.font_size - 5,
        hide_unused=True,
        inactive=colors["bg3"],
        margin_x=14,
        this_current_screen_border=colors["darkblue"],
    )


def current_layout_icon():
    return widget.CurrentLayoutIcon(
        padding=13,
        scale=0.8,
        mouse_callbacks={
            "Button2": set_layout_all(),
            "Button3": lazy.spawn(os.path.join(config_path, "scripts", "rofi_layout.py")),
        },
        use_mask=True,
        foreground=colors["darkblue"],
    )


def _parse_task_title(title: str) -> str:
    for suffix in (
        " - Firefox",
        " - Chromium",
        " - Google Chrome",
        " — Firefox Developer Edition",
    ):
        title = title.replace(suffix, "")
    return title


def task_list():
    return TaskList(
        border=colors["bg2"],
        highlight_method="block",
        margin_x=5,
        margin_y=-1,
        font=settings.text_font,
        fontsize=settings.font_size - 3,
        stretch=True,
        parse_text=_parse_task_title,
        txt_floating="🗗 ",
        txt_maximized="🗖 ",
        txt_minimized="🗕 ",
    )


def chord():
    return widget.Chord(
        font=settings.text_font,
        fontsize=settings.font_size,
        foreground=colors["darkblue"],
        fmt="chord {}",
        padding=10,
    )


def systray():
    icon_size = max(settings.bar_height - 10, 16)
    if IS_WAYLAND:
        return Systray(
            highlight_colour=colors["bg1"],
            icon_size=icon_size,
            icon_theme="Papirus-Dark",
            menu_background=colors["bg0"],
            menu_font=settings.text_font,
            menu_fontsize=15,
            menu_icon_size=15,
            menu_width=500,
            opacity=0.95,
            padding=10,
            **decorations["systray_decor"],
        )
    return widget.Systray(icon_size=icon_size, padding=8)


def github_notif():
    return GithubNotifications(
        active_colour=colors["red"],
        icon_size=max(settings.bar_height - 15, 12),
        inactive_colour=colors["darkblue"],
        mouse_callbacks={
            "Button1": lazy.spawn(["xdg-open", "https://github.com/notifications"]),
            "Button3": lazy.widget["githubnotifications"].update(),
        },
        padding=10,
        token_file=f"{config_path}/github_token",
    )


def battery():
    return Battery(
        name="battery",
        font=settings.text_font,
        fontsize=settings.font_size,
        foreground=colors["fg2"],
        mouse_callbacks={"Button1": lazy.group["scratchpad"].dropdown_toggle("htop")},
        padding=4,
        update_interval=30,
    )


def battery_icon():
    return BatteryIcon(
        name="battery_icon",
        foreground=colors["yellow"],
        scale=1.6,
        padding=4,
        theme_path=f"{config_path}/battery-icons/",
        update_interval=30,
    )


def bt_bat():
    return BtBattery(
        name="bt_battery",
        font=settings.text_font,
        fontsize=settings.font_size,
        foreground=colors["fg2"],
        mouse_callbacks={"Button1": lazy.group["scratchpad"].dropdown_toggle("blueman")},
        padding=10,
        update_interval=300,
    )


def check_updates():
    return CheckUpdates(
        font=settings.icon_font,
        fontsize=settings.font_size,
        fmt="{}",
        mouse_callbacks={
            "Button1": lazy.group["scratchpad"].dropdown_toggle("update"),
            "Button3": lazy.widget["checkupdates"].force_update(),
        },
        padding=10,
        update_interval=300,
    )


def uptime():
    return Uptime(
        font=settings.text_font,
        fontsize=settings.font_size,
        mouse_callbacks={"Button1": lazy.group["scratchpad"].dropdown_toggle("htop")},
        padding=10,
        update_interval=3600,
    )


def weather():
    return Weather(
        font=settings.text_font,
        fontsize=settings.font_size,
        appkey=settings.openweather_api_key or "",
        format="{icon} {temp:.0f}°{units_temperature}",
        location=location(),
        mouse_callbacks={
            "Button1": weather_popup(),
            "Button3": lazy.widget[WEATHER].force_update(),
        },
        padding=10,
        update_interval=600,
    )


def cpu_temp():
    return CPUTemp(
        font=settings.text_font,
        fontsize=settings.font_size,
        fmt="🌡️{}",
        mouse_callbacks={"Button1": lazy.group["scratchpad"].dropdown_toggle("htop")},
        padding=10,
        update_interval=600,
    )


def kbd_layout():
    return widget.KeyboardLayout(
        configured_keyboards=["us", "ro std"],
        display_map={"us": "us", "ro std": "ro"},
        fmt="{}",
        font=settings.text_font,
        fontsize=settings.font_size,
        foreground=colors["darkblue"],
        padding=10,
    )


def kbd_layout_icon():
    return widget.TextBox(
        font=settings.icon_font,
        fontsize=settings.icon_fontsize,
        foreground=colors["darkblue"],
        mouse_callbacks={"Button1": lazy.widget["keyboardlayout"].next_keyboard()},
        padding=8,
        text="",
    )


def mouse_over_clock():
    return MouseOverClock(
        font=settings.text_font,
        fontsize=settings.font_size,
        foreground=colors["darkblue"],
        long_format="%a %d/%m/%y %H:%M:%S",
        format="%H:%M",
        mouse_callbacks={"Button1": lazy.spawn("gsimplecal")},
        padding=10,
        name="mouse_over_clock",
        update_interval=30,
    )


def wallpaper():
    return widget.TextBox(
        name="wallpaper",
        font=settings.icon_font,
        foreground=colors["red"],
        mouse_callbacks={"Button1": lazy.spawn([_WALLPAPER_CMD, "rand", "all"])},
        padding=10,
        text="",
    )


def powermenu():
    return widget.TextBox(
        name="powermenu",
        font=settings.icon_font,
        fontsize=settings.icon_fontsize,
        foreground=colors["yellow"],
        mouse_callbacks={"Button1": lazy.spawn(settings.cmds.nwgbar)},
        padding=10,
        text="",
    )


def _decorate_box_children(wb):
    for w in wb.widgets:
        if isinstance(w, (widget.TextBox, widget.KeyboardLayout)):
            w.decorations = GROUP_DECORATION["decorations"]
        elif not isinstance(w, widget.Spacer):
            w.decorations = SINGLE_DECORATION["decorations"]
    return wb


def make_widget_box_1():
    children: list[_Widget] = []
    if shutil.which("checkupdates"):
        children.extend([small_spacer(length=MARGIN_SIZE), check_updates()])
    children.extend([small_spacer(length=MARGIN_SIZE), uptime()])
    return _decorate_box_children(
        WidgetBox(
            name="first_widgetbox",
            fontsize=settings.icon_fontsize,
            foreground=colors["darkblue"],
            padding=10,
            start_opened=True,
            text_closed="",
            text_open="",
            widgets=children,
        )
    )


def make_widget_box_2():
    children: list[_Widget] = []
    if settings.openweather_api_key:
        children.extend([weather(), small_spacer(length=MARGIN_SIZE)])
    if psutil.sensors_temperatures():
        children.extend([cpu_temp(), small_spacer(length=MARGIN_SIZE)])
    children.extend([kbd_layout(), kbd_layout_icon(), small_spacer(length=MARGIN_SIZE)])
    return _decorate_box_children(
        WidgetBox(
            name="second_widgetbox",
            fontsize=settings.icon_fontsize,
            close_button_location="right",
            foreground=colors["darkblue"],
            padding=10,
            start_opened=True,
            text_closed="",
            text_open="",
            widgets=children,
        )
    )


def _configure_widget(
    w,
    fontsize_adj=None,
    icon_size_adj=None,
    margin_adj=None,
    scale=None,
    decor=None,
):
    if scale is not None and hasattr(w, "scale"):
        w.scale = scale
    if decor is not None and hasattr(w, "decorations"):
        w.decorations = decor
    if fontsize_adj is not None:
        if getattr(w, "fontsize", None) is not None:
            w.fontsize += fontsize_adj
        if getattr(w, "font_size", None) is not None:
            w.font_size += fontsize_adj
    if icon_size_adj is not None and getattr(w, "icon_size", None) is not None:
        w.icon_size += icon_size_adj
    if margin_adj is not None and getattr(w, "margin_y", None) is not None:
        w.margin_y += margin_adj
    return w


def _add(factory, target, **kwargs):
    target.append(_configure_widget(factory(), **kwargs))


def _insert_spacers(widget_list, battery_sep=None, bat_inner_sp=None, is_primary=False):
    i = 1
    while i < len(widget_list):
        name = widget_list[i].name
        if name == "battery":
            widget_list.insert(i, small_spacer(name="sm_sp", length=MARGIN_SIZE))
            if not is_primary and bat_inner_sp is not None:
                widget_list.insert(i + 2, copy.deepcopy(bat_inner_sp))
                i += 4
            else:
                i += 2
        elif name == "battery_icon":
            i += 1
        elif name == "bt_battery":
            if is_primary:
                sep = pipe(name=BATTERY_SEP, foreground=colors["bg2"])
                sep.decorations = GROUP_DECORATION["decorations"]  # type: ignore
                widget_list.insert(i, sep)
            elif battery_sep is not None:
                widget_list.insert(i, copy.deepcopy(battery_sep))
            i += 2
        elif name == "powermenu":
            widget_list.insert(i, small_spacer(name="sm_sp", length=MARGIN_SIZE))
            break
        else:
            widget_list.insert(i, small_spacer(name="sm_sp", length=MARGIN_SIZE))
            i += 2


def build_widget_lists():
    """Build fresh widget lists for primary and secondary screens."""
    has_battery = any(Path("/sys/class/power_supply").glob("BAT*"))
    bat_inner_sp = small_spacer(name="bat_in_sp", length=0)
    bat_inner_sp.decorations = GROUP_DECORATION["decorations"]  # type: ignore

    widgets_1: list[_Widget] = [
        os_logo(),
        make_widget_box_1(),
        group_box(),
        current_layout_icon(),
        task_list(),
        chord(),
        systray(),
        make_widget_box_2(),
        github_notif(),
        *([battery(), battery_icon(), bt_bat()] if has_battery else []),
        mouse_over_clock(),
        *([] if is_headless() else [wallpaper()]),
        powermenu(),
    ]

    for w in widgets_1:
        if isinstance(w, (Battery, BtBattery, widget.BatteryIcon, widget.KeyboardLayout)):
            w.decorations = GROUP_DECORATION["decorations"]  # type: ignore
        elif not isinstance(w, (widget.Spacer, widget.Systray, widget.TaskList)):
            w.decorations = SINGLE_DECORATION["decorations"]  # type: ignore

    widgets_2: list = []
    widgets_3: list = []
    fontsize_adj = -5 if IS_WAYLAND else 0
    icon_size_adj = -7 if IS_WAYLAND else 0

    for w in widgets_1:
        if isinstance(w, widget.GroupBox):
            for dest in (widgets_2, widgets_3):
                _add(
                    group_box,
                    dest,
                    fontsize_adj=fontsize_adj - (3 if IS_WAYLAND else 0),
                    decor=SINGLE_DECORATION["decorations"],
                )
        elif isinstance(w, widget.TaskList):
            for dest in (widgets_2, widgets_3):
                _add(
                    task_list,
                    dest,
                    fontsize_adj=fontsize_adj,
                    margin_adj=-3 if IS_WAYLAND else 0,
                )
        elif isinstance(w, widget.StatusNotifier):
            for dest in (widgets_2, widgets_3):
                _add(
                    systray,
                    dest,
                    icon_size_adj=icon_size_adj,
                    decor=SINGLE_DECORATION["decorations"],
                )
        elif isinstance(w, widget.Systray):
            # X11 only permits one Systray per session
            continue
        elif isinstance(w, widget.WidgetBox):
            continue
        elif isinstance(w, widget.BatteryIcon):
            for dest in (widgets_2, widgets_3):
                _add(
                    battery_icon,
                    dest,
                    scale=0.8 if IS_WAYLAND else 1.6,
                    decor=GROUP_DECORATION["decorations"],
                )
        else:
            decor = (
                GROUP_DECORATION["decorations"]
                if isinstance(w, (Battery, BtBattery, BatteryIcon))
                else SINGLE_DECORATION["decorations"]
            )
            for dest in (widgets_2, widgets_3):
                dest.append(
                    _configure_widget(copy.copy(w), fontsize_adj=fontsize_adj, decor=decor)
                )

    _insert_spacers(widgets_1, is_primary=True)
    battery_sep = next((item for item in widgets_1 if item.name == BATTERY_SEP), None)
    _insert_spacers(widgets_2, battery_sep=battery_sep, bat_inner_sp=bat_inner_sp)
    _insert_spacers(widgets_3, battery_sep=battery_sep, bat_inner_sp=bat_inner_sp)

    return widgets_1, widgets_2, widgets_3


__all__ = ["build_widget_lists"]
