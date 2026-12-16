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
    cd ${src}/protocol/schemas
    # One run over the directory so cross-schema $refs become imports (modules are <name>_schema.py).
    datamodel-codegen \
      --input . \
      --input-file-type jsonschema \
      --output-model-type pydantic_v2.BaseModel \
      --target-python-version 3.13 \
      --use-annotated \
      --use-union-operator \
      --enum-field-as-literal all \
      --disable-timestamp \
      --formatters black isort \
      --output $out/python
    rm $out/python/__init__.py
    for schema in *.schema.json; do
      ${nodeModules}/node_modules/.bin/json2ts \
        --input "$schema" \
        --output $out/typescript/$(basename "$schema" .schema.json).ts \
        --unreachableDefinitions
    done
  ''
