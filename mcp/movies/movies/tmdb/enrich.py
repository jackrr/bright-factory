from dataclasses import dataclass, field

from movies.tmdb.client import TmdbClient

MAX_CAST_MEMBERS = 10


@dataclass
class TmdbMetadata:
    tmdb_id: int
    title: str | None = None
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    director: str | None = None
    cast: list[str] = field(default_factory=list)
    country: str | None = None
    runtime_minutes: int | None = None


def enrich_film(client: TmdbClient, title: str, year: int | None) -> TmdbMetadata | None:
    search_result = client.search_movie(title, year)
    if search_result is None:
        return None
    return fetch_metadata(client, search_result["id"])


def fetch_metadata(client: TmdbClient, tmdb_id: int) -> TmdbMetadata:
    details = client.get_movie_details(tmdb_id)
    credits = client.get_movie_credits(tmdb_id)

    genres = [g["name"] for g in details.get("genres", [])]

    countries = details.get("production_countries") or []
    country = countries[0]["name"] if countries else None

    director = next(
        (c["name"] for c in credits.get("crew", []) if c.get("job") == "Director"), None
    )
    cast = [c["name"] for c in credits.get("cast", [])[:MAX_CAST_MEMBERS]]

    return TmdbMetadata(
        tmdb_id=tmdb_id,
        title=details.get("title"),
        year=release_year(details),
        genres=genres,
        director=director,
        cast=cast,
        country=country,
        runtime_minutes=details.get("runtime"),
    )


def release_year(movie: dict) -> int | None:
    date = movie.get("release_date") or ""
    return int(date[:4]) if date[:4].isdigit() else None
