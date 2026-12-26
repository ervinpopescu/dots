---
name: qtile-vnc
description: See and control the headless Qtile Wayland desktop on the lenovo host with the qtile-vnc command - start or stop it, take screenshots, open programs, type, press keys, click, drag, scroll, resize, run Qtile commands, and connect a VNC client. Use when asked to use, test or look at the Qtile desktop, to check a Qtile configuration change in a live session, or to operate a graphical Linux program on lenovo.
---

# Headless Qtile desktop (`qtile-vnc`)

`qtile-vnc` controls a Qtile Wayland session that runs on `lenovo` with the
installed Qtile configuration and no physical screen. A person can watch the
same session with a VNC client while you work.

Run it from another machine over SSH, or without the `ssh` part on `lenovo`:

```bash
ssh lenovo '~/.nix-profile/bin/qtile-vnc status'
```

`qtile-vnc help` shows all commands. If the command is missing, the Home
Manager profile of the host is not up to date: report that, do not install it.

## Work loop

1. `qtile-vnc status`. If the session does not run: `qtile-vnc start`. If it
   runs, somebody may use it: do not restart it, and do not close windows that
   you did not open.
2. Look: save a screenshot in the project's `tmp/` folder and read the image.

   ```bash
   ssh lenovo '~/.nix-profile/bin/qtile-vnc screenshot -' > tmp/desktop.png
   ```

3. Do one action, then look again. Programs need 1 to 5 seconds to open, so
   wait for the window in `qtile-vnc windows`, not for a fixed time only.
4. Report what the last screenshot shows, not what you expected.
5. Close what you opened. Stop the session only if you started it and the user
   does not want to keep it.

## Actions

| Task                              | Command                                                             |
| --------------------------------- | ------------------------------------------------------------------- |
| Open a program                    | `qtile-vnc run foot`                                                |
| Type into the focused window      | `qtile-vnc type 'uname -r'`, then `qtile-vnc key Return`            |
| Press a shortcut                  | `qtile-vnc key super+Return`, `qtile-vnc key ctrl+shift+c`          |
| Click, right click                | `qtile-vnc click 400 300`, `qtile-vnc click 400 300 3`              |
| Drag, scroll                      | `qtile-vnc drag 100 100 500 300`, `qtile-vnc scroll 400 300 down 5` |
| Change the size                   | `qtile-vnc resize 1280x800`                                         |
| List windows with id and position | `qtile-vnc windows`                                                 |
| Any Qtile command                 | `qtile-vnc cmd -o group coding -f toscreen`                         |

- Prefer `cmd` and `windows` to clicks on the bar: they do not depend on pixels.
  Close a window with `qtile-vnc cmd -o window ID -f kill`.
- Coordinates are pixels in the screenshot, from the top left corner.
- Key names are XKB names: `Return`, `Escape`, `Tab`, `Page_Down`, `F5`, `a`.
- Quote two times when you use SSH, because two shells read the text:
  `ssh lenovo "~/.nix-profile/bin/qtile-vnc type 'two words'"`.
- Each window opens in the group that the configuration gives it, and the
  session shows that group.

## Test a Qtile configuration change

The session uses a copy of the installed configuration, made at each start. To
test an edit, change the file below `/run/user/1000/qtile-vnc/config/`, then:

```bash
qtile-vnc cmd -o cmd -f validate_config
qtile-vnc cmd -o cmd -f reload_config
qtile-vnc log 40
```

The copy is deleted at the stop. Put the final change in the dots repository.

## Let a person watch

`qtile-vnc connect` shows the SSH tunnel command and the VNC address. The VNC
socket has no password and is private to the user. Never bind it to a network
address.

## Limits

- The session runs as the normal user on the real host. Programs, files, sound,
  Bluetooth, network and power are real. Do not use the power menu, the suspend
  keys, or `systemctl suspend`, `reboot` and `poweroff`.
- Do not type passwords or other secrets; the user does that through VNC.
- There is no GPU: programs draw in software, so video and 3D are slow, and
  speed measured here says nothing about the real desktop.
- The idle timers for lock, blank and suspend are off in this session only.
