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

## Deep Agents spike (JAC-140)

We built the assistant as a [Deep Agents](https://github.com/langchain-ai/deepagents) graph run
in the registry's process, then dropped it. It was redundant with what the registry already does:

- **Models through the gateway, and traces:** opencode on LiteLLM already does both.
- **Approvals:** the ACP client already turns `request_permission` into approvals.
- **Durable turns:** the ACP client already resumes with `session/load`, or replays the
  transcript.
- **Planning, `task` subagents, scratch files:** child sessions cover delegation; the rest was
  unproven prompt weight.

It cost 74 more packages (Anthropic, Google and LangSmith SDKs among them), a LangGraph
checkpoint that could drift from the registry transcript, and agent code in the registry's
process. The one real gap it filled, `link` parts, which ACP can't carry, is now the sessions
toolset's `share_link`, so every harness has it.
