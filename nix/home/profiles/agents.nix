{
  config,
  lib,
  pkgs,
  profile,
  ...
}:
let
  capabilities = import ../../lib/profiles.nix { inherit profile; };
  template = import ../../lib/template.nix { inherit lib; };
  isCloudtop = profile == "cloudtop";
  isMacbook = profile == "macbook";

  piPackage = lib.attrByPath [ "pi-coding-agent" ] null pkgs;
  agentPackages = builtins.filter (package: package != null) (
    map (name: lib.attrByPath [ name ] null pkgs) [
      "claude-code"
      "antigravity-cli"
      "codex"
    ]
  );

  skillEntries = builtins.readDir ../../../dot_agents/skills;
  excludedSkills = lib.optionals isCloudtop [
    "authoring"
    "shipping"
  ];
  skillFiles = lib.listToAttrs (
    map
      (name: {
        name = ".agents/skills/${name}";
        value.source = ../../../dot_agents/skills + "/${name}";
      })
      (
        builtins.filter (
          name: skillEntries.${name} == "directory" && !(builtins.elem name excludedSkills)
        ) (builtins.attrNames skillEntries)
      )
  );

  piExtensionEntries = builtins.readDir ../../../dot_pi/private_agent/extensions;
  piExtensionFiles = lib.listToAttrs (
    map
      (name: {
        name = ".pi/agent/extensions/${name}";
        value.source = ../../../dot_pi/private_agent/extensions + "/${name}";
      })
      (
        builtins.filter (name: piExtensionEntries.${name} == "regular" && lib.hasSuffix ".ts" name) (
          builtins.attrNames piExtensionEntries
        )
      )
  );

  piAgentSettings = {
    autocompleteMaxVisible = 15;
    collapseChangelog = true;
    enabledModels =
      if isCloudtop then
        [
          "google/gemini-4-neon:high"
          "google/gemini-helium:high"
        ]
      else
        [
          "claude-bridge/claude-opus-5-6:medium"
          "antigravity/gemini-4-neon:high"
          "antigravity/gemini-helium:high"
          "antigravity/claude-opus-5-5:medium"
          "openai-codex/gpt-6.3-astra:medium"
          "openai-codex/gpt-6.2-sol:high"
          "google/gemini-4-neon:high"
        ];
    defaultModel = if isCloudtop then "gemini-4-neon" else "claude-opus-5-6";
    defaultProvider = if isCloudtop then "google" else "claude-bridge";
    defaultThinkingLevel = if isCloudtop then "high" else "medium";
    hideThinkingBlock = true;
    packages = [
      "git:github.com/DietrichGebert/ponytail@c01848810e995f356b91dfcf5d1d24fa8c5dda67"
      "npm:@narumitw/pi-plan-mode@0.68.0"
      "npm:@trevonistrevon/pi-loop@0.8.9"
      "npm:pi-add-dir@1.3.1"
      "npm:pi-effort@0.1.1"
      "npm:pi-input-history@1.1.5"
      "npm:pi-interactive-shell@0.18.0"
      "npm:pi-intercom@0.19.0"
      "npm:pi-model-switch@0.3.0"
      "npm:pi-question-tool@0.1.1"
      "npm:pi-subagents@0.91.0"
      "npm:pi-web-access@0.49.0"
    ]
    ++ lib.optionals (!isCloudtop) [
      "npm:@estebanforge/pi-antigravity-bridge@1.24.0"
      "npm:pi-claude-bridge@0.13.4"
    ];
    quietStartup = true;
    skills = [
      "!skills/ponytail"
      "!skills/ponytail-*"
    ];
    subagents =
      if isCloudtop then
        {
          defaultModel = "google/gemini-helium:high";
          defaultProvider = "google";
          defaultThinking = "high";
        }
      else
        {
          defaultModel = "antigravity/gemini-helium:high";
          defaultProvider = "antigravity";
          defaultThinking = "high";
          agentOverrides = {
            worker.model = "antigravity/gemini-helium:high";
            delegate.model = "antigravity/gemini-helium:high";
            reviewer.model = "openai-codex/gpt-6.2-sol:high";
            oracle.model = "claude-bridge/claude-opus-5-6:medium";
            scout.model = "antigravity/gemini-helium:low";
          };
          agentOverridesByProvider = {
            openai-codex = {
              worker.model = "openai-codex/gpt-6.2-sol:medium";
              delegate.model = "openai-codex/gpt-6.2-sol:medium";
              scout.model = "openai-codex/gpt-6.2-sol:medium";
              reviewer.model = "openai-codex/gpt-6.2-sol:high";
              oracle.model = "openai-codex/gpt-6.3-astra:medium";
            };
            antigravity = {
              worker.model = "antigravity/gemini-helium:high";
              delegate.model = "antigravity/gemini-helium:high";
              scout.model = "antigravity/gemini-helium:low";
              reviewer.model = "antigravity/gemini-4-neon:high";
              oracle.model = "antigravity/gemini-4-neon:high";
            };
            google = {
              worker.model = "google/gemini-helium:high";
              delegate.model = "google/gemini-helium:high";
              scout.model = "google/gemini-helium:low";
              reviewer.model = "google/gemini-4-neon:high";
              oracle.model = "google/gemini-4-neon:high";
            };
          };
        };
    theme = "dark";
  };

  piAgentModels = {
    providers = {
      google.modelOverrides = {
        "gemini-4-neon".contextWindow = 500000;
      };
    }
    # Local inference servers (Splash Qwen4 :8081, Splash Qwen3.6 :8082, llama-server router :8080).
    // lib.optionalAttrs isMacbook {
      llamacpp = builtins.fromJSON (builtins.readFile ../../data/pi-llamacpp-provider.json);
      splash = builtins.fromJSON (builtins.readFile ../../data/pi-splash-provider.json);
      "splash-fast" = builtins.fromJSON (builtins.readFile ../../data/pi-splash-fast-provider.json);
    };
  };

  piAppendSystem = template.renderTemplate {
    conditions = {
      ".is_cloudtop" = isCloudtop;
      "not .is_cloudtop" = !isCloudtop;
    };
  } (builtins.readFile ../../../dot_pi/private_agent/APPEND_SYSTEM.md.tmpl);

  agentsTemplate = builtins.readFile ../../../dot_agents/AGENTS.md.tmpl;
  agentsMd = template.renderTemplate {
    conditions.".is_cloudtop" = false;
  } agentsTemplate;

  # Cloudtop appends private rules from the age-encrypted cloudtop.md.age.
  # Render the template around a marker so activation can splice in the
  # decrypted text with chezmoi's exact whitespace, never via /nix/store.
  cloudtopRulesMarker = "@DOTS_CLOUDTOP_RULES@";
  agentsAroundRules = lib.splitString cloudtopRulesMarker (
    template.renderTemplate {
      conditions.".is_cloudtop" = true;
      values."include \"dot_agents/cloudtop.md.age\" | decrypt | trim" = cloudtopRulesMarker;
    } agentsTemplate
  );
  agentsPrefix =
    assert builtins.length agentsAroundRules == 2;
    pkgs.writeText "AGENTS.md.prefix" (builtins.elemAt agentsAroundRules 0);
  agentsSuffix = pkgs.writeText "AGENTS.md.suffix" (builtins.elemAt agentsAroundRules 1);
  cloudtopAgentsFallback =
    (builtins.elemAt agentsAroundRules 0) + (builtins.elemAt agentsAroundRules 1);

  piAgentsTemplate = builtins.readFile ../../../dot_pi/private_agent/AGENTS.md.tmpl;
  piAgentsIncludeTag = ''includeTemplate "dot_agents/AGENTS.md.tmpl" .'';
  renderPiAgents =
    includedAgents:
    template.renderTemplate {
      conditions = {
        ".is_cloudtop" = isCloudtop;
        "not .is_cloudtop" = !isCloudtop;
      };
      values.${piAgentsIncludeTag} = includedAgents;
    } piAgentsTemplate;

  piAgentContext = renderPiAgents agentsMd;

  piAgentsAroundRules =
    assert builtins.length agentsAroundRules == 2;
    lib.splitString cloudtopRulesMarker (
      renderPiAgents (
        (builtins.elemAt agentsAroundRules 0) + cloudtopRulesMarker + (builtins.elemAt agentsAroundRules 1)
      )
    );
  piAgentsPrefix =
    assert builtins.length piAgentsAroundRules == 2;
    pkgs.writeText "pi-AGENTS.md.prefix" (builtins.elemAt piAgentsAroundRules 0);
  piAgentsSuffix = pkgs.writeText "pi-AGENTS.md.suffix" (builtins.elemAt piAgentsAroundRules 1);
  cloudtopPiAgentsFallback =
    (builtins.elemAt piAgentsAroundRules 0) + (builtins.elemAt piAgentsAroundRules 1);

  ageActivation = import ../../lib/age-activation.nix { inherit lib pkgs; };
  agentsMdPath = "${config.home.homeDirectory}/.agents/AGENTS.md";

  claudeStatusline = pkgs.writeText "claude-statusline.sh" (
    template.renderTemplate {
      conditions = {
        ".is_linux" = capabilities.isLinux;
        "not .is_linux" = !capabilities.isLinux;
      };
    } (builtins.readFile ../../../dot_claude/executable_statusline.sh.tmpl)
  );

  piAgentSettingsFile = pkgs.writeText "pi-agent-settings.json" (builtins.toJSON piAgentSettings);
  piAuthDefaultsFile = pkgs.writeText "pi-auth-defaults.json" (
    builtins.toJSON {
      "claude-bridge" = {
        type = "api_key";
        key = "not-used";
        env.CLAUDE_CODE_ENTRYPOINT = "pi-claude-bridge";
      };
    }
  );

  geminiSettings = {
    security.auth.selectedType = "gemini-api-key";
    general = {
      previewFeatures = true;
      vimMode = true;
      enablePromptCompletion = true;
      sessionRetention = {
        enabled = true;
        warningAcknowledged = true;
        maxAge = "365d";
      };
      enableAutoUpdate = false;
      preferredEditor = "neovim";
      plan.enabled = true;
    };
    ui = {
      dynamicWindowTitle = false;
      hideBanner = true;
      showMemoryUsage = true;
      showLineNumbers = false;
      hideWindowTitle = true;
      useBackgroundColor = false;
      hideTips = true;
      footer = {
        showLabels = true;
        items = [
          "workspace"
          "git-branch"
          "model-name"
          "context-used"
          "quota"
          "memory-usage"
          "session-id"
          "code-changes"
          "token-count"
        ];
      };
      showModelInfoInChat = true;
      autoThemeSwitching = false;
    };
    tools.shell.showColor = true;
    experimental.modelSteering = true;
    model = {
      compressionThreshold = 0.6;
    };
    agents.overrides = { };
    mcpServers = {
      rust-analyzer = {
        command = "rust-analyzer-mcp";
        args = [ ];
      };
      google-workspace = {
        command = "node";
        args = [
          "${config.home.homeDirectory}/.gemini/extensions/google-workspace/workspace-server/dist/index.js"
        ];
      };
    };
    context.fileName = [
      "AGENTS.md"
      "GEMINI.md"
    ];
    skills = [ "~/.agents/skills" ];
  };

  claudeSettings = {
    agentPushNotifEnabled = true;
    autoDreamEnabled = false;
    cleanupPeriodDays = 365;
    effortLevel = "medium";
    enabledPlugins = {
      "claude-md-management@claude-plugins-official" = true;
      "code-review@claude-plugins-official" = true;
      "code-simplifier@claude-plugins-official" = true;
      "commit-commands@claude-plugins-official" = true;
      "feature-dev@claude-plugins-official" = true;
      "frontend-design@claude-plugins-official" = true;
      "lua-lsp@claude-plugins-official" = true;
      "pyright-lsp@claude-plugins-official" = true;
      "rust-analyzer-lsp@claude-plugins-official" = true;
      "security-guidance@claude-plugins-official" = true;
      "skill-creator@claude-plugins-official" = true;
      "superpowers@claude-plugins-official" = true;
    };
    permissions.allow = [ "Bash(git push no-mistakes *)" ];
    env =
      if isCloudtop then
        {
          ANTHROPIC_BASE_URL = "http://localhost:4000";
          ANTHROPIC_AUTH_TOKEN = "sk-dummy-key-for-proxy";
          CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS = "1";
          CLAUDE_CODE_DISABLE_STREAMING = "1";
          CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS = "1";
        }
      else
        {
          CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS = "1";
        };
    includeCoAuthoredBy = false;
    inputNeededNotifEnabled = true;
    model = if isCloudtop then "sonnet[1m]" else "sonnet";
    remoteControlAtStartup = false;
    skipAutoPermissionPrompt = true;
    skipDangerousModePermissionPrompt = true;
    statusLine = {
      command = "bash ${config.home.homeDirectory}/.claude/statusline.sh";
      type = "command";
    };
    tui = "fullscreen";
    voice.enabled = false;
    voice.mode = "hold";
    voiceEnabled = false;
    hooks = {
      SessionStart = [
        {
          matcher = "";
          hooks = [
            {
              type = "command";
              command = "command -v chrome-devtools-axi >/dev/null 2>&1 && chrome-devtools-axi || true";
              timeout = 10;
            }
          ];
        }
        {
          matcher = "";
          hooks = [
            {
              type = "command";
              command = "command -v gh-axi >/dev/null 2>&1 && gh-axi || true";
              timeout = 10;
            }
          ];
        }
        {
          matcher = "";
          hooks = [
            {
              type = "command";
              command = "command -v lavish-axi >/dev/null 2>&1 && lavish-axi || true";
              timeout = 10;
            }
          ];
        }
      ]
      ++ lib.optionals (!isCloudtop) [
        {
          matcher = "";
          hooks = [
            {
              type = "command";
              command = "[ -x \"$HOME/.local/bin/quota-watch\" ] && \"$HOME/.local/bin/quota-watch\" --hook text-session-start || true";
              timeout = 20;
            }
          ];
        }
      ];
    }
    // lib.optionalAttrs (!isCloudtop) {
      UserPromptSubmit = [
        {
          matcher = "";
          hooks = [
            {
              type = "command";
              command = "[ -x \"$HOME/.local/bin/quota-watch\" ] && \"$HOME/.local/bin/quota-watch\" --hook text-periodic || true";
              timeout = 20;
            }
          ];
        }
      ];
    };
  };

  geminiSettingsFile = pkgs.writeText "gemini-settings.json" (builtins.toJSON geminiSettings);
  claudeSettingsFile = pkgs.writeText "claude-settings.json" (builtins.toJSON claudeSettings);

  syncWritableJson = pkgs.writeShellApplication {
    name = "sync-writable-json";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.jq
    ];
    text = builtins.readFile ../../scripts/sync-writable-json.sh;
  };
in
{
  home = {
    packages = agentPackages;

    # Sync agent settings.json files as regular writable files so Pi, Claude
    # Code, and Gemini CLI can persist runtime changes (/effort, /model, theme)
    # without hitting EACCES against /nix/store, while keeping Nix defaults in sync.
    # On Cloudtop, ~/.agents/AGENTS.md and ~/.pi/agent/AGENTS.md are regular
    # mode 0600 files assembled at activation from the public templates plus
    # the decrypted private rules.
    activation = {
      syncAgentSettings = lib.hm.dag.entryAfter [ "restoreLinkCommand" ] ''
        sync_flags=()
        if [[ -v DRY_RUN ]]; then
          sync_flags+=(--dry-run)
        fi
        ${pkgs.python3}/bin/python3 ${../../scripts/sync-claude-skills.py} \
          "''${sync_flags[@]}" \
          ${lib.escapeShellArgs (
            [ config.home.homeDirectory ] ++ map (name: "--exclude=${name}") excludedSkills
          )}
        ${lib.optionalString (!isCloudtop) ''
          ${pkgs.python3}/bin/python3 ${../../scripts/sync-t3-antigravity-hooks.py} \
            "''${sync_flags[@]}" \
            ${lib.escapeShellArg config.home.homeDirectory}
        ''}
        ${syncWritableJson}/bin/sync-writable-json \
          "''${sync_flags[@]}" \
          --preserve defaultThinkingLevel \
          --preserve defaultModel \
          --preserve defaultProvider \
          --preserve lastChangelogVersion \
          --preserve extensionChangelogVersions \
          ${lib.escapeShellArg "${config.home.homeDirectory}/.pi/agent/settings.json"} \
          ${piAgentSettingsFile}
        ${syncWritableJson}/bin/sync-writable-json \
          "''${sync_flags[@]}" \
          --preserve model \
          --preserve effortLevel \
          --preserve theme \
          ${lib.escapeShellArg "${config.home.homeDirectory}/.claude/settings.json"} \
          ${claudeSettingsFile}
        ${syncWritableJson}/bin/sync-writable-json \
          "''${sync_flags[@]}" \
          --preserve selectedAuthType \
          --preserve theme \
          ${lib.escapeShellArg "${config.home.homeDirectory}/.gemini/settings.json"} \
          ${geminiSettingsFile}
        ${lib.optionalString (!isCloudtop) ''
          ${syncWritableJson}/bin/sync-writable-json \
            "''${sync_flags[@]}" \
            --merge \
            ${lib.escapeShellArg "${config.home.homeDirectory}/.pi/agent/auth.json"} \
            ${piAuthDefaultsFile}
        ''}
      '';

      renderCloudtopAgentRules = lib.mkIf isCloudtop (
        lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
          ageActivation.decryptToHome {
            name = "AGENTS.md";
            source = ../../../dot_agents/cloudtop.md.age;
            target = agentsMdPath;
            identity = "${config.xdg.configHome}/chezmoi/key.txt";
            prefix = agentsPrefix;
            suffix = agentsSuffix;
            fallback = pkgs.writeText "AGENTS.md" cloudtopAgentsFallback;
          }
        )
      );

      renderCloudtopPiAgentRules = lib.mkIf isCloudtop (
        lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
          ageActivation.decryptToHome {
            name = "pi-AGENTS.md";
            source = ../../../dot_agents/cloudtop.md.age;
            target = "${config.home.homeDirectory}/.pi/agent/AGENTS.md";
            identity = "${config.xdg.configHome}/chezmoi/key.txt";
            prefix = piAgentsPrefix;
            suffix = piAgentsSuffix;
            fallback = pkgs.writeText "pi-AGENTS.md" cloudtopPiAgentsFallback;
          }
        )
      );
    };

    file =
      skillFiles
      // piExtensionFiles
      // lib.optionalAttrs (!isCloudtop) {
        ".agents/AGENTS.md".text = agentsMd;
        ".gemini/config/hooks.json".source = ../../../dot_gemini/config/hooks.json;
        ".gemini/config/skills.json".text = builtins.toJSON {
          entries = [ { path = "${config.home.homeDirectory}/.agents/skills"; } ];
        };
      }
      // {
        # Same as chezmoi's symlink_CLAUDE.md / symlink_GEMINI.md / symlink_AGENTS.md.
        ".claude/CLAUDE.md".source = config.lib.file.mkOutOfStoreSymlink agentsMdPath;
        ".claude/statusline.sh" = {
          source = claudeStatusline;
          executable = true;
        };
        ".codex/AGENTS.md".source = config.lib.file.mkOutOfStoreSymlink agentsMdPath;
        ".codex/hooks.json".source = ../../../dot_codex/hooks.json;
        ".gemini/GEMINI.md".source = config.lib.file.mkOutOfStoreSymlink agentsMdPath;
        ".local/bin/quota-watch" = {
          source = ../../../private_dot_local/bin/executable_quota-watch;
          executable = true;
        };
        ".pi/agent/APPEND_SYSTEM.md".text = piAppendSystem;
      };
  };

  programs.pi-coding-agent = {
    enable = true;
    package = piPackage;
    extraPackages = with pkgs; [
      fd
      git
      jq
      ripgrep
    ];
    keybindings = builtins.fromJSON (builtins.readFile ../../../dot_pi/private_agent/keybindings.json);
    models = piAgentModels;
    context = lib.mkIf (!isCloudtop) piAgentContext;
  };
}
