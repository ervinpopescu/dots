{
  description = "Ervin's cross-platform Nix and Home Manager configuration";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    nix-darwin = {
      url = "github:nix-darwin/nix-darwin";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      home-manager,
      nix-darwin,
      sops-nix,
      ...
    }:
    let
      inherit (nixpkgs) lib;
      supportedSystems = [
        "x86_64-linux"
        "aarch64-darwin"
      ];

      forAllSystems = lib.genAttrs supportedSystems;

      pkgsFor =
        system:
        import nixpkgs {
          inherit system;
          config.allowUnfree = true;
        };

      hmToolsFor =
        system:
        import ./nix/lib/home-manager-tools.nix {
          pkgs = pkgsFor system;
          homeManagerPackage = home-manager.packages.${system}.default;
        };

      # Host-aware `nix run .#bootstrap`: detect the profile, plan, and
      # optionally apply. `nix`, `sudo`, and `darwin-apply` come from the
      # caller's PATH so the host's own daemon and sudo policy are used.
      bootstrapFor =
        system:
        let
          pkgs = pkgsFor system;
          hmTools = hmToolsFor system;
        in
        pkgs.writeShellApplication {
          name = "dots-bootstrap";
          runtimeInputs = [
            pkgs.coreutils
            pkgs.gnused
            hmTools.planCommand
            hmTools.applyCommand
          ];
          text = builtins.readFile ./nix/scripts/dots-bootstrap.sh;
        };

      renderedShellCheckFor =
        system:
        let
          pkgs = pkgsFor system;
          templateLib = import ./nix/lib/template.nix { inherit lib; };
          profiles = [
            "aslan"
            "cloudtop"
            "hp"
            "lenovo"
            "macbook"
          ];
          renderedBinSources = lib.concatMap (
            profile:
            builtins.attrValues (
              import ./nix/lib/rendered-bin.nix {
                inherit lib pkgs profile;
              }
            )
          ) profiles;
          renderTemplate =
            profile: name: templateFile:
            let
              capabilities = import ./nix/lib/profiles.nix { inherit profile; };
              templateData = builtins.toJSON {
                is_arch = capabilities.isArch;
                is_linux = capabilities.isLinux;
                is_hetzner = capabilities.isServer;
                is_macbook = capabilities.isMacbook;
              };
            in
            pkgs.runCommand "rendered-${name}-${profile}.sh"
              {
                nativeBuildInputs = [ pkgs.chezmoi ];
              }
              ''
                export HOME="$TMPDIR/home"
                export XDG_CACHE_HOME="$TMPDIR/cache"
                mkdir -p "$HOME" "$XDG_CACHE_HOME"
                chezmoi execute-template --no-tty \
                  --source ${./.} \
                  --override-data ${lib.escapeShellArg templateData} \
                  --file ${templateFile} >"$out"
              '';
          renderedSystemDeploySources = map (
            profile: renderTemplate profile "system-deploy" ./run_after_system-deploy.sh.tmpl
          ) (builtins.filter (profile: profile != "macbook") profiles);
          renderedStatuslineSources = map (
            profile:
            let
              capabilities = import ./nix/lib/profiles.nix { inherit profile; };
            in
            pkgs.writeText "rendered-claude-statusline-${profile}.sh" (
              templateLib.renderTemplate {
                conditions = {
                  ".is_linux" = capabilities.isLinux;
                  "not .is_linux" = !capabilities.isLinux;
                };
              } (builtins.readFile ./dot_claude/executable_statusline.sh.tmpl)
            )
          ) profiles;
          renderedInstallDepsSources = [
            (renderTemplate "aslan" "install-deps" ./run_onchange_install-deps.sh.tmpl)
          ];
          renderedSources =
            renderedBinSources
            ++ renderedSystemDeploySources
            ++ renderedStatuslineSources
            ++ renderedInstallDepsSources;
        in
        pkgs.runCommand "rendered-shell-check" { nativeBuildInputs = [ pkgs.shellcheck ]; } ''
          # Aslan parses CLI flags then exits 0 early because archnet-cfg owns
          # Aslan /etc, leaving parsed variables unused in that rendered script.
          for source in ${lib.escapeShellArgs (map toString renderedSources)}; do
            case "$(basename "$source")" in
              *-rendered-system-deploy-aslan.sh)
                shellcheck --severity=warning -e SC2034 "$source"
                ;;
              *)
                shellcheck --severity=warning "$source"
                ;;
            esac
          done
          touch "$out"
        '';

      chezmoiParityCheckFor =
        system: targets:
        let
          pkgs = pkgsFor system;
          commands = lib.concatMapStringsSep "\n" (
            target:
            let
              hmConfig = self.homeConfigurations.${target.output};
            in
            ''
              ${pkgs.python3}/bin/python3 ${./nix/scripts/check-chezmoi-parity.py} \
                --repo ${./.} \
                --profile ${lib.escapeShellArg target.profile} \
                --hm-files ${hmConfig.activationPackage}/home-files \
                --home-dir ${lib.escapeShellArg hmConfig.config.home.homeDirectory} \
                --chezmoi ${pkgs.chezmoi}/bin/chezmoi || failed=1
            ''
          ) targets;
        in
        pkgs.runCommand "chezmoi-parity-check" { } ''
          # Check every profile before failing so one run reports all drift.
          failed=0
          ${commands}
          [ "$failed" -eq 0 ]
          touch "$out"
        '';

      homeTargetsFor =
        system:
        lib.mapAttrsToList
          (output: hmConfig: {
            inherit output;
            profile = hmConfig._module.specialArgs.profile;
          })
          (
            lib.filterAttrs (
              _: hmConfig: hmConfig.pkgs.stdenv.hostPlatform.system == system
            ) self.homeConfigurations
          );

      hmSecretsCheckFor =
        system: targets:
        let
          pkgs = pkgsFor system;
          commands = lib.concatMapStringsSep "\n" (
            target:
            let
              hmConfig = self.homeConfigurations.${target.output};
              capabilities = import ./nix/lib/profiles.nix { inherit (target) profile; };
              requireQtile = capabilities.isLinux && capabilities.isDesktop;
            in
            ''
              ${pkgs.python3}/bin/python3 ${./nix/scripts/check-hm-secrets.py} \
                --profile ${lib.escapeShellArg target.profile} \
                --hm-files ${hmConfig.activationPackage}/home-files \
                ${lib.optionalString requireQtile "--require-qtile-settings"} || failed=1
            ''
          ) targets;
        in
        pkgs.runCommand "hm-secrets-check" { } ''
          failed=0
          ${commands}
          [ "$failed" -eq 0 ]
          touch "$out"
        '';

      # Every fixed-path host declares its home path explicitly. Cloudtop instead
      # reads the activating account's existing HOME under --impure.
      mkHome =
        {
          system,
          profile,
          username ? "ervin",
          homeDirectory,
        }:
        let
          hmTools = hmToolsFor system;
        in
        home-manager.lib.homeManagerConfiguration {
          pkgs = pkgsFor system;
          extraSpecialArgs = {
            inherit hmTools profile self;
          };
          modules = [
            sops-nix.homeManagerModules.sops
            ./nix/home/profiles/common.nix
            ./nix/home/profiles/development.nix
            ./nix/home/profiles/dev-configs.nix
            ./nix/home/profiles/zsh.nix
            ./nix/home/profiles/legacy-static.nix
            ./nix/home/profiles/agents.nix
            ./nix/home/profiles/t3.nix
            ./nix/home/profiles/completions.nix
            ./nix/home/profiles/${profile}.nix
            {
              home.username = username;
              home.homeDirectory = homeDirectory;
            }
          ];
        };
    in
    {
      homeConfigurations = {
        "ervin@lenovo" = mkHome {
          system = "x86_64-linux";
          profile = "lenovo";
          homeDirectory = "/home/ervin";
        };
        # Cloudtop uses ervinadrian as its username and is evaluated with --impure
        # so Home Manager reads the invoking account's existing HOME instead of
        # assuming or creating /home/ervin.
        "ervinadrian@cloudtop" = mkHome {
          system = "x86_64-linux";
          profile = "cloudtop";
          username = "ervinadrian";
          homeDirectory =
            let
              home = builtins.getEnv "HOME";
            in
            if home == "" then "/nonexistent/cloudtop-home" else home;
        };
        "ervin@hp" = mkHome {
          system = "x86_64-linux";
          profile = "hp";
          homeDirectory = "/home/ervin";
        };
        "ervin@aslan" = mkHome {
          system = "x86_64-linux";
          profile = "aslan";
          homeDirectory = "/home/ervin";
        };
        "ervin@macbook-apple-silicon" = mkHome {
          system = "aarch64-darwin";
          profile = "macbook";
          homeDirectory = "/Users/ervin";
        };
      };

      darwinConfigurations = {
        "macbook-apple-silicon" = nix-darwin.lib.darwinSystem {
          system = "aarch64-darwin";
          modules = [
            ./nix/darwin/macbook.nix
            home-manager.darwinModules.home-manager
            (
              _:
              let
                hmTools = hmToolsFor "aarch64-darwin";
              in
              {
                home-manager = {
                  useGlobalPkgs = true;
                  useUserPackages = true;
                  backupCommand = "${hmTools.backupCollisionForActivation}/bin/hm-backup-collision-for-activation";
                  extraSpecialArgs = {
                    profile = "macbook";
                    inherit hmTools self;
                  };
                  users.ervin = {
                    imports = [
                      sops-nix.homeManagerModules.sops
                      ./nix/home/profiles/common.nix
                      ./nix/home/profiles/development.nix
                      ./nix/home/profiles/dev-configs.nix
                      ./nix/home/profiles/zsh.nix
                      ./nix/home/profiles/legacy-static.nix
                      ./nix/home/profiles/agents.nix
                      ./nix/home/profiles/t3.nix
                      ./nix/home/profiles/completions.nix
                      ./nix/home/profiles/macbook.nix
                    ];
                  };
                };
              }
            )
          ];
        };
      };

      packages = forAllSystems (
        system:
        let
          hmTools = hmToolsFor system;
          standaloneTools = (pkgsFor system).callPackage ./nix/packages { };
        in
        {
          # Source-built tools; CI caches these outputs by attribute name.
          inherit (standaloneTools) ebook-pipeline ghzinga zoetrope;
          bootstrap = bootstrapFor system;
          hm-apply = hmTools.applyCommand;
          hm-plan = hmTools.planCommand;
          hm-restore-backups = hmTools.restoreCollisions;
        }
      );

      apps = forAllSystems (
        system:
        let
          hmTools = hmToolsFor system;
        in
        {
          bootstrap = {
            type = "app";
            program = lib.getExe (bootstrapFor system);
            meta = {
              description = "Detect host profile, run plan checks, and optionally apply";
            };
          };
          hm-apply = {
            type = "app";
            program = lib.getExe hmTools.applyCommand;
            meta = {
              description = "Apply Home Manager configuration with collision backup handling";
            };
          };
          hm-plan = {
            type = "app";
            program = lib.getExe hmTools.planCommand;
            meta = {
              description = "Run Home Manager plan and file collision checks";
            };
          };
          hm-restore-backups = {
            type = "app";
            program = lib.getExe hmTools.restoreCollisions;
            meta = {
              description = "Restore Home Manager collision backup files";
            };
          };
        }
      );

      checks = forAllSystems (
        system:
        {
          bootstrap = bootstrapFor system;
          hm-secrets = hmSecretsCheckFor system (homeTargetsFor system);
          home-manager-backup-restore = (hmToolsFor system).test;
          rendered-shells = renderedShellCheckFor system;
        }
        // lib.optionalAttrs (system == "x86_64-linux") {
          chezmoi-parity = chezmoiParityCheckFor system [
            {
              profile = "aslan";
              output = "ervin@aslan";
            }
            {
              profile = "cloudtop";
              output = "ervinadrian@cloudtop";
            }
            {
              profile = "hp";
              output = "ervin@hp";
            }
            {
              profile = "lenovo";
              output = "ervin@lenovo";
            }
          ];
          home-aslan = self.homeConfigurations."ervin@aslan".activationPackage;
          home-cloudtop = self.homeConfigurations."ervinadrian@cloudtop".activationPackage;
          home-hp = self.homeConfigurations."ervin@hp".activationPackage;
          home-lenovo = self.homeConfigurations."ervin@lenovo".activationPackage;
          t3-settings =
            let
              cloudtop = self.homeConfigurations."ervinadrian@cloudtop".config.home.activation;
              aslan = self.homeConfigurations."ervin@aslan".config.home.activation;
              hp = self.homeConfigurations."ervin@hp".config.home.activation;
              lenovo = self.homeConfigurations."ervin@lenovo".config.home.activation;
              assertT3 =
                lib.assertMsg (
                  !(builtins.hasAttr "syncT3Settings" cloudtop)
                ) "cloudtop must not have syncT3Settings"
                && lib.assertMsg (builtins.hasAttr "syncT3Settings" aslan) "aslan must have syncT3Settings"
                && lib.assertMsg (lib.hasInfix "/home/ervin/.t3/userdata/settings.json" aslan.syncT3Settings.data) "aslan must fill settings.json"
                && lib.assertMsg (
                  !(lib.hasInfix "client-settings.json" aslan.syncT3Settings.data)
                ) "aslan must not fill client-settings.json"
                && lib.assertMsg (
                  builtins.hasAttr "syncT3Settings" hp
                  && !(lib.hasInfix "client-settings.json" hp.syncT3Settings.data)
                ) "hp must fill server settings only"
                && lib.assertMsg (
                  builtins.hasAttr "syncT3Settings" lenovo
                  && !(lib.hasInfix "client-settings.json" lenovo.syncT3Settings.data)
                ) "lenovo must fill server settings only";
            in
            assert assertT3;
            (pkgsFor system).runCommand "t3-settings-check" { } "touch $out";
        }
        // lib.optionalAttrs (system == "aarch64-darwin") {
          chezmoi-parity = chezmoiParityCheckFor system [
            {
              profile = "macbook";
              output = "ervin@macbook-apple-silicon";
            }
          ];
          darwin-macbook = self.darwinConfigurations."macbook-apple-silicon".system;
          home-macbook = self.homeConfigurations."ervin@macbook-apple-silicon".activationPackage;
          t3-settings =
            let
              darwinMac =
                self.darwinConfigurations."macbook-apple-silicon".config.home-manager.users.ervin.home.activation;
              homeMac = self.homeConfigurations."ervin@macbook-apple-silicon".config.home.activation;
              assertMac =
                name: act:
                lib.assertMsg (builtins.hasAttr "syncT3Settings" act) "${name} must have syncT3Settings"
                && lib.assertMsg (lib.hasInfix "/Users/ervin/.t3/userdata/settings.json" act.syncT3Settings.data) "${name} must fill settings.json"
                && lib.assertMsg (lib.hasInfix "/Users/ervin/.t3/userdata/client-settings.json" act.syncT3Settings.data) "${name} must fill client-settings.json";
            in
            assert assertMac "darwin-macbook" darwinMac && assertMac "home-macbook" homeMac;
            (pkgsFor system).runCommand "t3-settings-check" { } "touch $out";
        }
      );

      formatter = forAllSystems (system: (pkgsFor system).nixfmt);
    };
}
