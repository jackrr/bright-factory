# clients/web

Browser chat client (TypeScript, Svelte 5, Vite), a thin client on the [chat API](../../protocol/README.md). Phone-first; wider on desktop.

- **Sidebar**: conversations, beside the open one on wide screens and in a drawer (☰) on narrow ones. Mine come first, then one collapsible section per loop, each by newest activity. Sub-sessions nest under their top-level session. Ones that need me or have unread messages are bold; the rest are gray. Sections and sub-session trees open on their own when they hold something waiting or the open session. Each row has an archive button. Follows `GET /stream` and refetches on change.
- **New chat** (`/`): starts a conversation from the composer.
- **Photos**: the composer's attach button attaches an image to a message, on its own or with text. The registry stores it (up to 10 MB) and the message carries a file part; the conversation shows the photo inline, fetched with the device token.
- **Conversation** (`/sessions/<id>`): replays the transcript, then streams live: text deltas and tool calls while a turn runs, then the finished message. Renders agent text as Markdown (raw HTML escaped), and links, files, artifacts, questions (answer in place), approvals (approve or deny) and status parts. Marks the session read while it is on screen.
- **Loops** (`/loops`, linked from the sidebar): every loop, seeded or agent-made, with its triggers, prompt and latest sessions. Read-only; agents edit loops through the sessions MCP server.
- **Tool calls**: when a turn ends, its streamed tool calls stay in the timeline as a collapsed "N tool calls" section before the reply. They live only in this browser tab: they aren't stored, so a reload or a later visit doesn't show them.
- **Trace**: with `[tracing] ui_url` set in the registry config, the header links the session's trace in Phoenix.
- **Session tree**: the header's "N sessions" lists the tree; tap a session to attach to it. Back goes to the parent.

Push notifications open `<web_url>/sessions/<id>`, which lands on the conversation.

## Serving

The registry serves the built client at `/`, from `web_root` in its config, so the client and the API share an origin. The NixOS module sets `web_root` to `packages.web` (`services.bright-registry.webPackage`). Set `web_url` to the registry's URL for push deep links.

## Auth

Each device signs in with its device token (`sudo bright-registry add-device <name>`), kept in `localStorage`. Streams use `fetch`, not `EventSource`, so they can send the bearer token; they reconnect from the last message seq.

## Installing on a phone

The client has a web app manifest. Browsers install it as an app only over HTTPS, e.g. through `tailscale serve`.

## Development

```sh
npm install
npm test                                    # node --test, no browser
BRIGHT_REGISTRY_URL=http://<registry-host>:8100 npm run dev   # proxies /api to the registry
npm run check                               # svelte-check (types and a11y)
npm run build                               # svelte-check, then vite build into dist/
```

### End-to-end tests

```sh
npm run e2e    # Playwright, in the dev shell
```

`e2e/registry.sh` starts a fresh registry whose only harness is the test echo agent (`registry/tests/echo_agent.py`), and Playwright runs Vite against it, on a phone-sized Chromium. Specs take screenshots with the `shot` fixture into `e2e/screenshots/<spec>/`. The dev shell provides Chromium through `PLAYWRIGHT_BROWSERS_PATH`; keep `@playwright/test` at the version of nixpkgs' `playwright-driver`.

`@bright-factory/protocol` resolves to `protocol/typescript/src` through a Vite alias and a tsconfig path.
