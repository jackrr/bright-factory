import zipfile
from pathlib import Path

import pytest

from recommend_a_movie.letterboxd.importer import (
    ExportMissingFilesError,
    ExportNotFoundError,
    extract_export,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def make_zip(path: Path, files: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)


def test_extract_export_missing_zip(tmp_path):
    with pytest.raises(ExportNotFoundError):
        extract_export(tmp_path / "does-not-exist.zip")


def test_extract_export_missing_expected_files(tmp_path):
    zip_path = tmp_path / "export.zip"
    make_zip(zip_path, {"watched.csv": "Date,Name,Year,Letterboxd URI\n"})

    with pytest.raises(ExportMissingFilesError) as exc_info:
        extract_export(zip_path, dest_dir=tmp_path / "out")

    assert "watchlist.csv" in exc_info.value.missing
    assert "likes/films.csv" in exc_info.value.missing


def test_extract_export_success(tmp_path):
    zip_path = tmp_path / "export.zip"
    make_zip(
        zip_path,
        {
            "watched.csv": "Date,Name,Year,Letterboxd URI\n2020-01-01,Parasite,2019,https://boxd.it/hTha\n",
            "watchlist.csv": "Date,Name,Year,Letterboxd URI\n",
            "ratings.csv": "Date,Name,Year,Letterboxd URI,Rating\n",
            "diary.csv": "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Tags,Watched Date\n",
            "likes/films.csv": "Date,Name,Year,Letterboxd URI\n",
        },
    )

    paths = extract_export(zip_path, dest_dir=tmp_path / "out")

    assert paths.watched.exists()
    assert "Parasite" in paths.watched.read_text()
    assert paths.likes.exists()


def test_extract_reference_zip_smoke():
    reference_zips = sorted(REPO_ROOT.glob("letterboxd-*.zip"))
    if not reference_zips:
        pytest.skip("no reference export zip checked into the repo")

    paths = extract_export(reference_zips[-1])

    assert paths.watched.exists()
    assert paths.likes.exists()
