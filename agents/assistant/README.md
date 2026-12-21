# agents/assistant

The personal assistant is an ACP harness like any other: opencode on the gateway, given
[`assistant.md`](assistant.md) as its prompt. Turn off opencode's coding tools, so the model
only sees the MCP tools; see the opencode section of the root [`README.md`](../../README.md) for
Code Mode.

Its skills, e.g. [`listening-inbox`](skills/listening-inbox/SKILL.md), are in [`skills/`](skills/).
The registry gives them to the harness, whichever agent it runs; see
[Skills](../../README.md#skills).

```nix
harness.assistant = {
  command = "opencode";
  args = [ "acp" ];
  skills = [ "${bright-factory}/agents/assistant/skills" ];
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
