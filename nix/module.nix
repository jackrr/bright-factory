self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.bright-registry;
  settingsFormat = pkgs.formats.toml { };
  configFile = settingsFormat.generate "bright-registry.toml" cfg.settings;

  # Runs the CLI as the service's dynamic user, against its state directory.
  admin = pkgs.writeShellScriptBin "bright-registry" ''
    exec ${pkgs.systemd}/bin/systemd-run --quiet --pipe --wait --collect \
      -p DynamicUser=yes -p User=bright-registry -p StateDirectory=bright-registry \
      --setenv=BRIGHT_REGISTRY_CONFIG=${configFile} \
      ${cfg.package}/bin/bright-registry "$@"
  '';
in
{
  options.services.bright-registry = {
    enable = lib.mkEnableOption "Bright Factory session registry";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.registry;
    };

    webPackage = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.web;
      description = "The browser client, served at /. null serves the API only.";
    };

    host = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8100;
    };

    firewallInterfaces = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "tailscale0" ];
      description = "Interfaces to open the port on, e.g. the tailnet's. Pair with host = \"0.0.0.0\".";
    };

    settings = lib.mkOption {
      type = settingsFormat.type;
      default = { };
      example = {
        sessions_mcp_url = "http://127.0.0.1:8100/mcp";
        default_harness = "claude-code";
        harness.claude-code.command = "claude-agent-acp";
      };
      description = "Registry config (TOML). The database defaults to the service's state directory.";
    };

    agentPackages = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ ];
      example = lib.literalExpression "[ pkgs.claude-agent-acp ]";
      description = "Packages on the service's PATH, for the harness commands and the tools their agents run.";
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/bright-registry.env";
      description = "Environment file for the service and the agents it starts, e.g. CLAUDE_CODE_OAUTH_TOKEN=... or ANTHROPIC_API_KEY=...";
    };

    readWritePaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "/srv/work" ];
      description = "Paths agents may write besides the state directory, e.g. a harness's cwd. The service runs as a dynamic user, so they must be writable by it.";
    };

    ntfyTokenFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/ntfy-token";
      description = "Access token for the ntfy topic in settings.ntfy.url, passed to the service as a credential.";
    };

    githubAppKeyFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/github-app.pem";
      description = "Private key of the GitHub App in settings.github.app_id, passed to the service as a credential.";
    };

    githubWebhookSecretFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/github-webhook-secret";
      description = "The GitHub App's webhook secret, passed to the service as a credential. Without it, webhooks are refused and loops rely on polling.";
    };

    agentLinkerKeyFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/agent-linker";
      description = "SSH private key the jellyfin-mcp server links albums with, passed to the service as the credential agent-linker, at /run/credentials/bright-registry.service/agent-linker.";
    };
  };

  config = lib.mkIf cfg.enable {
    services.bright-registry.settings.web_root = lib.mkIf (cfg.webPackage != null) (
      lib.mkDefault "${cfg.webPackage}"
    );

    environment.systemPackages = [ admin ];

    networking.firewall.interfaces = lib.genAttrs cfg.firewallInterfaces (_: {
      allowedTCPPorts = [ cfg.port ];
    });

    systemd.services.bright-registry = {
      description = "Bright Factory session registry";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];

      path = cfg.agentPackages;

      environment = {
        BRIGHT_REGISTRY_HOST = cfg.host;
        BRIGHT_REGISTRY_PORT = toString cfg.port;
        BRIGHT_REGISTRY_CONFIG = configFile;
        HOME = "/var/lib/bright-registry";
      };

      serviceConfig = {
        ExecStart = "${cfg.package}/bin/bright-registry";
        LoadCredential =
          lib.optional (cfg.ntfyTokenFile != null) "ntfy-token:${cfg.ntfyTokenFile}"
          ++ lib.optional (cfg.githubAppKeyFile != null) "github-app-key:${cfg.githubAppKeyFile}"
          ++ lib.optional (
            cfg.githubWebhookSecretFile != null
          ) "github-webhook-secret:${cfg.githubWebhookSecretFile}"
          ++ lib.optional (cfg.agentLinkerKeyFile != null) "agent-linker:${cfg.agentLinkerKeyFile}";
        EnvironmentFile = lib.optional (cfg.environmentFile != null) cfg.environmentFile;
        Restart = "on-failure";

        DynamicUser = true;
        StateDirectory = "bright-registry";
        WorkingDirectory = "/var/lib/bright-registry";
        ReadWritePaths = cfg.readWritePaths;
        UMask = "0077";

        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        PrivateDevices = true;
        NoNewPrivileges = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];
        CapabilityBoundingSet = "";
        SystemCallArchitectures = "native";
        SystemCallFilter = [ "@system-service" "~@privileged" "~@resources" ];
      };
    };
  };
}
