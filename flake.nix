{
  description = "Bright Factory: session registry, protocol, agents, tools and clients";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, pyproject-nix, uv2nix, pyproject-build-systems, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      python = pkgs.python313;

      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };

      pythonSet = (pkgs.callPackage pyproject-nix.build.packages { inherit python; }).overrideScope (
        nixpkgs.lib.composeManyExtensions [
          pyproject-build-systems.overlays.default
          overlay
        ]
      );

      protocolTypes = import ./nix/protocol.nix { inherit pkgs; src = ./.; };

      dev = {
        packages = [ python pkgs.uv pkgs.nodejs ];
        env = {
          UV_PYTHON = python.interpreter;
          UV_PYTHON_DOWNLOADS = "never";
          # matches @playwright/test in clients/web/package.json
          PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers-chromium}";
          PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";
        };
      };
    in
    {
      packages.${system} = rec {
        registry = pythonSet.mkVirtualEnv "bright-registry-env" { bright-registry = [ ]; };
        movies = pythonSet.mkVirtualEnv "movies-env" { movies = [ ]; };
        linear-triage = pythonSet.mkVirtualEnv "linear-triage-env" { linear-triage = [ ]; };
        jellyfin-mcp = pythonSet.mkVirtualEnv "jellyfin-mcp-env" { jellyfin-mcp = [ ]; };
        web-search = pythonSet.mkVirtualEnv "web-search-env" { web-search = [ ]; };
        protocol-types = protocolTypes;
        web = import ./nix/web.nix { inherit pkgs; src = ./.; };
        default = registry;
      };

      apps.${system}.gen-protocol = {
        type = "app";
        meta.description = "Regenerate protocol types from protocol/schemas";
        program = toString (pkgs.writeShellScript "gen-protocol" ''
          set -eu
          root=$(${pkgs.git}/bin/git rev-parse --show-toplevel)
          install -m 644 ${protocolTypes}/python/*.py "$root/protocol/python/src/bright_protocol/"
          install -m 644 ${protocolTypes}/typescript/*.ts "$root/protocol/typescript/src/"
        '');
      };

      nixosModules.default = import ./nix/module.nix self;

      lib.sandboxImage = pkgs: import ./nix/sandbox-image.nix { inherit pkgs; };

      # The dev shell's tools and variables, for the dev agent: see agents/dev/README.md.
      lib.devSandboxImage = hostPkgs: { packages ? [ ], ... }@args:
        self.lib.sandboxImage hostPkgs (args // {
          name = args.name or "bright-dev";
          # glibc, so prebuilt binaries from npm run: workerd, which the Astro Cloudflare
          # adapter spawns to prerender, needs /lib64/ld-linux-x86-64.so.2, which
          # sandbox-image.nix exposes once glibc is linked into the image's /lib.
          packages = dev.packages ++ [ hostPkgs.glibc ] ++ packages;
          env = dev.env // {
            # Chromium finds no fonts without it, outside NixOS
            FONTCONFIG_FILE = "${pkgs.makeFontsConf { fontDirectories = [ pkgs.dejavu_fonts ]; }}";
          } // (args.env or { });
        });

      checks.${system} = {
        protocol-up-to-date = pkgs.runCommand "protocol-up-to-date" { } ''
          for f in ${protocolTypes}/python/*.py; do
            diff -u "$f" ${./protocol/python/src/bright_protocol}/$(basename "$f")
          done
          for f in ${protocolTypes}/typescript/*.ts; do
            diff -u "$f" ${./protocol/typescript/src}/$(basename "$f")
          done
          touch $out
        '';

        module =
          let
            osConfig = (nixpkgs.lib.nixosSystem {
              inherit system;
              modules = [
                self.nixosModules.default
                {
                  services.bright-registry.enable = true;
                  services.bright-registry.sandbox = {
                    enable = true;
                    images.agent = self.lib.sandboxImage pkgs { packages = [ pkgs.gh ]; };
                  };
                  services.bright-registry.mcp.movies = {
                    package = self.packages.${system}.movies;
                    credentials.TMDB_API_KEY = "/run/secrets/tmdb";
                  };
                  services.bright-registry.mcp.external = {
                    package = self.packages.${system}.jellyfin-mcp;
                    agents = false;
                  };
                  boot.loader.grub.enable = false;
                  fileSystems."/" = { device = "none"; fsType = "tmpfs"; };
                  system.stateVersion = "25.11";
                }
                ({ config, ... }: {
                  assertions = [
                    {
                      assertion = config.services.bright-registry.settings.mcp ? movies
                        && !(config.services.bright-registry.settings.mcp ? external);
                      message = "services.bright-registry.mcp: a server with agents = false must keep its unit but stay out of settings.mcp";
                    }
                  ];
                })
              ];
            }).config;
            userUnits = osConfig.systemd.user.units;
          in
          pkgs.linkFarm "module" {
            "bright-registry.service" = osConfig.systemd.units."bright-registry.service".unit;
            "bright-mcp-movies.service" = osConfig.systemd.units."bright-mcp-movies.service".unit;
            "bright-mcp-movies.socket" = osConfig.systemd.units."bright-mcp-movies.socket".unit;
            "bright-mcp-external.service" = osConfig.systemd.units."bright-mcp-external.service".unit;
            "bright-mcp-external.socket" = osConfig.systemd.units."bright-mcp-external.socket".unit;
            "bright-sandbox-podman.service" = userUnits."bright-sandbox-podman.service".unit;
            "bright-sandbox-podman.socket" = userUnits."bright-sandbox-podman.socket".unit;
          };
      };

      devShells.${system}.default = pkgs.mkShell {
        inherit (dev) packages env;
        shellHook = ''
          unset PYTHONPATH
        '';
      };
    };
}
