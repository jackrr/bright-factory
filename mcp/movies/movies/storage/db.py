import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS films (
    id               INTEGER PRIMARY KEY,
    letterboxd_uri   TEXT UNIQUE,
    title            TEXT NOT NULL,
    year             INTEGER,
    is_watched       INTEGER NOT NULL DEFAULT 0,
    is_watchlist     INTEGER NOT NULL DEFAULT 0,
    is_liked         INTEGER NOT NULL DEFAULT 0,
    user_rating      REAL,
    watched_date     TEXT,
    tmdb_id          INTEGER,
    genres           TEXT,
    director         TEXT,
    cast             TEXT,
    country          TEXT,
    runtime_minutes  INTEGER,
    last_refreshed_at TEXT
);
CREATE INDEX IF NOT EXISTS films_tmdb_id ON films (tmdb_id);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
