import os

import jsonpickle  # type: ignore  # noqa: S301 - existing dep for keys.json serialization
from libqtile import hook, qtile
from libqtile.config import DropDown, EzKey, Group, Key, ScratchPad
from libqtile.lazy import lazy

from extras.mutablescratch import MutableScratch
from modules.keys import keys
from modules.settings import config_path, settings

_groups_by_name = {g.name: g for g in settings.groups}


def _fullscreen_dropdown_geometry() -> dict[str, float]:
    try:
        screen_info = qtile.core.get_output_info()  # type: ignore[attr-defined]
        w = min(getattr(o, "rect", o).width for o in screen_info)
        h = min(getattr(o, "rect", o).height for o in screen_info)
    except (AttributeError, TypeError, ValueError):
        w, h = 1920, 1080
    ms = settings.margin_size
    return dict(
        width=1 - 2 * ms / w - 0.05,
        height=1 - 2 * ms / h - 0.05,
        x=ms / w + 0.025,
        y=ms / h + 0.025,
    )


def _with_qt_dpi_env(command: str) -> str:
    return (
        "env QT_AUTO_SCREEN_SCALE_FACTOR=0 QT_ENABLE_HIGHDPI_SCALING=0 "
        f"PLASMA_USE_QT_SCALING=1 {command}"
    )


_centered_half = dict(width=0.5, height=0.5, x=0.25, y=0.25)
_full = _fullscreen_dropdown_geometry()

scratchpad = ScratchPad(
    name="scratchpad",
    single=True,
    dropdowns=[
        DropDown(
            "term",
            settings.cmds.dropdown_term,
            opacity=settings.dropdown_opacity,
            **_full,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "keys",
            _with_qt_dpi_env("qtilekeys.py gtk"),
            opacity=settings.dropdown_opacity,
            **_centered_half,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "htop",
            " ".join(settings.cmds.htop),
            opacity=settings.dropdown_opacity,
            **_full,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "blueman",
            _with_qt_dpi_env(" ".join(settings.cmds.blueman)),
            opacity=settings.dropdown_opacity,
            **_centered_half,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "pavucontrol",
            _with_qt_dpi_env("pavucontrol"),
            opacity=settings.dropdown_opacity,
            **_centered_half,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "files",
            _with_qt_dpi_env("nemo"),
            opacity=settings.dropdown_opacity,
            width=0.8,
            height=0.8,
            x=0.1,
            y=0.1,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "update",
            " ".join(settings.cmds.update),
            opacity=settings.dropdown_opacity,
            **_full,
            on_focus_lost_hide=False,
        ),
        DropDown(
            "spotify",
            "spotify",
            opacity=settings.dropdown_opacity,
            **_centered_half,
            on_focus_lost_hide=False,
        ),
    ],
)


def go_to_group(name: str):
    def _inner(q):
        if len(q.screens) == 1:
            q.groups_map[name].toscreen(toggle=True)
            return
        screen = _groups_by_name[name].screen_affinity
        q.focus_screen(screen)
        q.groups_map[name].toscreen()

    return _inner


groups: list[Group] = []
keys_to_be_inserted = []
for i, g in enumerate(settings.groups, 1):
    groups.append(
        Group(
            name=g.name,
            layout=g.layout,
            label=g.label,
            screen_affinity=g.screen_affinity,
            layout_opts=None,
        )
    )
    keys_to_be_inserted.extend(
        [
            Key(
                [settings.keymaps.mod],
                str(i),
                lazy.function(go_to_group(g.name)),
                desc=f"Go to group `{g.name}`",
            ),
            Key(
                [settings.keymaps.mod, "shift"],
                str(i),
                lazy.window.togroup(g.name),
                desc=f"Move window to group `{g.name}`",
            ),
        ]
    )

groups.append(scratchpad)
keys[:0] = keys_to_be_inserted

mutscr = MutableScratch()
groups.append(Group(""))
keys.extend(
    [
        EzKey("M-S-v", mutscr.add_current_window(), desc="Add current window to MutableScratch"),
        EzKey("M-<minus>", mutscr.toggle(), desc="Toggle MutableScratch"),
        EzKey("M-C-<minus>", mutscr.remove(), desc="Remove window from MutableScratch"),
    ]
)

pickled_keys = jsonpickle.encode(keys)
with open(os.path.join(config_path, "json", "keys.json"), "w") as f:
    f.write(pickled_keys)  # type: ignore

hook.subscribe.startup_complete(mutscr.qtile_startup)
