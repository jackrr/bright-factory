{ pkgs, src }:

let
  nodeModules = pkgs.importNpmLock.buildNodeModules {
    npmRoot = src + "/clients/web";
    nodejs = pkgs.nodejs;
  };
in
pkgs.runCommand "bright-web"
  {
    nativeBuildInputs = [ pkgs.nodejs ];
  }
  ''
    cp -r ${src}/protocol ${src}/clients .
    chmod -R u+w clients
    cd clients/web
    ln -s ${nodeModules}/node_modules node_modules
    npm test
    npm run build
    cp -r dist $out
  ''
