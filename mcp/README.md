# mcp

MCP servers for the agents. Each is a stdio server the registry hands to agents through its `[mcp.<name>]` config.

- [`movies/`](movies/): the movie watchlist and recommendations.
- [`linear-triage/`](linear-triage/): todo capture and triage in Linear.
- [`jellyfin-mcp/`](jellyfin-mcp/): the Jellyfin music library, mine and my friend's: search, playlists, tags and scans.
