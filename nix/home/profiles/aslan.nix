{
  config,
  lib,
  pkgs,
  ...
}:
let
  template = import ../../lib/template.nix { inherit lib; };
  standaloneTools = pkgs.callPackage ../../packages { };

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
  imports = [ ./fleet-worker.nix ];

  # Spinning disks: workers must wait while they are busy.
  fleetWorker.maxIoPressure = 40;

  # Aslan's root-owned /etc and system units are managed by archnet-cfg.
  # Home Manager only owns ervin's user environment here.
  home = {
    packages = [
      standaloneTools.ebook-pipeline
    ];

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
