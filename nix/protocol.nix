{ pkgs, src }:

let
  nodeModules = pkgs.importNpmLock.buildNodeModules {
    npmRoot = src + "/protocol/typescript";
    nodejs = pkgs.nodejs;
  };
in
pkgs.runCommand "bright-protocol-types"
  {
    nativeBuildInputs = [ pkgs.datamodel-code-generator pkgs.nodejs ];
  }
  ''
    mkdir -p $out/python $out/typescript
    for schema in ${src}/protocol/schemas/*.schema.json; do
      name=$(basename "$schema" .schema.json)
      datamodel-codegen \
        --input "$schema" \
        --input-file-type jsonschema \
        --output-model-type pydantic_v2.BaseModel \
        --target-python-version 3.13 \
        --use-annotated \
        --use-union-operator \
        --enum-field-as-literal all \
        --disable-timestamp \
        --formatters black isort \
        --output $out/python/$name.py
      ${nodeModules}/node_modules/.bin/json2ts \
        --input "$schema" \
        --output $out/typescript/$name.ts \
        --unreachableDefinitions
    done
  ''
