from libqtile import layout
from libqtile.config import Match

from modules.settings import layout_defaults

layouts = [
    layout.Bsp(**layout_defaults),  # type: ignore
    layout.Max(  # type: ignore
        border_focus=layout_defaults["border_normal"],
        margin=layout_defaults["margin"],
        border_width=layout_defaults["border_width"],
    ),
    layout.Zoomy(  # type: ignore
        margin=layout_defaults["margin"],
        columnwidth=500,
        property_small="1.0",
    ),
    layout.MonadWide(max_ratio=0.95, min_ratio=0.01, **layout_defaults),  # type: ignore
    layout.MonadTall(max_ratio=0.95, min_ratio=0.01, **layout_defaults),  # type: ignore
    layout.MonadThreeCol(  # type: ignore
        border_width=0,
        ratio=0.33333,
        max_ratio=0.95,
        min_ratio=0.01,
        margin=layout_defaults["margin"],
        border_focus=layout_defaults["border_focus"],
        border_normal=layout_defaults["border_normal"],
    ),
    layout.Spiral(new_client_position="bottom", **layout_defaults),  # type: ignore
    layout.Columns(num_columns=2, **layout_defaults),  # type: ignore
    layout.TreeTab(**layout_defaults),  # type: ignore
]

floating_layout = layout.Floating(
    float_rules=[
        Match(wm_type="utility"),
        Match(wm_type="notification"),
        Match(wm_type="toolbar"),
        Match(wm_type="splash"),
        Match(wm_class="file_progress"),
        Match(wm_class="confirm"),
        Match(wm_class="dialog"),
        Match(func=lambda w: w.get_wm_type() == "dialog" and w.name != "Torrent Properties"),
        Match(wm_class="download"),
        Match(wm_class="error"),
        Match(wm_class="notification"),
        Match(wm_class="splash"),
        Match(wm_class="toolbar"),
        Match(func=lambda c: c.has_fixed_size()),
        Match(func=lambda c: c.has_fixed_ratio()),
        Match(func=lambda c: bool(c.is_transient_for())),
        Match(wm_class="flameshot"),
        Match(wm_class="confirmreset"),  # gitk
        Match(wm_class="makebranch"),  # gitk
        Match(wm_class="maketag"),  # gitk
        Match(wm_class="ssh-askpass"),
        Match(title="branchdialog"),  # gitk
        Match(title="pinentry"),  # GPG key password entry
        Match(wm_class="Pavucontrol"),
        Match(wm_class="matplotlib"),
        Match(wm_class="lightdm-settings"),
        Match(wm_class="me.kavishdevar.librepods"),
        Match(wm_class="xdg-desktop-portal-gtk"),
    ],
    border_width=layout_defaults["border_width"],
    border_focus=layout_defaults["border_focus"],
    border_normal=layout_defaults["border_normal"],
)
