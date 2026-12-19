# agents/assistant

The personal assistant is an ACP harness like any other: opencode on the gateway, given
[`assistant.md`](assistant.md) as its prompt. Turn off opencode's coding tools, so the model
only sees the MCP tools; see the opencode section of the root [`README.md`](../../README.md) for
Code Mode.

```nix
harness.assistant = {
  command = "opencode";
  args = [ "acp" ];
  env.OPENCODE_CONFIG_CONTENT = builtins.toJSON {
    # model and provider as for harness.opencode
    instructions = [ "${bright-factory}/agents/assistant/assistant.md" ];
    permission = {
      execute = "deny";
      bash = "deny";
      edit = "deny";
    };
  };
};
```
