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

  piPackage = lib.attrByPath [ "pi-coding-agent" ] null pkgs;
  agentPackages = builtins.filter (package: package != null) (
    map (name: lib.attrByPath [ name ] null pkgs) [
      "claude-code"
      "antigravity-cli"
    ]
  );

  skillEntries = builtins.readDir ../../../dot_agents/skills;
  skillFiles = lib.listToAttrs (
    map (name: {
      name = ".agents/skills/${name}";
      value.source = ../../../dot_agents/skills + "/${name}";
    }) (builtins.filter (name: skillEntries.${name} == "directory") (builtins.attrNames skillEntries))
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
        [ "google/gemini-3.8-flash:high" ]
      else
        [
          "claude-bridge/claude-opus-5-5:medium"
          "antigravity/gemini-4-neon:high"
          "openai-codex/gpt-6.2-sol:high"
          "google/gemini-4-neon:high"
        ];
    defaultModel = if isCloudtop then "gemini-3.8-flash" else "claude-opus-5-5";
    defaultProvider = if isCloudtop then "google" else "claude-bridge";
    defaultThinkingLevel = if isCloudtop then "high" else "medium";
    hideThinkingBlock = true;
    lastChangelogVersion = "1.7.0";
    packages = [
      "npm:pi-mcp-adapter"
      "npm:pi-subagents"
      "npm:pi-web-access"
      "npm:@narumitw/pi-plan-mode"
      "npm:pi-add-dir"
      "npm:pi-interactive-shell"
      "npm:@trevonistrevon/pi-loop"
      "npm:pi-input-history"
    ]
    ++ lib.optionals (!isCloudtop) [
      "npm:pi-claude-bridge"
      "npm:pi-effort"
      "git:github.com/DietrichGebert/ponytail"
      "npm:@estebanforge/pi-antigravity-bridge"
    ];
    quietStartup = true;
    subagents =
      if isCloudtop then
        {
          defaultModel = "google/gemini-3.8-flash:high";
          defaultProvider = "google";
          defaultThinking = "high";
        }
      else
        {
          defaultModel = "antigravity/gemini-4-hydrogen:high";
          defaultProvider = "antigravity";
          defaultThinking = "high";
          agentOverrides = {
            worker.model = "antigravity/gemini-4-hydrogen:high";
            delegate.model = "antigravity/gemini-4-hydrogen:high";
            reviewer.model = "openai-codex/gpt-6.2-sol:high";
            oracle.model = "claude-bridge/claude-opus-5-5:medium";
            scout.model = "claude-bridge/claude-haiku-5-5:high";
          };
          agentOverridesByProvider = {
            openai-codex = {
              worker.model = "openai-codex/gpt-6-luna:high";
              delegate.model = "openai-codex/gpt-6-luna:high";
              scout.model = "openai-codex/gpt-6-luna:high";
              oracle.model = "openai-codex/gpt-6.2-sol:high";
            };
            antigravity = {
              worker.model = "antigravity/gemini-4-hydrogen:high";
              delegate.model = "antigravity/gemini-4-hydrogen:high";
              scout.model = "antigravity/gemini-4-hydrogen:high";
              reviewer.model = "antigravity/gemini-4-neon:high";
              oracle.model = "antigravity/gemini-4-neon:high";
            };
            google = {
              worker.model = "google/gemini-4-hydrogen:high";
              delegate.model = "google/gemini-4-hydrogen:high";
              scout.model = "google/gemini-4-hydrogen:high";
              reviewer.model = "google/gemini-4-neon:high";
              oracle.model = "google/gemini-4-neon:high";
            };
          };
        };
    theme = "dark";
  }
  // lib.optionalAttrs (!isCloudtop) {
    extensions = [ "-builtin:mcp" ];
    extensionChangelogVersions = {
      "{\"source\":\"npm:pi-mcp-adapter\",\"scope\":\"user\"}" = "7.0.1";
      "{\"source\":\"npm:pi-subagents\",\"scope\":\"user\"}" = "0.90.0";
      "{\"source\":\"npm:pi-web-access\",\"scope\":\"user\"}" = "0.48.0";
      "{\"source\":\"npm:pi-lens\",\"scope\":\"user\"}" = "4.5.3";
      "{\"source\":\"npm:pi-interactive-shell\",\"scope\":\"user\"}" = "0.18.0";
      "{\"source\":\"npm:@trevonistrevon/pi-loop\",\"scope\":\"user\"}" = "0.8.2";
      "{\"source\":\"npm:pi-effort\",\"scope\":\"user\"}" = "0.1.1";
      "{\"source\":\"npm:@estebanforge/pi-antigravity-bridge\",\"scope\":\"user\"}" = "1.17.2";
      "{\"source\":\"npm:@narumitw/pi-plan-mode\",\"scope\":\"user\"}" = "0.63.4";
    };
  };

  piAgentModels = {
    providers = {
      google.modelOverrides = {
        "gemini-3.1-pro-preview".contextWindow = 500000;
        "gemini-3.8-flash".contextWindow = 272000;
      };
    }
    // lib.optionalAttrs (!isCloudtop) {
      "openai-codex".modelOverrides = {
        "gpt-5.6-luna".contextWindow = 272000;
        "gpt-5.6-sol".contextWindow = 272000;
        "gpt-5.6-terra".contextWindow = 272000;
        "gpt-6-astra".contextWindow = 272000;
        "gpt-6-luna".contextWindow = 272000;
        "gpt-6-sol".contextWindow = 272000;
        "gpt-6.1-sol".contextWindow = 272000;
      };
      "claude-bridge".modelOverrides = {
        "claude-opus-5-5".contextWindow = 272000;
        "claude-sonnet-5-5".contextWindow = 272000;
      };
    };
  };

  piAgentContext = template.renderBlock {
    open = "{{ if not .is_cloudtop -}}";
    close = "{{ end -}}";
    condition = !isCloudtop;
  } (builtins.readFile ../../../dot_pi/private_agent/AGENTS.md.tmpl);

  piAppendSystem = template.renderBlock {
    open = "{{ if .is_cloudtop -}}";
    elseTag = "{{ else -}}";
    close = "{{ end -}}";
    condition = isCloudtop;
  } (builtins.readFile ../../../dot_pi/private_agent/APPEND_SYSTEM.md.tmpl);

  agentsTemplate = builtins.readFile ../../../dot_agents/AGENTS.md.tmpl;
  agentsBlock = {
    open = "{{- if .is_cloudtop }}";
    close = "{{- end }}";
  };

  agentsMd = template.renderBlock (agentsBlock // { condition = false; }) agentsTemplate;

  # Cloudtop appends private rules from the age-encrypted cloudtop.md.age.
  # Render the template around a marker so activation can splice in the
  # decrypted text with chezmoi's exact whitespace, never via /nix/store.
  cloudtopRulesMarker = "@DOTS_CLOUDTOP_RULES@";
  agentsAroundRules = lib.splitString cloudtopRulesMarker (
    template.renderBlock (agentsBlock // { condition = true; }) (
      lib.replaceStrings
        [
          "{{ include \"dot_agents/cloudtop.md.age\" | decrypt | trim }}"
        ]
        [ cloudtopRulesMarker ]
        agentsTemplate
    )
  );
  agentsPrefix =
    assert builtins.length agentsAroundRules == 2;
    pkgs.writeText "AGENTS.md.prefix" (builtins.elemAt agentsAroundRules 0);
  agentsSuffix = pkgs.writeText "AGENTS.md.suffix" (builtins.elemAt agentsAroundRules 1);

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
in
{
  home = {
    packages = agentPackages;

    # On Cloudtop, ~/.agents/AGENTS.md is a regular mode 0600 file assembled at
    # activation from the public template plus the decrypted private rules.
    activation.renderCloudtopAgentRules = lib.mkIf isCloudtop (
      lib.hm.dag.entryAfter [ "restoreLinkCommand" ] (
        ageActivation.decryptToHome {
          name = "AGENTS.md";
          source = ../../../dot_agents/cloudtop.md.age;
          target = agentsMdPath;
          identity = "${config.xdg.configHome}/chezmoi/key.txt";
          prefix = agentsPrefix;
          suffix = agentsSuffix;
          fallback = pkgs.writeText "AGENTS.md" agentsMd;
        }
      )
    );

    file =
      skillFiles
      // piExtensionFiles
      // lib.optionalAttrs (!isCloudtop) {
        ".agents/AGENTS.md".text = agentsMd;
      }
      // {
        # Same as chezmoi's symlink_CLAUDE.md / symlink_GEMINI.md.
        ".claude/CLAUDE.md".source = config.lib.file.mkOutOfStoreSymlink agentsMdPath;
        ".claude/statusline.sh" = {
          source = claudeStatusline;
          executable = true;
        };
        ".codex/hooks.json".source = ../../../dot_codex/hooks.json;
        ".gemini/GEMINI.md".source = config.lib.file.mkOutOfStoreSymlink agentsMdPath;
        ".local/bin/quota-watch" = {
          source = ../../../private_dot_local/bin/executable_quota-watch;
          executable = true;
        };
        ".pi/agent/APPEND_SYSTEM.md".text = piAppendSystem;
        ".gemini/settings.json".text = builtins.toJSON {
          security.auth.selectedType = "gemini-api-key";
          general = {
            previewFeatures = true;
            vimMode = true;
            enablePromptCompletion = true;
            sessionRetention = {
              enabled = true;
              warningAcknowledged = true;
              maxAge = "30d";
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
            name = "gemini-3.1-pro-preview-customtools";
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
        ".claude/settings.json".text = builtins.toJSON {
          agentPushNotifEnabled = true;
          autoDreamEnabled = false;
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
          hooks.SessionStart = [
            {
              matcher = "";
              hooks = [
                {
                  type = "command";
                  command = "chrome-devtools-axi";
                  timeout = 10;
                }
              ];
            }
            {
              matcher = "";
              hooks = [
                {
                  type = "command";
                  command = "gh-axi";
                  timeout = 10;
                }
              ];
            }
            {
              matcher = "";
              hooks = [
                {
                  type = "command";
                  command = "lavish-axi";
                  timeout = 10;
                }
              ];
            }
            {
              matcher = "";
              hooks = [
                {
                  type = "command";
                  command = "[ -x \"$HOME/.local/bin/quota-watch\" ] && \"$HOME/.local/bin/quota-watch\" --once || true";
                  timeout = 20;
                }
              ];
            }
          ];
        };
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
    settings = piAgentSettings;
    keybindings = builtins.fromJSON (builtins.readFile ../../../dot_pi/private_agent/keybindings.json);
    models = piAgentModels;
    context = piAgentContext;
  };
}
