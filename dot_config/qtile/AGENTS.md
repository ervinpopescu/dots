# Qtile Config (Unified X11 & Wayland)

## What This Is

A unified, backend-aware Qtile window manager configuration supporting both X11
and Wayland. The entry point is `config.py`, which detects the active backend
(`IS_WAYLAND`) and exposes the variables Qtile expects (`keys`, `groups`,
`layouts`, `generate_screens`, `mouse`, `widget_defaults`, etc.).

## Applying Changes

```bash
# Reload config (from within Qtile): mod4 + r
# Restart Qtile: mod4 + shift + r

# Validate config before reloading
~/.config/qtile/.venv/bin/qtile check -c ~/.config/qtile/config.py
```

On `lenovo`, `qtile-vnc` runs this configuration in a headless Wayland session
(`QTILE_HEADLESS=1`, no idle timers, autostart or host wallpaper hooks) for live
tests. See the `qtile-vnc` skill.

## Code Style

Enforced via `pyproject.toml`:

- **Black** with `line-length = 98`
- **isort** with `profile = "black"`

## Architecture

```text
config.py
  └── modules/__init__.py
       ├── settings.py      (IS_WAYLAND, loads json/settings.json + themes)
       ├── decorations.py   (qtile_extras RectDecoration / PowerLine helpers)
       ├── keys.py          (all keybindings, backend-aware)
       ├── groups.py        (workspace groups + scratchpad + MutableScratch)
       ├── layouts.py       (layouts + floating rules)
       ├── screens.py       (bar + generate_screens for Wayland & X11)
       ├── widgets.py       (all bar widgets, dynamic battery gating)
       ├── hooks/           (apps autostart, window_rules, misc, Wayland qalttab)
       ├── popups/          (kill_window_popup, weather)
       ├── mouse.py
       ├── matches.py       (app -> group mapping from json/matches.json)
       ├── functions.py     (lazy helpers for windows/groups/gaps/idle)
       └── idle.py          (Wayland DPMS / lock / suspend timers & inhibitors)
```

## Dependencies

Managed with `uv` via `pyproject.toml`, tracking upstream `qtile` (`master`)
under `[tool.uv.sources]` alongside `qtile-extras`, `dbus-fast`, `aiohttp`,
`requests`, `psutil`, `pydantic`, `jsonpickle`, and `notify2`.
