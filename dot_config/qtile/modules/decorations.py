from qtile_extras.widget.decorations import PowerLineDecoration, RectDecoration

from modules.settings import colors, decor_bg, settings

# Keep corner radius <= bar_height // 3 so Cairo arcs never pinch on 30px bars.
_radius = max(8, settings.bar_height // 3)
_group_radius = max(7, _radius - 1)
_extra = max(5, _radius // 2)

decorations: dict = dict(
    single_decor=dict(
        decorations=[
            RectDecoration(
                colour=decor_bg,
                radius=_radius,
                filled=True,
                padding_y=0,
                padding_x=0,
                clip=True,
            ),
        ],
    ),
    group_single_decor=dict(
        decorations=[
            RectDecoration(
                colour=decor_bg,
                radius=_group_radius,
                filled=True,
                padding_y=0,
                padding_x=0,
                group=True,
                clip=True,
            ),
        ],
    ),
    end_cap_decor=dict(
        decorations=[
            RectDecoration(
                colour=decor_bg,
                radius=_radius,
                filled=True,
                padding_y=0,
                padding_x=0,
            ),
        ],
    ),
    systray_decor=dict(
        decorations=[
            RectDecoration(
                colour=decor_bg,
                radius=_radius,
                extrawidth=_radius,
                padding_y=0,
                padding_x=0,
                filled=True,
                clip=True,
            ),
        ],
    ),
    arrow=dict(
        decorations=[
            PowerLineDecoration(
                extrawidth=_extra,
                override_colour=colors["fg1"],
                path="arrow_right",
            ),
        ],
    ),
)
