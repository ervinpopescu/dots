{
  config,
  lib,
  pkgs,
  ...
}:
let
  template = import ../../lib/template.nix { inherit lib; };
  standaloneTools = pkgs.callPackage ../../packages { };
  t3 = pkgs.callPackage ../../packages/t3-code.nix { };

  aslanSecretFile = ../../../secrets/aslan.yaml;
  hasAslanSecret = builtins.pathExists aslanSecretFile;

  notifyConfig = template.renderTemplate {
    conditions = {
      "hasKey . \"email\"" = false;
    };
    values = {
      ".chezmoi.hostname" = "aslan";
    };
  } (builtins.readFile ../../../dot_config/private_notify/config.env.tmpl);
in
{
  # Aslan's root-owned /etc and system units are managed by archnet-cfg.
  # Home Manager only owns ervin's user environment here.
  home = {
    packages = [
      standaloneTools.ebook-pipeline
      t3
    ];

    # Non-login SSH commands on Aslan do not inherit the Nix profile PATH.
    file.".local/bin/t3".source = lib.getExe t3;

    # The kvm2 Minikube profile lives below $HOME/.local/share. QEMU runs as the
    # libvirt-qemu account and needs traversal, but not listing or read access, on
    # these otherwise-private ancestors.
    activation.ensureMinikubeLibvirtTraversal = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      if id -u libvirt-qemu >/dev/null 2>&1; then
        for path in "$HOME/.local" "$HOME/.local/share"; do
          if [ -d "$path" ]; then
            $DRY_RUN_CMD ${pkgs.acl}/bin/setfacl -m u:libvirt-qemu:--x "$path"
          fi
        done
      fi
    '';
  };

  # Leave t3code.service to the upstream installer and its self-updater.
  systemd.user.services.t3-serve = {
    Unit.Description = "T3 Code server";
    Service = {
      WorkingDirectory = "%h";
      Environment = [
        "T3CODE_HOME=${config.home.homeDirectory}/.t3"
        "PATH=${config.home.profileDirectory}/bin:%h/.local/bin:%h/bin:/usr/local/bin:/usr/bin"
      ];
      ExecStart = "${lib.getExe t3} serve --host 127.0.0.1 --port 3773";
      # Standalone serve prints a one-time admin pairing URL to stdout.
      StandardOutput = "null";
      StandardError = "journal";
      KillMode = "mixed";
      Restart = "on-failure";
      RestartSec = 5;
    };
    Install.WantedBy = [ "default.target" ];
  };

  sops = lib.optionalAttrs hasAslanSecret {
    age.keyFile = lib.mkDefault "${config.home.homeDirectory}/.config/sops/age/keys.txt";
    secrets."notify/config-local-env" = {
      sopsFile = aslanSecretFile;
      mode = "0400";
    };
  };

  xdg.configFile = {
    "notify/config.env".text = notifyConfig;
  }
  // lib.optionalAttrs hasAslanSecret {
    "notify/config.local.env".source =
      config.lib.file.mkOutOfStoreSymlink
        config.sops.secrets."notify/config-local-env".path;
  };
}
