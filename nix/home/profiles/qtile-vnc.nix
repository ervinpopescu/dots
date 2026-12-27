# A second Qtile Wayland session without a screen, for VNC and for agents.
# Nothing starts at login: `qtile-vnc start` starts the three units.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  qtile = pkgs.callPackage ../../packages/qtile.nix { };
  qtileVnc = pkgs.writeShellApplication {
    name = "qtile-vnc";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.grim
      pkgs.jq
      pkgs.python3
      pkgs.python3Packages.vncdotool
      pkgs.wlr-randr
      pkgs.wtype
      qtile
    ];
    text = builtins.readFile ../../scripts/qtile-vnc.sh;
  };
  inherit (config.home) homeDirectory;
  # Programs of the host come first: OpenGL programs from Nix, such as
  # alacritty, find no graphics drivers outside NixOS and stop at the start.
  sessionPath = lib.concatStringsSep ":" [
    "${homeDirectory}/bin"
    "${homeDirectory}/.local/bin"
    "${homeDirectory}/.local/share/cargo/bin"
    "/usr/local/bin"
    "/usr/bin"
    "${homeDirectory}/.nix-profile/bin"
  ];
  sessionPart = description: execStart: extraService: {
    Unit = {
      Description = description;
      BindsTo = [ "qtile-vnc.service" ];
      After = [ "qtile-vnc.service" ];
    };
    Service = {
      EnvironmentFile = "%t/qtile-vnc/env";
      ExecStart = execStart;
      Restart = "on-failure";
      RestartSec = 1;
      UMask = "0077";
    }
    // extraService;
  };
in
{
  home.packages = [ qtileVnc ];

  systemd.user.services = {
    qtile-vnc = {
      Unit = {
        Description = "Headless Qtile Wayland session";
        Wants = [
          "qtile-vnc-keyboard.service"
          "qtile-vnc-server.service"
        ];
      };
      Service = {
        RuntimeDirectory = "qtile-vnc";
        RuntimeDirectoryMode = "0700";
        UMask = "0077";
        Environment = [
          "PATH=${sessionPath}"
          "CARGO_HOME=${homeDirectory}/.local/share/cargo"
          "QTILE_BACKEND=wayland"
          "QTILE_HEADLESS=1"
          "WLR_BACKENDS=headless"
          "WLR_LIBINPUT_NO_DEVICES=1"
          # Software rendering: Nix has no access to the GPU drivers of the host.
          "WLR_RENDERER=pixman"
          "XDG_CURRENT_DESKTOP=qtile"
          "XDG_SESSION_TYPE=wayland"
        ];
        UnsetEnvironment = [
          "DISPLAY"
          "WAYLAND_DISPLAY"
        ];
        ExecStartPre = "${qtileVnc}/bin/qtile-vnc _prepare";
        ExecStart = "${qtile}/bin/qtile start -b wayland -c %t/qtile-vnc/config/config.py -s %t/qtile-vnc/ipc";
        ExecStartPost = "${qtileVnc}/bin/qtile-vnc _ready";
        TimeoutStartSec = 60;
        TimeoutStopSec = 10;
      };
    };

    # A window gets keyboard focus only while the session has a keyboard, and
    # the keyboard of a VNC client comes too late for windows already open.
    # This process types nothing; it only keeps one virtual keyboard present.
    # wtype multiplies -s by 1000 in 32 bits, so keep the sleep at 1 hour and
    # restart after each clean exit.
    qtile-vnc-keyboard =
      sessionPart "Permanent keyboard for the headless Qtile session" "${pkgs.wtype}/bin/wtype -s 3600000"
        { Restart = "always"; };

    # A socket in the private runtime directory, not a TCP port: VNC has no
    # password here, so only this user (also over SSH) can reach the session.
    qtile-vnc-server =
      sessionPart "VNC server for the headless Qtile session"
        "${pkgs.wayvnc}/bin/wayvnc --render-cursor --socket %t/qtile-vnc/wayvncctl --unix-socket %t/qtile-vnc/vnc"
        { };
  };
}
