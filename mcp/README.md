# mcp

MCP servers for the agents. Each runs as a service of its own, serving MCP over HTTP on a unix socket that only the registry can open; the registry hands it to agents through their sandbox's proxy. See the NixOS module's `services.bright-registry.mcp.<name>` in the [README](../README.md#mcp-servers).

- [`movies/`](movies/): the movie watchlist and recommendations.
- [`linear-triage/`](linear-triage/): todo capture and triage in Linear.
- [`jellyfin-mcp/`](jellyfin-mcp/): the Jellyfin music library, mine and my friend's: search, playlists, tags and scans.
- [`web-search/`](web-search/): web search with Brave Search, for the assistant and coding agents.
