-- Pull in the wezterm API
local wezterm = require("wezterm")
local act = wezterm.action

local config = wezterm.config_builder()

local is_darwin = wezterm.target_triple:find("darwin") ~= nil
local is_cloudtop = os.getenv("USER") == "ervinadrian"

-- Mirrors alacritty.toml: Catppuccin Mocha, frameless maximized window,
-- non-blinking bar cursor, and matching font/keybindings.
config.automatically_reload_config = true
config.scrollback_lines = 10000
config.selection_word_boundary = ",│`|:\"' ()[]{}<>"

config.default_cursor_style = "SteadyBar"
config.cursor_thickness = "0.15cell"

config.hide_mouse_cursor_when_typing = true

config.window_decorations = "NONE"
config.enable_tab_bar = false
config.window_background_opacity = 0.95
config.window_padding = {
  left = 10,
  right = 10,
  top = 10,
  bottom = 10,
}

if is_darwin then
  config.send_composed_key_when_left_alt_is_pressed = false
  config.send_composed_key_when_right_alt_is_pressed = false
end

if is_cloudtop then
  config.default_prog = { "zsh" }
end

wezterm.on("gui-startup", function(cmd)
  local _, _, window = wezterm.mux.spawn_window(cmd or {})
  window:gui_window():maximize()
end)

wezterm.on("format-window-title", function()
  return "WezTerm"
end)

config.font_size = is_darwin and 14 or (is_cloudtop and 18 or 12)
config.font = wezterm.font(is_darwin and "CaskaydiaMono Nerd Font Mono" or "CaskaydiaCove Nerd Font Mono")

config.colors = {
  foreground = "#cdd6f4",
  background = "#1e1e2e",
  cursor_bg = "#f5e0dc",
  cursor_fg = "#1e1e2e",
  cursor_border = "#f5e0dc",
  selection_fg = "#1e1e2e",
  selection_bg = "#f5e0dc",
  ansi = {
    "#45475a",
    "#f38ba8",
    "#a6e3a1",
    "#f9e2af",
    "#89b4fa",
    "#f5c2e7",
    "#94e2d5",
    "#bac2de",
  },
  brights = {
    "#585b70",
    "#f38ba8",
    "#a6e3a1",
    "#f9e2af",
    "#89b4fa",
    "#f5c2e7",
    "#94e2d5",
    "#a6adc8",
  },
}

config.keys = {
  { key = "V", mods = "CTRL|SHIFT", action = act.PasteFrom("Clipboard") },
  { key = "C", mods = "CTRL|SHIFT", action = act.CopyTo("Clipboard") },
  { key = "0", mods = "CTRL", action = act.ResetFontSize },
  { key = "=", mods = "CTRL", action = act.IncreaseFontSize },
  { key = "-", mods = "CTRL", action = act.DecreaseFontSize },
  { key = "NumpadAdd", mods = "NONE", action = act.IncreaseFontSize },
  { key = "NumpadSubtract", mods = "NONE", action = act.DecreaseFontSize },
  { key = "N", mods = "CTRL", action = act.SpawnWindow },
}

if is_darwin then
  table.insert(config.keys, {
    key = "Enter",
    mods = "ALT",
    action = act.SendString("\x1b[13;3u"),
  })
end

return config
