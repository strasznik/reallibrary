"""An ISBN in a book's file name ("... (9780000000118) (2024)") is the book's ISBN, not
part of its title or series; names stored by older versions are cleaned at startup (database only)."""

import json
import logging
import sys
from pathlib import Path

import pytest
from app.db import session_scope
from app.models import Comic, Series
from app.services import ai, ai_fill, isbn_names
from app.services.books import (
    find_isbn,
    normalize_isbn,
    parse_book_filename,
    strip_isbn,
)
from sqlalchemy import select
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

HARBOUR = "Harbourlights - Notes and Facts on over 1,000 Characters (9780000000118) (2024)"


@pytest.mark.parametrize("value, expected", [
    ("9780000000118", "9780000000118"),
    ("978-0-0000-0011-8", "9780000000118"),
    ("ISBN 978-0-0000-0011-8", "9780000000118"),
    ("urn:isbn:9780000000118", "9780000000118"),
    ("0-306-40615-2", "9780306406157"),  # 0.31: an ISBN-10 is stored as its ISBN-13
    ("000000006X", "9780000000064"),
    ("9780000000110", None),  # wrong check digit
    ("0306406153", None),
    ("2024", None),
    ("", None),
    (None, None),
])
def test_normalize_isbn_checks_the_check_digit(value, expected):
    assert normalize_isbn(value) == expected


def test_strip_isbn_takes_only_a_valid_isbn_out():
    assert strip_isbn(HARBOUR) == ("Harbourlights - Notes and Facts on over 1,000 Characters (2024)", "9780000000118")
    assert strip_isbn("Title [ISBN 978-0-0000-0011-8]") == ("Title", "9780000000118")
    assert strip_isbn("Title - 0306406152") == ("Title", "9780306406157")
    assert strip_isbn("Title - 0306406152", trailing=False) == ("Title - 0306406152", None)
    # numbers that are not an ISBN stay: a year, an issue, a wrong check digit, a short number
    for keep in ("Saga (2012)", "Title (12345678)", "Title (9780000000110)", "Batman 001", "Ogrodnik 3.0"):
        assert strip_isbn(keep) == (keep, None)


def test_parse_book_filename_returns_the_isbn_apart_from_the_title():
    parsed = parse_book_filename(HARBOUR)
    assert parsed["title"] == "Harbourlights - Notes and Facts on over 1,000 Characters"
    assert parsed["year"] == 2024 and parsed["isbn"] == "9780000000118"
    assert "9780000000118" not in json.dumps(parsed["title"])
    assert parse_book_filename("Bernacki Andrzej - Drewniany most")["isbn"] is None
    assert find_isbn("Title -- Author -- Publisher, 2020 -- 9780000000118 -- abc -- Anna's Archive") == "9780000000118"


def test_scan_stores_the_isbn_and_keeps_it_out_of_title_and_series(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = Path(books.path) / "Harbour" / f"{HARBOUR}.epub"
        bookfiles.make_epub(path, "", [], cover=False)  # no title in the file: the name decides
        comic = import_file(db, path)
        assert comic.isbn == "9780000000118"
        assert comic.title == "Harbourlights - Notes and Facts on over 1,000 Characters"
        assert "9780000000118" not in comic.series_name and "9780000000118" not in comic.series.name
        assert comic.year == 2024


def test_the_ai_gets_the_isbn_as_evidence_and_never_writes_it_into_a_title(libs, monkeypatch):  # noqa: F811
    seen = {}

    def fake_ask(settings, prompt, cover, *schema):  # 0.53: a book's question carries its own schema (book types)
        seen["prompt"] = prompt
        return {"title": "Stats and Facts (9780000000118)", "confidence": 0.9}

    monkeypatch.setattr(ai, "_ask", fake_ask)
    monkeypatch.setattr(ai, "_clean", lambda data: data)
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = Path(books.path) / "Harbour2" / f"{HARBOUR}.epub"
        bookfiles.make_epub(path, "", [], cover=False)
        comic = import_file(db, path)
        data = ai.suggest({"ai_send_cover": False}, comic)
        assert "9780000000118" in seen["prompt"]  # known_metadata.isbn and file_name_reading.isbn
        comic.title = ""
        ai_fill.apply_book(comic, data, "fake")
        assert comic.title == "Stats and Facts"


def test_startup_clean_up_strips_isbns_from_book_names_but_not_user_edits(libs, caplog):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        made = []
        for folder, name in (("Old1", HARBOUR), ("Old2", "Kept Name (9780000000118)"), ("Old3", "Plain (12345678)")):
            path = Path(books.path) / folder / f"{name}.epub"
            bookfiles.make_epub(path, "", [], cover=False)
            made.append(import_file(db, path))
        old, kept, plain = made
        # names as 0.29 stored them: the ISBN in the title and the series
        for comic in (old, kept):
            comic.title = comic.series_name = comic.series.name = Path(comic.file_name).stem.replace(" (2024)", "")
            comic.isbn = None
        kept.locked_fields_json = json.dumps(["title", "series_name"])
        kept.series.name_locked = True
        db.flush()
        with caplog.at_level(logging.INFO, logger="app.services.isbn_names"):
            assert isbn_names.clean_names(db) == 2  # the comic and its series
        assert old.title == old.series_name == old.series.name == "Harbourlights - Notes and Facts on over 1,000 Characters"
        assert old.isbn == "9780000000118"
        assert "9780000000118" not in old.series.key
        assert kept.title == "Kept Name (9780000000118)" and kept.series.name == "Kept Name (9780000000118)"
        assert plain.title == "Plain (12345678)"
        assert "ISBN 9780000000118 taken out" in caplog.text
        assert isbn_names.clean_names(db) == 0  # nothing left: a quick no-op on the next start
        assert db.scalar(select(Series.id).where(Series.name.like("%9780000000118%"),
                                                 Series.name_locked.is_(False))) is None
        assert db.get(Comic, kept.id).isbn is None  # a user-locked comic keeps its name; the ISBN is not guessed
