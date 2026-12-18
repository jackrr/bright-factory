# Recommend a movie

This is an MCP server that makes recommendations given a user's Letterboxd watchlist and some basic inputs about the movie.

## Pre-requisites

- Letterboxd user name. This is used to pull the user's existing watchlist and already watched movies
- TMDB API key - for pulling movie metadata (genre, year, crew, etc)

## What's in the box

An MCP server that exposes functions to:
- Refresh cached user movie data:
  1. Reads a Letterboxd data export zip (Settings → Import & Export → Export Data on letterboxd.com) to a local cache
  2. Enriches all the user's cached film data with additional metadata from TMDB
- Search for movies matching criteria
  1. First refreshes user data (see previous) if no cache is built
  2. Allows filtering user data for watched vs watch-list, liked, rating, year made, director, cast members, country of origin, length, genre

## Setup

1. Install dependencies: `uv sync`
2. Export your data from letterboxd.com (Settings → Import & Export → Export Data) and place the zip somewhere the server can read it.
3. Set environment variables:
   - `TMDB_API_KEY` (required) — your TMDB API key
   - `LETTERBOXD_EXPORT_PATH` (optional) — path to the export zip; defaults to the most recent `letterboxd-*.zip` found in the repo root
   - `RECOMMEND_A_MOVIE_DB_PATH` (optional) — path to the SQLite cache file; defaults to `~/.recommend-a-movie/cache.db`
4. Run the server: `uv run recommend-a-movie`

## Development

Run the test suite with `uv run pytest`. All tests run offline (no live Letterboxd/TMDB calls); TMDB responses are mocked and Letterboxd CSVs come from fixtures in `tests/fixtures/`.
