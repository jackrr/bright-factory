self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.bright-registry;
  settingsFormat = pkgs.formats.toml { };
in
{
  options.services.bright-registry = {
    enable = lib.mkEnableOption "Bright Factory session registry";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.registry;
    };

    host = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8100;
    };

    settings = lib.mkOption {
      type = settingsFormat.type;
      default = { };
      example = {
        sessions_mcp_url = "http://127.0.0.1:8100/mcp";
        harness.claude-code.command = "claude-code-acp";
      };
      description = "Registry config (TOML). The database defaults to the service's state directory.";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.bright-registry = {
      description = "Bright Factory session registry";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];

      environment = {
        BRIGHT_REGISTRY_HOST = cfg.host;
        BRIGHT_REGISTRY_PORT = toString cfg.port;
        BRIGHT_REGISTRY_CONFIG = settingsFormat.generate "bright-registry.toml" cfg.settings;
      };

      serviceConfig = {
        ExecStart = "${cfg.package}/bin/bright-registry";
        Restart = "on-failure";

        DynamicUser = true;
        StateDirectory = "bright-registry";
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
        MemoryDenyWriteExecute = true;
        RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];
        CapabilityBoundingSet = "";
        SystemCallArchitectures = "native";
        SystemCallFilter = [ "@system-service" "~@privileged" "~@resources" ];
      };
    };
  };
}
