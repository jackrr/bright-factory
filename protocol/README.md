# protocol

The contract between the registry and everything that talks to it. JSON Schema in `schemas/` is the source of truth. Python (`python/`, pydantic) and TypeScript (`typescript/`) types are generated from it with `nix run .#gen-protocol`.

| Schema | What it defines |
| --- | --- |
| `message.schema.json` | `Message` and its structured parts. |
| `session.schema.json` | `Session`: one node of a session tree. |
| `chat.schema.json` | Request, response and stream bodies of the chat API. |

## Chat API, v1

The chat API is how clients (terminal, Emacs, browser) talk to the registry. Clients talk to the registry only, and the registry talks ACP to agents. Every path is under `/api/v1`; a breaking change gets a new prefix. The registry serves the OpenAPI document at `/api/v1/openapi.json`.

### Auth

Every request carries `Authorization: Bearer <device token>`. Each device has its own token. On big-guy:

```sh
sudo bright-registry add-device phone    # prints the token once
sudo bright-registry devices
sudo bright-registry revoke-device phone
```

### Endpoints

| Method and path | Body | Returns |
| --- | --- | --- |
| `GET /inbox` | | `Inbox` |
| `POST /sessions` | `StartRequest` | `Session` (201) |
| `GET /sessions/{id}` | | `Conversation` |
| `GET /sessions/{id}/transcript?after=<seq>` | | `Transcript` |
| `GET /sessions/{id}/stream?after=<seq>` | | SSE of `StreamEvent` |
| `POST /sessions/{id}/messages` | `SendRequest` | `SendResponse` |
| `POST /sessions/{id}/approvals/{approval_id}` | `DecideRequest` | `Message` |
| `POST /sessions/{id}/read` | `ReadRequest` | 204 |
| `GET /stream` | | SSE of `SessionEvent` and `ReadEvent`, for every session |

Errors are `{"detail": "..."}` with 400 (bad request, e.g. unknown harness), 401, 403 or 404.

- **Inbox.** Lists the top-level sessions (`parent_id` null), each with its tree. Order: a tree with a `needs-me` session, then one with a working session, then by the top-level session's status (`failed`, `idle`, `done`). Within each group, the newest activity comes first. `unread` is true when the top-level transcript has a message I didn't send after `read_seq`.
- **Start.** Creates a top-level session. `harness` defaults to `assistant`. `parts`, when given, are its first message.
- **Send.** Works on any session in any tree, which is how a client attaches to a child and steps in. To answer a question, send to the session that asked and set `question_id`. The answer is the text of the text parts. `queued` is true when the session was mid-turn. The message then waits for the next turn, and enters the transcript (and the stream) only when that turn starts.
- **Approve.** When an agent asks permission for an action, its session posts an `approval` part with no `decision` and goes to `needs-me`. Approvals always come to me, even from a child session, never to its parent. `tool_call_id` names the tool call it's for, so a live client can show it on that call; a client that missed the call's `tool-call` events shows `action` instead. Deciding posts the same part with `decision` set, sent by me, and the session goes back to `working`. A pending approval lasts only as long as the agent's turn, so after a restart deciding it returns 404.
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
