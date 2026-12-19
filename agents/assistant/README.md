# agents/assistant

The Deep Agents harness (JAC-140): a [Deep Agents](https://github.com/langchain-ai/deepagents) graph that the registry runs in its own process, as a `Harness` beside the ACP ones.

## How a turn runs

Nothing stays resident between turns. Each turn:

1. connects the registry's `[mcp.*]` servers and the sessions toolset (over HTTP MCP, with the session's token);
2. builds the graph from the harness's profile and model;
3. resumes the session's LangGraph thread (`thread_id` = session id) from the SQLite checkpoint. A thread with no checkpoint is seeded from the registry transcript;
4. streams the reply as text deltas and tool-call events. The reply's text and any `share_link` links go out as one message at the end.

Tools listed in `approve` pause the graph (`interrupt_on`). The registry turns each pause into an approval, so the session goes to `needs-me` and the decision resumes the graph. `halt` cancels the turn and keeps the session open.

Model calls go to the gateway through `ChatOpenAI` (`GatewayChat`, which flattens Deep Agents' system-prompt blocks into one string), with the turn's `traceparent` header. With `[tracing]`, OpenInference spans for the graph, its model calls and its tools land under the turn's `invoke_agent` span.

## Profiles

| Profile | Files | Approval by default | Prompt |
| --- | --- | --- | --- |
| `assistant` | Scratch: stored in the conversation's checkpoint | none | [`prompts/assistant.md`](src/bright_assistant/prompts/assistant.md) |
| `coder` | The harness's `cwd`, plus `execute`, unsandboxed | `execute` | [`prompts/coder.md`](src/bright_assistant/prompts/coder.md) |

## Config

Each harness with `models` becomes one entry per model, named `{harness}-{model}`. That gives a matrix across Deep Agents and ACP harnesses alike:

```toml
default_harness = "assistant-local"
sessions_mcp_url = "http://127.0.0.1:8100/mcp"

[gateway]
url = "http://127.0.0.1:4000/v1"  # the OpenAI-compatible gateway; key from GATEWAY_API_KEY

[harness.assistant]
type = "deepagents"
models = ["local", "sonnet"]

[harness.coder]
type = "deepagents"
models = ["local"]
cwd = "/srv/work"

[harness.claude-code]
command = "claude-agent-acp"
models = ["sonnet", "opus"]  # sets ANTHROPIC_MODEL; still on subscription billing
```

The checkpoints live in `checkpoints.db` beside the registry's database (`checkpoints = ...` to move it). The coder's `cwd` must be in the module's `readWritePaths`.

## Spike findings

Status: built and tested with fake models, including the feature-request flow end to end through the real sessions MCP endpoint (`tests/test_feature_request_flow.py`). **Not yet run against real models on the deployed registry.** The sections still to fill are marked.

### What Deep Agents gave us

- Planning (`write_todos`), `task` subagents, file tools on swappable backends, and a shell backend for the coder.
- Human-in-the-loop, through `interrupt_on`. It was about 20 lines to wire to the registry's approvals.
- Checkpointing, and a patch for tool calls left dangling after a cancelled turn.
- Conversation summarisation when context gets long.

Our own code is about 350 lines: the harness, the config, and two prompts.

### What fought us

- **`deepagents-acp` ignores the MCP servers ACP hands it.** Combined with ACP carrying only text, which would rule out `link` parts, this pushed us to run in-process instead.
- **`langchain-mcp-adapters` needs `mcp<2`**; the registry is on `mcp` 2.x. We used `langchain.mcp` (beta, on fastmcp 4) instead. Its multi-server config mounts an in-process proxy that prefixes tool names and left a thread hanging at exit, so we use one client per server.
- **Dependency weight:** the lockfile went from 57 to 131 packages. That includes the Anthropic and Google SDKs and langsmith, which Deep Agents requires but we don't use.
- Deep Agents' Anthropic prompt caching does nothing through `ChatOpenAI`.

### Still to answer on big-guy

- How `local` (qwen) handles orchestration: spawning, relaying questions, passing answers back.
- How `coder-local` compares with `claude-code-sonnet` on the same feature request.
- Whether `write_todos` and `task` ever fire in real conversations, or are just prompt weight.
- Whether the traces read well in Phoenix.
- **Verdict:** does Deep Agents earn its keep versus a plain tool loop?
