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

  sandboxSocket = "/run/bright-sandbox/podman.sock";
  # Session directories holding the egress sockets bind-mounted into containers.
  sandboxDirs = "/run/bright-sandboxes";
  mcpSocket = name: "/run/bright-mcp/${name}.sock";
  tracing = cfg.settings.tracing or null;

  mcpServer = { name, ... }: {
    options = {
      package = lib.mkOption {
        type = lib.types.package;
        example = lib.literalExpression "bright-factory.packages.x86_64-linux.movies";
      };
      command = lib.mkOption {
        type = lib.types.str;
        default = name;
        description = "The package's program. It serves MCP over HTTP at /mcp on the socket systemd passes it.";
      };
      agents = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Whether every harness's agents get this server through settings.mcp. False keeps it out of their config: the unit and its socket stay, but only a front you point at the socket — e.g. Tailscale Funnel — can reach it, so it should authenticate its clients (see jellyfin-mcp's MCP_TOKEN credential).";
      };
      environment = lib.mkOption {
        type = lib.types.attrsOf lib.types.str;
        default = { };
        example = { JELLYFIN_URL = "http://jellyfin.example:8096"; };
      };
      credentials = lib.mkOption {
        type = lib.types.attrsOf lib.types.str;
        default = { };
        example = { TMDB_API_KEY = "/run/secrets/tmdb-api-key"; };
        description = "Secret files, by credential name, passed to the server with LoadCredential. The in-repo servers read a secret from the credential named like its variable, e.g. TMDB_API_KEY.";
      };
      path = lib.mkOption {
        type = lib.types.listOf lib.types.package;
        default = [ ];
        example = lib.literalExpression "[ pkgs.openssh ]";
        description = "Packages on the server's PATH, e.g. for a command it runs.";
      };
      serviceConfig = lib.mkOption {
        type = lib.types.attrsOf lib.types.anything;
        default = { };
        description = "Extra systemd service settings for the server's unit, bright-mcp-<name>.service.";
      };
    };
  };
  harnesses = cfg.settings.harness or { };
  unsandboxed = lib.attrNames (lib.filterAttrs (_: h: !(h ? sandbox)) harnesses);

  sandboxUnit = {
    path = [ "/run/wrappers" pkgs.podman pkgs.passt pkgs.fuse-overlayfs ];
    serviceConfig = {
      User = "bright-sandbox";
      Group = "bright-sandbox";
      Environment = [
        "XDG_RUNTIME_DIR=/run/bright-sandbox"
        "HOME=/var/lib/bright-sandbox"
      ];
    };
  };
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

    telegramBotTokenFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/telegram-bot-token";
      description = "Telegram bot token for the chat in settings.telegram, passed to the service as a credential.";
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

    mcp = lib.mkOption {
      type = lib.types.attrsOf (lib.types.submodule mcpServer);
      default = { };
      example = lib.literalExpression ''
        { movies = { package = bright-factory.packages.x86_64-linux.movies; credentials.TMDB_API_KEY = "/run/secrets/tmdb"; }; }
      '';
      description = "MCP servers for every harness's agents. Each runs as its own unit, bright-mcp-<name>.service, started on demand by its socket, /run/bright-mcp/<name>.sock, which only the registry can open. Its state directory, /var/lib/bright-mcp-<name>, is also its HOME.";
    };

    sandbox = {
      enable = lib.mkEnableOption "agent sandboxes: a rootless podman, under its own user, that runs each session of a harness with `sandbox` settings in a container of its own";

      images = lib.mkOption {
        type = lib.types.attrsOf lib.types.package;
        default = { };
        example = lib.literalExpression ''
          { agent = bright-factory.lib.sandboxImage pkgs { packages = [ pkgs.claude-agent-acp pkgs.gh ]; }; }
        '';
        description = "Streamed images (dockerTools.streamLayeredImage) loaded into the sandbox podman at boot and on every change, e.g. from lib.sandboxImage. A harness names one by its name and tag, e.g. localhost/bright-agent:latest.";
      };
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [ {
    assertions = [
      {
        assertion = unsandboxed == [ ];
        message = "services.bright-registry: harnesses ${lib.concatStringsSep ", " unsandboxed} have no `sandbox`; every agent runs sandboxed (see sandboxes/README.md).";
      }
      {
        assertion = harnesses == { } || cfg.sandbox.enable;
        message = "services.bright-registry: harnesses need services.bright-registry.sandbox.enable.";
      }
    ];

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
          lib.optional (cfg.telegramBotTokenFile != null) "telegram-bot-token:${cfg.telegramBotTokenFile}"
          ++ lib.optional (cfg.githubAppKeyFile != null) "github-app-key:${cfg.githubAppKeyFile}"
          ++ lib.optional (
            cfg.githubWebhookSecretFile != null
          ) "github-webhook-secret:${cfg.githubWebhookSecretFile}";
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
  }
  (lib.mkIf cfg.sandbox.enable {
    services.bright-registry.settings.sandbox = {
      url = lib.mkDefault "unix://${sandboxSocket}";
      dir = lib.mkDefault "${sandboxDirs}/sessions";
    };

    # Not the registry's RuntimeDirectory: a DynamicUser keeps that behind
    # /run/private (0700 root), where podman can't reach the session directories.
    systemd.tmpfiles.rules = [
      "d /run/bright-sandbox 0750 bright-sandbox bright-sandbox -"
      "d ${sandboxDirs} 0770 bright-sandbox bright-sandbox -"
    ];

    virtualisation.podman.enable = true;

    users.users.bright-sandbox = {
      isSystemUser = true;
      group = "bright-sandbox";
      # Room for 256 containers, each in a user namespace of its own (--userns=auto).
      subUidRanges = [ { startUid = 1879048192; count = 16777216; } ];
      subGidRanges = [ { startGid = 1879048192; count = 16777216; } ];
      home = "/var/lib/bright-sandbox";
      createHome = true;
      # Rootless podman wants a real user session: its systemd cgroup manager
      # needs the session's dbus and private socket, and logind only creates
      # /run/user/$UID with a manager running from boot.
      linger = true;
    };
    users.groups.bright-sandbox = { };

    # podman's cgroup manager only engages when it finds the session bus; a
    # delegated user manager lets it create container cgroups instead of
    # falling back to writing under root-owned system.slice. Set on the unit
    # itself: a /etc drop-in would have to be written into the read-only
    # system-units store path, which already carries NixOS's own override.
    systemd.services."user@".serviceConfig.Delegate = "cpu cpuset io memory pids";

    # podman chmods a socket it creates to 0600, which would lock out the
    # registry; systemd creates it group-writable and hands it to podman.
    # ConditionUser: /etc/systemd/user units are seen by every user's manager.
    systemd.user.sockets.bright-sandbox-podman = {
      description = "Socket for the rootless podman that runs Bright Factory agent sandboxes";
      wantedBy = [ "sockets.target" ];
      unitConfig.ConditionUser = "bright-sandbox";
      listenStreams = [ sandboxSocket ];
      socketConfig = {
        SocketUser = "bright-sandbox";
        SocketGroup = "bright-sandbox";
        SocketMode = "0660";
      };
    };

    # KillMode=process: containers outlive restarts of the API service.
    systemd.user.services.bright-sandbox-podman = {
      description = "Rootless podman for Bright Factory agent sandboxes";
      requires = [ "bright-sandbox-podman.socket" ];
      after = [ "bright-sandbox-podman.socket" ];
      unitConfig.ConditionUser = "bright-sandbox";
      inherit (sandboxUnit) path;
      serviceConfig = {
        # Socket-activated: podman serves the socket systemd created, instead of
        # creating its own, so the group can use it.
        ExecStart = "${pkgs.podman}/bin/podman system service --time=0";
        KillMode = "process";
        UMask = "0007";
        Restart = "on-failure";
      };
    };

    systemd.services.bright-sandbox-images = {
      description = "Load the Bright Factory sandbox images";
      wantedBy = [ "multi-user.target" ];
      inherit (sandboxUnit) path;
      serviceConfig = sandboxUnit.serviceConfig // {
        Type = "oneshot";
        RemainAfterExit = true;
      };
      script = lib.concatMapStrings (image: ''
        ${image} | podman load
      '') (lib.attrValues cfg.sandbox.images);
    };

    systemd.services.bright-registry = {
      after = [ "bright-sandbox-images.service" ];
      wants = [ "bright-sandbox-images.service" ];
      path = [ pkgs.podman ];
      serviceConfig = {
        SupplementaryGroups = [ "bright-sandbox" ];
        ReadWritePaths = [ sandboxDirs ];
      };
    };
  })
  (lib.mkIf (cfg.mcp != { }) {
    services.bright-registry.settings.mcp = lib.mapAttrs (name: _: {
      url = "http://localhost/mcp";
      socket = mcpSocket name;
    }) (lib.filterAttrs (_: server: server.agents) cfg.mcp);

    users.groups.bright-mcp = { };

    systemd.sockets = lib.mapAttrs' (name: _: lib.nameValuePair "bright-mcp-${name}" {
      description = "Bright Factory MCP server ${name}";
      wantedBy = [ "sockets.target" ];
      listenStreams = [ (mcpSocket name) ];
      socketConfig = {
        SocketMode = "0660";
        SocketGroup = "bright-mcp";
      };
    }) cfg.mcp;

    systemd.services = lib.mapAttrs' (name: server: lib.nameValuePair "bright-mcp-${name}" {
      description = "Bright Factory MCP server ${name}";
      inherit (server) path;
      environment = lib.optionalAttrs (tracing != null) {
        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT = tracing.endpoint;
        OTEL_SERVICE_NAME = name;
        OTEL_RESOURCE_ATTRIBUTES = "openinference.project.name=${tracing.project or "bright-factory"}";
      } // { HOME = "/var/lib/bright-mcp-${name}"; } // server.environment;
      serviceConfig = lib.mkMerge [
        {
          ExecStart = "${server.package}/bin/${server.command}";
          LoadCredential = lib.mapAttrsToList (credential: file: "${credential}:${file}") server.credentials;
          Restart = "on-failure";

          DynamicUser = true;
          StateDirectory = "bright-mcp-${name}";
          WorkingDirectory = "/var/lib/bright-mcp-${name}";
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
        }
        server.serviceConfig
      ];
    }) cfg.mcp // {
      bright-registry.serviceConfig.SupplementaryGroups = [ "bright-mcp" ];
    };
  })
  ]);
}
