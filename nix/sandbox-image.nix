# An agent sandbox image, what each session's filesystem starts from: a base toolset plus
# `packages` and `env`, and the `agent` user (uid 1000) the registry runs agents as.
{ pkgs }:
{
  name ? "bright-agent",
  tag ? "latest",
  packages ? [ ],
  env ? { },
}:
let
  base = with pkgs; [
    bashInteractive
    coreutils
    findutils
    gnugrep
    gnused
    gawk
    gnutar
    gzip
    diffutils
    less
    which
    curl
    git
    ripgrep
    socat
    cacert
  ];
  root = pkgs.buildEnv {
    name = "${name}-env";
    paths = base ++ packages;
    pathsToLink = [ "/bin" "/share" "/etc" "/lib" ];
  };
in
pkgs.dockerTools.streamLayeredImage {
  inherit name tag;
  contents = [
    root
    (pkgs.dockerTools.fakeNss.override {
      extraPasswdLines = [ "agent:x:1000:1000:agent:/home/agent:/bin/bash" ];
      extraGroupLines = [ "agent:x:1000:" ];
    })
    pkgs.dockerTools.usrBinEnv
    pkgs.dockerTools.binSh
  ];
  fakeRootCommands = ''
    mkdir -p home/agent tmp
    chown 1000:1000 home/agent
    chmod 1777 tmp
    # Prebuilt, non-Nix binaries carry /lib64/ld-linux-x86-64.so.2 as their interpreter
    # (workerd, from npm, for one); Nix's glibc keeps the loader in lib/, so make it
    # findable at /lib64 too, for images that link glibc in via `packages`.
    ln -sfn lib lib64
  '';
  enableFakechroot = false;
  config = {
    Env = [
      "PATH=/bin:/usr/bin"
      "HOME=/home/agent"
      "USER=agent"
      "LANG=C.UTF-8"
    ] ++ pkgs.lib.mapAttrsToList (k: v: "${k}=${v}") env;
    WorkingDir = "/home/agent";
  };
}
