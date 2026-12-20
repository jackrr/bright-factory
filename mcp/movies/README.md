# movies

MCP server that keeps the user's movie library (watchlist, watched films, ratings, likes) in SQLite, with metadata from TMDB, and recommends from it. Vendored from [recommend-a-movie](https://github.com/jackrr/recommend-a-movie).

Films are keyed by TMDB id. To bring in history from elsewhere, e.g. a Letterboxd export, hand it to an agent and have it call the tools.

## Tools

- `search_movies`: filter the library by watched/watchlist/liked, rating, year, director, cast member, country, runtime and genre. Recommendations come from this: the agent turns mood, time and company into filters.
- `search_tmdb`: find films on TMDB by title, to get the `tmdb_id` the other tools take.
- `get_tmdb_details`: director, cast, genres, runtime, country and overview of up to 10 films by `tmdb_id`, to tell apart films that share a title.
- `add_to_watchlist`, `remove_from_watchlist`: by `tmdb_id`.
- `mark_watched`: log a film as watched, with optional rating, like and date; takes it off the watchlist. Called again on a watched film, it changes its rating or like and keeps its date.

A TMDB failure (missing or rejected key, TMDB down) comes back as a tool error that says why. A crash comes back to the agent only as `Error executing tool <name>`; with tracing, its exception is recorded on the `tools/call` span.

## Configuration

- `TMDB_API_KEY` (required): TMDB API key (v3).
- `MOVIES_DB_PATH`: the SQLite library; default `~/.movies/movies.db`.

It serves MCP over HTTP at `/mcp`, stateless, on the unix socket systemd passes it (socket activation); the NixOS module's `services.bright-registry.mcp.<name>` runs it so. A secret variable can instead be a systemd credential of the same name, which it reads first. Tests run offline: `uv run pytest mcp/movies`.
