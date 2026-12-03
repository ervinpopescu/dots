#!/usr/bin/env python3
import argparse
import contextlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile

import psutil
import pycritty
from libqtile.command.client import InteractiveCommandClient
from rofi import Rofi

themes = ["catppuccin", "nord"]


def _get_client() -> InteractiveCommandClient:
    return InteractiveCommandClient()


def _get_qtile_path(client: InteractiveCommandClient | None = None) -> pathlib.Path:
    if client is not None:
        return pathlib.Path(client.qtile_info()["config_path"]).parent.resolve()
    candidate = pathlib.Path(__file__).absolute().parent.parent
    if (candidate / "firefox_themes").is_dir():
        return candidate
    xdg_config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return pathlib.Path(xdg_config) / "qtile"


def load_properties(filepath, sep="=", comment_char="#"):
    """
    Read the file passed as parameter as a properties file.
    """
    props = {}
    with open(filepath, "rt") as f:
        for line in f:
            stripped = line.strip()
            if stripped and not stripped.startswith(comment_char):
                key_value = stripped.split(sep)
                key = key_value[0].strip()
                value = sep.join(key_value[1:]).strip()
                props[key] = value
    return props


def dunstify(string):
    subprocess.run(
        ["dunstify", "-a", "theme", "-u", "normal", "-r", "342523", string], check=False
    )


def set_pycritty(theme):
    config = pycritty.Config()
    config.change_theme(theme)
    config.apply()


def set_qtile(theme):
    c = _get_client()
    qtile_path = _get_qtile_path(c)
    config = os.path.join(qtile_path, "json", "config.json")
    with open(config, "r") as f:
        config_json = json.load(f)
        config_json["theme"] = theme
    with open(config, "w") as f:
        json.dump(config_json, f, indent=4)
    c.reload_config()


def set_firefox(theme):
    qtile_path = _get_qtile_path()
    firefox_theme_file = os.path.join(qtile_path, "firefox_themes", "firefox_theme.json")
    theme_file = os.path.join(qtile_path, "firefox_themes", "themes", f"{theme}.json")
    shutil.copy(theme_file, firefox_theme_file)


def set_vscode(theme):
    settings_file = os.path.join(
        os.path.expanduser("~"), ".config", "Code", "User", "settings.json"
    )
    with open(settings_file, "r") as f:
        settings = json.load(f)

    match theme:
        case "nord":
            settings["workbench.colorTheme"] = "Nord"
        case "catppuccin":
            settings["workbench.colorTheme"] = "Catppuccin Mocha"

    with open(settings_file, "w") as f:
        json.dump(settings, f, indent=2)


def set_gtk(theme):
    settings_file = os.path.join(
        os.path.expanduser("~"), ".config", "xsettingsd", "xsettingsd.conf"
    )
    settings = load_properties(settings_file, sep=" ")

    match theme:
        case "nord":
            settings["Net/ThemeName"] = '"Nordic-darker"'
        case "catppuccin":
            settings["Net/ThemeName"] = '"catppuccin-mocha-mauve-standard+default-dark"'

    with open(settings_file, "w") as f:
        f.writelines(f"{key} {value}\n" for key, value in settings.items())

    for proc in psutil.process_iter():
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            if proc.name() == "xsettingsd":
                proc.kill()

    subprocess.Popen(
        "xsettingsd",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def set_rofi(theme):
    settings_file = os.path.join(os.path.expanduser("~"), ".config", "rofi", "config.rasi")
    with open(settings_file, "r") as f:
        settings = f.readlines()

    theme_line: list[str] = []
    theme_line_index = None

    for i, line in enumerate(settings):
        if "@theme" in line:
            theme_line = line.strip().split()
            theme_line_index = i

    if theme_line_index is not None and len(theme_line) >= 2:
        theme_line[1] = f'"{theme}"\n'
        settings[theme_line_index] = " ".join(theme_line)
    else:
        if settings and not settings[-1].endswith("\n"):
            settings[-1] += "\n"
        settings.append(f'@theme "{theme}"\n')

    # Write via sibling temp file + os.replace so replacing a read-only
    # /nix/store symlink succeeds atomically instead of raising PermissionError.
    settings_dir = os.path.dirname(settings_file)
    fd, tmp_path = tempfile.mkstemp(prefix=".config.rasi.", dir=settings_dir)
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(settings)
        os.replace(tmp_path, settings_file)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def set_neovim(theme):
    colorscheme_file = os.path.join(
        os.path.expanduser("~"),
        ".config",
        "nvim",
        "lua",
        "plugins",
        "colorscheme.lua",
    )
    with open(colorscheme_file, "w") as f:
        f.writelines(
            [
                'return { "LazyVim/LazyVim", opts = {',
                f'\tcolorscheme = "{theme}"',
                "} }",
            ]
        )


def set_all(theme):
    dunstify(theme)
    set_pycritty(theme)
    set_firefox(theme)
    set_vscode(theme)
    set_gtk(theme)
    set_rofi(theme)
    set_neovim(theme)
    set_qtile(theme)


def main():
    parser = argparse.ArgumentParser(
        prog="qchanger.py",
        description="Change OS theme",
    )
    parser.add_argument(
        "-t",
        "--theme",
        choices=themes,
        dest="theme",
    )
    args = parser.parse_args()
    if args.theme is not None:
        theme = args.theme
        set_all(theme)
    else:
        r = Rofi()
        index, key = r.select("Select theme", themes)
        theme = themes[index]
        if key == 0:
            set_all(theme)


if __name__ == "__main__":
    main()
