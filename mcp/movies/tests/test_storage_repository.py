import pytest

from movies.storage.db import connect
from movies.storage.repository import (
    Film,
    count_films,
    find_film,
    search_films,
    upsert_film,
)


@pytest.fixture
def conn():
    connection = connect(":memory:")
    yield connection
    connection.close()


def make_film(**overrides) -> Film:
    defaults = dict(
        tmdb_id=1,
        title="Parasite",
        year=2019,
        is_watched=True,
        is_watchlist=False,
        is_liked=True,
        user_rating=4.5,
        director="Bong Joon-ho",
        cast=["Song Kang-ho"],
        genres=["Thriller", "Drama"],
        country="South Korea",
        runtime_minutes=132,
    )
    defaults.update(overrides)
    return Film(**defaults)


def test_upsert_inserts_new_film(conn):
    upsert_film(conn, make_film())
    assert count_films(conn) == 1

    [film] = search_films(conn)
    assert film.title == "Parasite"
    assert film.genres == ["Thriller", "Drama"]
    assert film.cast == ["Song Kang-ho"]
    assert film.is_liked is True


def test_upsert_updates_existing_film(conn):
    upsert_film(conn, make_film())
    upsert_film(conn, make_film(user_rating=5.0, is_watchlist=True))

    assert count_films(conn) == 1
    [film] = search_films(conn)
    assert film.user_rating == 5.0
    assert film.is_watchlist is True


def test_search_by_watched_and_watchlist(conn):
    upsert_film(conn, make_film(tmdb_id=1, is_watched=True, is_watchlist=False))
    upsert_film(conn, make_film(tmdb_id=2, is_watched=False, is_watchlist=True))

    watched = search_films(conn, is_watched=True)
    assert [f.tmdb_id for f in watched] == [1]

    watchlist = search_films(conn, is_watchlist=True)
    assert [f.tmdb_id for f in watchlist] == [2]


def test_search_by_liked(conn):
    upsert_film(conn, make_film(tmdb_id=1, is_liked=True))
    upsert_film(conn, make_film(tmdb_id=2, is_liked=False))

    liked = search_films(conn, is_liked=True)
    assert [f.tmdb_id for f in liked] == [1]

    not_liked = search_films(conn, is_liked=False)
    assert [f.tmdb_id for f in not_liked] == [2]


def test_search_by_rating_range(conn):
    upsert_film(conn, make_film(tmdb_id=1, user_rating=2.0))
    upsert_film(conn, make_film(tmdb_id=2, user_rating=4.0))
    upsert_film(conn, make_film(tmdb_id=3, user_rating=5.0))

    results = search_films(conn, min_rating=3.0, max_rating=4.5)
    assert [f.tmdb_id for f in results] == [2]


def test_search_by_year_range(conn):
    upsert_film(conn, make_film(tmdb_id=1, year=1990))
    upsert_film(conn, make_film(tmdb_id=2, year=2005))
    upsert_film(conn, make_film(tmdb_id=3, year=2020))

    results = search_films(conn, min_year=2000, max_year=2010)
    assert [f.tmdb_id for f in results] == [2]


def test_search_by_director(conn):
    upsert_film(conn, make_film(tmdb_id=1, director="Bong Joon-ho"))
    upsert_film(conn, make_film(tmdb_id=2, director="Greta Gerwig"))

    results = search_films(conn, director="Gerwig")
    assert [f.tmdb_id for f in results] == [2]


def test_search_by_cast_member(conn):
    upsert_film(conn, make_film(tmdb_id=1, cast=["Song Kang-ho", "Choi Woo-shik"]))
    upsert_film(conn, make_film(tmdb_id=2, cast=["Saoirse Ronan"]))

    results = search_films(conn, cast_member="Ronan")
    assert [f.tmdb_id for f in results] == [2]


def test_search_by_country(conn):
    upsert_film(conn, make_film(tmdb_id=1, country="South Korea"))
    upsert_film(conn, make_film(tmdb_id=2, country="United States"))

    results = search_films(conn, country="United States")
    assert [f.tmdb_id for f in results] == [2]


def test_search_by_runtime_range(conn):
    upsert_film(conn, make_film(tmdb_id=1, runtime_minutes=90))
    upsert_film(conn, make_film(tmdb_id=2, runtime_minutes=150))

    results = search_films(conn, min_runtime=100, max_runtime=180)
    assert [f.tmdb_id for f in results] == [2]


def test_search_by_genre(conn):
    upsert_film(conn, make_film(tmdb_id=1, genres=["Comedy"]))
    upsert_film(conn, make_film(tmdb_id=2, genres=["Horror", "Thriller"]))

    results = search_films(conn, genre="Horror")
    assert [f.tmdb_id for f in results] == [2]


def test_search_with_no_filters_returns_all(conn):
    upsert_film(conn, make_film(tmdb_id=1))
    upsert_film(conn, make_film(tmdb_id=2))

    assert len(search_films(conn)) == 2


def test_find_film(conn):
    upsert_film(conn, make_film(tmdb_id=1, is_watchlist=True))

    assert find_film(conn, 1).is_watchlist is True
    assert find_film(conn, 404) is None
