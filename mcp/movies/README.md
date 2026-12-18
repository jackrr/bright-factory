# movies

MCP server that keeps the user's movie library (watchlist, watched films, ratings, likes) in SQLite, with metadata from TMDB, and recommends from it. Vendored from [recommend-a-movie](https://github.com/jackrr/recommend-a-movie).

The library is the source of truth. A Letterboxd data export can seed it once; after that, films are added, removed and logged through the tools.

## Tools

- `search_movies`: filter the library by watched/watchlist/liked, rating, year, director, cast member, country, runtime and genre. Recommendations come from this: the agent turns mood, time and company into filters. Imports the Letterboxd export first if the library is empty and the export exists.
- `search_tmdb`: find films on TMDB by title, to get the `tmdb_id` the other tools take.
- `add_to_watchlist`, `remove_from_watchlist`: by `tmdb_id`.
- `mark_watched`: log a film as watched, with optional rating, like and date; takes it off the watchlist.
- `import_letterboxd_export`: seed the library from a Letterboxd export zip (Settings → Import & Export → Export Data on letterboxd.com).

## Configuration

- `TMDB_API_KEY` (required): TMDB API key (v3).
- `MOVIES_DB_PATH`: the SQLite library; default `~/.movies/movies.db`.
- `LETTERBOXD_EXPORT_PATH`: the export zip; default the newest `letterboxd-*.zip` next to the library.

Run it with `uv run movies` (stdio). Tests run offline: `uv run pytest mcp/movies`.
