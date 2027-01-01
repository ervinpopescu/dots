# Pinned tools for fleet worker jobs. Only worker-env and worker-ready are
# installed, so the tools do not shadow the normal PATH of the host.
{
  config,
  lib,
  pkgs,
  self,
  ...
}:
let
  cfg = config.fleetWorker;

  fontsConf = pkgs.makeFontsConf {
    fontDirectories = with pkgs; [
      dejavu_fonts
      liberation_ttf
      noto-fonts
      noto-fonts-cjk-sans
      noto-fonts-color-emoji
    ];
  };

  # One list owns both the worker PATH and the readiness check.
  tools = with pkgs; [
    {
      bin = "node";
      package = nodejs;
    }
    {
      bin = "pnpm";
      package = pnpm;
    }
    {
      bin = "bun";
      package = bun;
    }
    {
      bin = "python3";
      package = python3;
    }
    {
      bin = "uv";
      package = uv;
    }
    {
      bin = "go";
      package = go;
      args = [ "version" ];
    }
    {
      bin = "rustup";
      package = rustup;
    }
    {
      bin = "gcc";
      package = gcc;
    }
    {
      bin = "make";
      package = gnumake;
    }
    {
      bin = "pkg-config";
      package = pkg-config;
    }
    {
      bin = "git";
      package = git;
    }
    {
      bin = "gh";
      package = gh;
    }
    {
      bin = "jq";
      package = jq;
    }
    {
      bin = "rg";
      package = ripgrep;
    }
    {
      bin = "fd";
      package = fd;
    }
    {
      bin = "just";
      package = just;
    }
    {
      bin = "shellcheck";
      package = shellcheck;
    }
    {
      bin = "shfmt";
      package = shfmt;
    }
    {
      bin = "chromium";
      package = chromium;
    }
  ];

  toolEnv = pkgs.buildEnv {
    name = "fleet-worker-tools";
    paths = map (tool: tool.package) tools;
    pathsToLink = [ "/bin" ];
  };

  manifest = pkgs.writeText "fleet-worker-manifest.json" (
    builtins.toJSON {
      nixpkgsRev = self.inputs.nixpkgs.rev;
      inherit (cfg) t3Unit;
      tools = map (tool: {
        name = tool.bin;
        path = "${lib.getBin tool.package}/bin/${tool.bin}";
        args = tool.args or [ "--version" ];
      }) tools;
    }
  );

  readyArgs = [
    "--manifest"
    manifest
    "--min-disk-gib"
    cfg.minFreeDiskGib
  ]
  ++ lib.optionals (cfg.maxIoPressure != null) [
    "--max-io-pressure"
    cfg.maxIoPressure
  ];

  workerReady = pkgs.writeShellApplication {
    name = "worker-ready";
    text = ''
      export FONTCONFIG_FILE=${fontsConf}
      exec ${lib.getExe pkgs.python3} -I ${../../scripts/fleet-worker-ready.py} \
        ${lib.escapeShellArgs readyArgs} "$@"
    '';
  };

  # Programs of the host stay available after the pinned tools.
  workerEnv = pkgs.writeShellApplication {
    name = "worker-env";
    text = ''
      if [ "$#" -eq 0 ]; then
        echo "usage: worker-env COMMAND [ARG...]" >&2
        exit 2
      fi
      export PATH=${toolEnv}/bin:$PATH
      export FONTCONFIG_FILE=${fontsConf}
      export CHROME_PATH=${lib.getExe pkgs.chromium}
      export CHROME_BIN=$CHROME_PATH
      export PUPPETEER_EXECUTABLE_PATH=$CHROME_PATH
      export PUPPETEER_SKIP_DOWNLOAD=1
      export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
      exec "$@"
    '';
  };
in
{
  options.fleetWorker = {
    t3Unit = lib.mkOption {
      type = lib.types.str;
      default = "t3-serve.service";
      description = "User unit that runs T3 Code.";
    };
    minFreeDiskGib = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 20;
      description = "Free GiB that the home and Nix store filesystems must have.";
    };
    maxIoPressure = lib.mkOption {
      type = lib.types.nullOr lib.types.ints.unsigned;
      default = null;
      description = "Highest permitted IO pressure (some avg60), or null for no check.";
    };
  };

  config.home = {
    packages = [
      workerEnv
      workerReady
    ];
    # Non-login SSH commands do not inherit the Nix profile PATH.
    file = {
      ".local/bin/worker-env".source = lib.getExe workerEnv;
      ".local/bin/worker-ready".source = lib.getExe workerReady;
    };
  };
}
