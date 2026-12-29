# protocol

The contract between the registry and everything that talks to it. JSON Schema in `schemas/` is the source of truth. Python (`python/`, pydantic) and TypeScript (`typescript/`) types are generated from it with `nix run .#gen-protocol`.

| Schema | What it defines |
| --- | --- |
| `message.schema.json` | `Message` and its structured parts. |
| `session.schema.json` | `Session`: one node of a session tree. |
| `chat.schema.json` | Request, response and stream bodies of the chat API. |
| `sessions.schema.json` | Results of the sessions MCP server's tools. |

## Chat API, v1

The chat API is how clients (terminal, Emacs, browser) talk to the registry. Clients talk to the registry only, and the registry talks ACP to agents. Every path is under `/api/v1`; a breaking change gets a new prefix. The registry serves the OpenAPI document at `/api/v1/openapi.json`.

### Auth

Every request carries `Authorization: Bearer <device token>`. Each device has its own token. On the registry host:

```sh
sudo bright-registry add-device phone    # prints the token once
sudo bright-registry devices
sudo bright-registry revoke-device phone
```

### Endpoints

| Method and path | Body | Returns |
| --- | --- | --- |
| `GET /inbox?archived=<bool>` | | `Inbox` |
| `GET /harnesses` | | `Harnesses` |
| `GET /tracing` | | `Tracing` |
| `GET /loops` | | `Loops` |
| `POST /sessions` | `StartRequest` | `Session` (201) |
| `GET /sessions/{id}` | | `Conversation` |
| `GET /sessions/{id}/transcript?after=<seq>` | | `Transcript` |
| `GET /sessions/{id}/stream?after=<seq>` | | SSE of `StreamEvent` |
| `POST /sessions/{id}/messages` | `SendRequest` | `SendResponse` |
| `POST /sessions/{id}/photo` | multipart: `file` (image), optional `text` | `SendResponse` |
| `GET /photos/{id}` | | The photo's bytes, as its media type |
| `POST /sessions/{id}/approvals/{approval_id}` | `DecideRequest` | `Message` |
| `POST /sessions/{id}/read` | `ReadRequest` | 204 |
| `POST /sessions/{id}/halt` | | 204 |
| `POST /sessions/{id}/archive` | | 204 |
| `DELETE /sessions/{id}/archive` | | 204 |
| `GET /stream` | | SSE of `SessionEvent` and `ReadEvent`, for every session |

Errors are `{"detail": "..."}` with 400 (bad request, e.g. unknown harness), 401, 403 or 404.

- **Inbox.** Lists the top-level sessions (`parent_id` null) that aren't archived, each with its tree, ordered by `attention`. Within each attention, the newest activity comes first. `unread` is true when the top-level transcript has a message I didn't send after `read_seq`. `loop` and `loop_key` name the loop and dedup key of the run that started the top-level session, or are null.
- **Attention.** Each `Conversation` carries one, from its whole tree:
  - `needs-me`: some session in the tree needs me (a question or an approval).
  - `working`: some session is working, waiting on its parent, or mid-turn.
  - `failed`: the top-level session failed.
  - `done`: nothing is running and nothing needs me.

  When a conversation becomes `needs-me` or `failed`, or one I started becomes `done`, the registry pushes a notification to Telegram. It links `<web_url>/sessions/<id>` in the browser client.
- **Harnesses.** Lists the configured harnesses and the default: `default_harness` in the registry config, else the first configured.
- **Tracing.** `ui_url` is the Phoenix UI from `[tracing] ui_url` in the registry config, or null. Each turn is one trace; `Session.trace_id` names the session's latest turn's trace, null before its first turn. Clients link it as `<ui_url>/redirects/traces/<trace_id>`, which Phoenix redirects to the trace in its project.
- **Loops.** Lists every loop with its latest sessions, read-only; agents edit loops through the sessions MCP server.
- **Start.** Creates a top-level session. `harness` defaults to the registry's default harness. `parts`, when given, are its first message.
- **Send.** Works on any session in any tree, which is how a client attaches to a child and steps in. To answer a question, send to the session that asked and set `question_id`. The answer is the text of the text parts. `queued` is true when the session was mid-turn. The message then waits for the next turn, and enters the transcript (and the stream) only when that turn starts. The agent is told it was sent mid-turn, or, if a halt ended that turn, that it interrupted it; to send a queued message now, halt the session. Sending also marks the session read up to its latest message, as does deciding an approval.
- **Photos.** Attaches a photo to a message, as a multipart upload of an image file with optional text. The registry stores the photo (up to 10 MB; anything else is a 400, larger a 413) and the message carries a `file` part whose `url` is `GET /photos/{id}`, which serves the bytes as the photo's media type. The browser client fetches photos with its device token and shows them inline.
- **Approve.** When an agent asks permission for an action, its session posts an `approval` part with no `decision` and goes to `needs-me`. Approvals always come to me, even from a child session, never to its parent. `tool_call_id` names the tool call it's for, so a live client can show it on that call; a client that missed the call's `tool-call` events shows `action` instead. Deciding posts the same part with `decision` set, sent by me, and the session goes back to `working`, or to whatever else it is waiting on. A pending approval lasts only as long as the agent's turn, so after a restart deciding it returns 404.
- **Agent questions.** When an agent asks a question mid-turn through ACP form elicitation (e.g. opencode's `question` tool), its session posts one `question` part per form field, each with the field's choices as `options`, and goes to `needs-me`. Answer it like any question; text naming an option picks it, other text is a free answer. The `answer` part enters the transcript right away and the turn carries on. An unanswered question is dropped with the turn.
- **Halt.** Stops the running turn of the session and of every session under it, through ACP `session/cancel`. Each agent ends its turn early and what it said so far stays in the transcript. Pending approvals in those sessions are denied and questions to me dropped. Queued messages still start the next turn.
- **Archive.** Archives the conversation the session is in. The inbox leaves archived conversations out; `GET /inbox?archived=true` lists only them. `DELETE` unarchives. `Conversation.archived` says which. A session with `origin` `loop` archives its conversation when it closes `done`, so a finished loop run leaves the inbox on its own; a failed one stays for me to look at.
- **Read.** Moves the session's read cursor forward to `seq`. It never moves back. Every connected device gets a `read` event.

### Streaming

`GET /sessions/{id}/stream` first replays the session's transcript after `after`, or after the `Last-Event-ID` header if that is greater. It then follows live. It carries:

- `message`: a message entered this session's transcript. The SSE `id` is its `seq`, so a browser `EventSource` resumes where it left off on reconnect.
- `session`: a session in this tree was created or changed status.
- `text-delta`: agent text as it streams. Deltas aren't stored or replayed. The finished message follows as a `message` event.
- `tool-call`: an agent's tool call started or progressed: its `title`, `kind`, `status` and the `paths` it touches. The first event for a `tool_call_id` starts the call. Later ones carry only the fields that changed, so merge them by id. Like deltas, tool calls aren't stored or replayed.
- `read`: the session was marked read up to `seq`, on any device.

The SSE event name is the body's `type`. `seq` is global across sessions and increases. Idle connections get a keepalive comment.

### Serialization

An optional field that has no value is left out. A field that is required but nullable, such as `Session.parent_id`, is sent as `null`.

## Sessions MCP server

Agents orchestrate other agents through the registry's MCP server at `/mcp` (streamable HTTP, stateless). The registry hands it to every session it starts, as the `sessions` MCP server, with a bearer token scoped to that session. Its address defaults to the registry's own host and port; override it with `sessions_mcp_url` in the registry config.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `spawn_session` | `task`, optional `harness`, `app` | The child's `Session`. |
| `send_to_session` | `child_id`, `message` | `Sent` |
| `send_to_parent` | `message` | `Sent` |
| `list_children` | | `Session[]` |
| `ask_parent` | `question` | `Asked` |
| `answer_child` | `question_id`, `answer` | `Answered` |
| `close_session` | optional `status` | Text. |
| `share_link` | `url`, optional `title`, `kind` | The posted `Message`. |
| `list_loops` | | `Loop[]` |
| `save_loop` | `loop` | The saved `Loop`. |
| `delete_loop` | `name` | Text. |
| `load_skill` | `name` | The skill's instructions, as text. |

- **Reach.** A token reaches only its own session's parent and children. `send_to_session` takes only the caller's own children. A request without a live session token gets 401: a session's tokens are revoked when it is done or failed, and it gets a new one if I reopen it. A session can't message or answer a closed session; only I can reopen one. A refused call returns a tool error.
- **Spawn.** The caller becomes the parent, with `origin` `agent`. `harness` defaults to the caller's. `app` is recorded as the session's `sandbox`; launching it is the sandbox registry's job.
- **Reports.** `send_to_parent` wakes the caller's parent with a text message, `Message from child session <id>: <message>`, e.g. a child's result. A top-level session has no parent: it gets a tool error.
- **Questions.** `ask_parent` returns right away, and the agent should end its turn. The asker goes to `waiting-on-parent`, and the question arrives as the parent's next message, a `question` part. From a top-level session it comes to me, and the session goes to `needs-me`. Questions are matched by id, so several can be open at once, and the asker keeps waiting between turns until all are answered. `answer_child` answers one of them; the answer arrives as the child's next message, an `answer` part. If the parent is closed, or closes before answering, the question comes to me instead, and the asker goes to `needs-me`.
- **Links.** ACP carries only text, so an agent shares something to open (a playlist, a PR) with `share_link`. It posts a `link` part in the caller's own conversation right away, as its own `agent` message, ahead of the turn's text reply.
- **Status.** When a child is closed by someone other than its parent, the parent gets a `status` part, unless the parent is closed too.
- **Closing.** `close_session` closes the caller itself, as `done` (the default) or `failed`. Its tokens are revoked at once, as for any closed session; a loop session closed `done` is archived, so a finished loop run leaves the inbox on its own, and a failed one stays for me to look at. The loops' prompts tell their sessions to close themselves once their work succeeds.
- **Skills.** `load_skill` reads one of the skills of the caller's harness, which its instructions name; any other name is a tool error that lists the caller's skills. See the root README.
- **Loops.** Any session can list loops; each shows whether it is `seeded` from the registry config. Seeded loops cannot be saved over or deleted, and the call fails without asking me. Otherwise `save_loop` (create, or replace by name) and `delete_loop` ask me for approval first, as an `approval` part showing the new loop and, when replacing, the old one; the session is `needs-me` until I decide, and a denial is a tool error. A loop's sessions are top-level, with `origin` `loop`. See the root README.
