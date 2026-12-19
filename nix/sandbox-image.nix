# An agent sandbox image, what each session's filesystem starts from: a base toolset plus
# `packages`, and the `agent` user (uid 1000) the registry runs agents as.
{ pkgs }:
{
  name ? "bright-agent",
  tag ? "latest",
  packages ? [ ],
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
  env = pkgs.buildEnv {
    name = "${name}-env";
    paths = base ++ packages;
    pathsToLink = [ "/bin" "/share" "/etc" "/lib" ];
  };
in
pkgs.dockerTools.streamLayeredImage {
  inherit name tag;
  contents = [
    env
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
  '';
  enableFakechroot = false;
  config = {
    Env = [
      "PATH=/bin:/usr/bin"
      "HOME=/home/agent"
      "USER=agent"
      "LANG=C.UTF-8"
    ];
    WorkingDir = "/home/agent";
  };
}
