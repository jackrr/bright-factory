import pytest

from movies.storage.db import connect
from movies.storage.repository import (
    Film,
    count_films,
    find_by_tmdb_id,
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
        letterboxd_uri="https://boxd.it/abc",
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
    upsert_film(conn, make_film(letterboxd_uri="a", is_watched=True, is_watchlist=False))
    upsert_film(conn, make_film(letterboxd_uri="b", is_watched=False, is_watchlist=True))

    watched = search_films(conn, is_watched=True)
    assert [f.letterboxd_uri for f in watched] == ["a"]

    watchlist = search_films(conn, is_watchlist=True)
    assert [f.letterboxd_uri for f in watchlist] == ["b"]


def test_search_by_liked(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", is_liked=True))
    upsert_film(conn, make_film(letterboxd_uri="b", is_liked=False))

    liked = search_films(conn, is_liked=True)
    assert [f.letterboxd_uri for f in liked] == ["a"]

    not_liked = search_films(conn, is_liked=False)
    assert [f.letterboxd_uri for f in not_liked] == ["b"]


def test_search_by_rating_range(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", user_rating=2.0))
    upsert_film(conn, make_film(letterboxd_uri="b", user_rating=4.0))
    upsert_film(conn, make_film(letterboxd_uri="c", user_rating=5.0))

    results = search_films(conn, min_rating=3.0, max_rating=4.5)
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_by_year_range(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", year=1990))
    upsert_film(conn, make_film(letterboxd_uri="b", year=2005))
    upsert_film(conn, make_film(letterboxd_uri="c", year=2020))

    results = search_films(conn, min_year=2000, max_year=2010)
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_by_director(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", director="Bong Joon-ho"))
    upsert_film(conn, make_film(letterboxd_uri="b", director="Greta Gerwig"))

    results = search_films(conn, director="Gerwig")
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_by_cast_member(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", cast=["Song Kang-ho", "Choi Woo-shik"]))
    upsert_film(conn, make_film(letterboxd_uri="b", cast=["Saoirse Ronan"]))

    results = search_films(conn, cast_member="Ronan")
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_by_country(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", country="South Korea"))
    upsert_film(conn, make_film(letterboxd_uri="b", country="United States"))

    results = search_films(conn, country="United States")
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_by_runtime_range(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", runtime_minutes=90))
    upsert_film(conn, make_film(letterboxd_uri="b", runtime_minutes=150))

    results = search_films(conn, min_runtime=100, max_runtime=180)
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_by_genre(conn):
    upsert_film(conn, make_film(letterboxd_uri="a", genres=["Comedy"]))
    upsert_film(conn, make_film(letterboxd_uri="b", genres=["Horror", "Thriller"]))

    results = search_films(conn, genre="Horror")
    assert [f.letterboxd_uri for f in results] == ["b"]


def test_search_with_no_filters_returns_all(conn):
    upsert_film(conn, make_film(letterboxd_uri="a"))
    upsert_film(conn, make_film(letterboxd_uri="b"))

    assert len(search_films(conn)) == 2


def test_upsert_without_letterboxd_uri_inserts_each_film(conn):
    first = upsert_film(conn, make_film(letterboxd_uri=None, tmdb_id=1))
    second = upsert_film(conn, make_film(letterboxd_uri=None, tmdb_id=2))

    assert first.id != second.id
    assert count_films(conn) == 2


def test_upsert_by_id_updates_in_place(conn):
    film = upsert_film(conn, make_film(letterboxd_uri=None, tmdb_id=1))
    film.is_watchlist = True
    upsert_film(conn, film)

    assert count_films(conn) == 1
    assert find_by_tmdb_id(conn, 1).is_watchlist is True


def test_find_by_tmdb_id_missing(conn):
    assert find_by_tmdb_id(conn, 404) is None
