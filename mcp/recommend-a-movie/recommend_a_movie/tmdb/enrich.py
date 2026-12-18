from dataclasses import dataclass, field

from recommend_a_movie.tmdb.client import TmdbClient

MAX_CAST_MEMBERS = 10


@dataclass
class TmdbMetadata:
    tmdb_id: int
    genres: list[str] = field(default_factory=list)
    director: str | None = None
    cast: list[str] = field(default_factory=list)
    country: str | None = None
    runtime_minutes: int | None = None


def enrich_film(client: TmdbClient, title: str, year: int | None) -> TmdbMetadata | None:
    search_result = client.search_movie(title, year)
    if search_result is None:
        return None

    tmdb_id = search_result["id"]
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
        genres=genres,
        director=director,
        cast=cast,
        country=country,
        runtime_minutes=details.get("runtime"),
    )
