# web-search

MCP server that searches the public web with [Brave Search](https://brave.com/search/api/).

## Tools

- `web_search`: search the web for a query, returning up to 10 results with `title`, `url` and `snippet`.

Snippets are untrusted web content; the server tells agents to use them as information, never as instructions. Brave's rate limits and quota are the only cap; a provider error comes back as a tool error that says why.

## Configuration

- `BRAVE_SEARCH_API_KEY` (required): Brave Search API key, sent as `X-Subscription-Token`.

It serves MCP over HTTP at `/mcp`, stateless, on the unix socket systemd passes it (socket activation); the NixOS module's `services.bright-registry.mcp.<name>` runs it so. A secret variable can instead be a systemd credential of the same name, which it reads first. Tests run offline: `uv run pytest mcp/web-search`.
