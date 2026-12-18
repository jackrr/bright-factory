from pathlib import Path

from recommend_a_movie.letterboxd.importer import ExportPaths
from recommend_a_movie.letterboxd.parse import parse_export

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_paths() -> ExportPaths:
    return ExportPaths(
        watched=FIXTURES / "watched.csv",
        watchlist=FIXTURES / "watchlist.csv",
        ratings=FIXTURES / "ratings.csv",
        diary=FIXTURES / "diary.csv",
        likes=FIXTURES / "likes" / "films.csv",
    )


def test_watched_and_liked_and_rated_film():
    films = parse_export(fixture_paths())

    parasite = films["https://boxd.it/hTha"]
    assert parasite.title == "Parasite"
    assert parasite.year == 2019
    assert parasite.is_watched is True
    assert parasite.is_watchlist is False
    assert parasite.is_liked is True
    assert parasite.user_rating == 4.5
    assert parasite.watched_date == "2020-08-08"


def test_watchlist_only_film():
    films = parse_export(fixture_paths())

    hereditary = films["https://boxd.it/hNVe"]
    assert hereditary.is_watched is False
    assert hereditary.is_watchlist is True
    assert hereditary.is_liked is False
    assert hereditary.user_rating is None


def test_ratings_csv_fills_in_rating_when_no_diary_entry():
    films = parse_export(fixture_paths())

    menu = films["https://boxd.it/lScm"]
    assert menu.is_watched is True
    assert menu.user_rating == 4


def test_missing_rating_defaults_to_none():
    films = parse_export(fixture_paths())

    joker = films["https://boxd.it/h4cS"]
    assert joker.is_watched is True
    assert joker.user_rating is None


def test_all_films_present():
    films = parse_export(fixture_paths())
    assert len(films) == 6
