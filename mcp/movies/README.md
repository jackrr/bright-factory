# movies

MCP server that keeps the user's movie library (watchlist, watched films, ratings, likes) in SQLite, with metadata from TMDB, and recommends from it. Vendored from [recommend-a-movie](https://github.com/jackrr/recommend-a-movie).

Films are keyed by TMDB id. To bring in history from elsewhere, e.g. a Letterboxd export, hand it to an agent and have it call the tools.

## Tools

- `search_movies`: filter the library by watched/watchlist/liked, rating, year, director, cast member, country, runtime and genre. Recommendations come from this: the agent turns mood, time and company into filters.
- `search_tmdb`: find films on TMDB by title, to get the `tmdb_id` the other tools take.
- `add_to_watchlist`, `remove_from_watchlist`: by `tmdb_id`.
- `mark_watched`: log a film as watched, with optional rating, like and date; takes it off the watchlist.

## Configuration

- `TMDB_API_KEY` (required): TMDB API key (v3).
- `MOVIES_DB_PATH`: the SQLite library; default `~/.movies/movies.db`.

Run it with `uv run movies` (stdio). Tests run offline: `uv run pytest mcp/movies`.
