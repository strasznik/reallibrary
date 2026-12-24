"""What the corrections review proposes for magazine issues filed by an older reader (services/magazine_corrections.py):
only what the name they arrived with, or their folders, say. Invented names and publishers."""

import json
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import KIND_MAGAZINE, Comic, Library
from app.services import magazine_corrections as mc
from app.services.corrections import KINDS
from tests.test_magazines import _mag_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

SERIES = "Zz Review World"


def _comic(db, library, original, place=None, **values):
    """An issue as an older version filed it: ``original`` = the name it arrived with, ``place`` = its path in the library."""
    values = {"series_name": SERIES, "number": None, "year": None, "month": None, "special": False, "format": "issue",
              "file_ext": ".pdf", "file_size": 1, "file_mtime": 0, "page_count": 100, "meta_source": "filename", **values}
    path = Path(library.path) / (place or f"{values['series_name']}/{values['series_name']} {original}")
    comic = Comic(library_id=library.id, path=str(path), file_name=path.name, original_name=original, **values)
    db.add(comic)
    db.flush()
    return comic


def _found(db, comic):
    found = [f for f in KINDS["magazine_names"].propose(db) if f.entity_id == comic.id]
    for f in found:  # what the review asks of every provider
        assert f.entity == "comic" and set(f.old) == set(f.new) and f.old != f.new and f.reason and f.label
        assert all(getattr(comic, name) == value for name, value in f.old.items())
        assert json.loads(json.dumps(f.new)) == f.new
    assert len(found) < 2
    return found[0] if found else None


@pytest.mark.parametrize("original, stored, new, reason", [
    ("Zz Review World - Juillet-Août 2024.pdf", {"year": 2024}, {"number": "7-8", "month": 7}, mc.NUMBER),
    ("Zz Review World Issue 12 May 2019.pdf", {"number": "2019-05-12", "year": 2019, "month": 5}, {"number": "12"}, mc.NUMBER),
    ("Zz Review World Vol. 4 No. 2 (1985).pdf", {"number": "4", "year": 1985}, {"number": "2", "volume": 4}, mc.NUMBER),
    ("Zz Review World 45 (March 2013).pdf", {"number": "45", "year": 2019}, {"year": 2013, "month": 3}, mc.DATE),
    ("Zz Review World 45 - Trains of Yore.pdf", {"number": "45", "title": "Zz Review World 45 - Trains of Yore"},
     {"title": "Trains of Yore"}, mc.TOPIC),
    ("Zz Review World 45.pdf", {"number": "45", "title": "example.net"}, {"title": None}, mc.TITLE),
    ("Zz Review World 45.pdf", {"number": "45", "publisher_name": "Zz Review World"}, {"publisher_name": None}, mc.PUBLISHER),
    ("Zz Review World Special Edition - Trains 2019.pdf", {"number": "2019", "title": None},
     {"special": True, "number": None, "title": "Trains", "year": 2019}, mc.SPECIAL),
    # nothing to correct
    ("Zz Review World 007-008 (2024-07).pdf", {"number": "7-8", "year": 2024, "month": 7}, None, None),
    ("Zz Review World 7 2024.pdf", {"number": "07", "year": 2024}, None, None),  # one number, written another way
    ("Zz Review World 45.pdf", {"number": "45", "year": 2019, "title": "Bridges"}, None, None),  # no name denies it
    ("Zz Review World 45.pdf", {"number": "45", "publisher_name": "Zz Printing House"}, None, None),
    ("Other World 46.pdf", {"number": "45"}, None, None),  # another magazine's name: the place it has says 46 of nothing
])
def test_what_a_name_says(libs, original, stored, new, reason):  # noqa: F811
    with session_scope() as db:
        library = _mag_lib(db, libs)
        place = f"{SERIES}/{SERIES} 45.pdf" if original.startswith("Other") else None
        comic = _comic(db, library, original, place, **stored)
        fix = _found(db, comic)
        assert (fix and fix.new, fix and fix.reason) == (new, reason)
        assert fix is None or fix.sure
        db.rollback()


def test_what_the_user_or_an_ai_said(libs):  # noqa: F811
    with session_scope() as db:
        library = _mag_lib(db, libs)
        name = "Zz Review World 45 (March 2013) - Trains.pdf"
        locked = _comic(db, library, name, number="99", year=2019, locked_fields_json='["number", "year", "title"]')
        assert _found(db, locked).new == {"month": 3}
        locked.locked_fields_json = '["number", "year", "month", "title"]'
        db.flush()
        assert _found(db, locked) is None
        by_ai = _comic(db, library, name, f"{SERIES}/ai.pdf", number="45", year=2012, month=3, title="Trains", meta_source="ai:zz")
        fix = _found(db, by_ai)
        assert fix.new == {"year": 2013} and not fix.sure
        db.rollback()


def test_the_year_a_pdf_was_made_is_only_offered(libs):  # noqa: F811
    with session_scope() as db:
        library = _mag_lib(db, libs)
        made = _comic(db, library, "Zz Review World 45.pdf", number="45", year=2019, meta_source="pdf")
        fix = _found(db, made)
        assert (fix.new, fix.reason, fix.sure) == ({"year": None}, mc.MADE, False)
        both = _comic(db, library, "Zz Review World 46.pdf", number="45", year=2019, meta_source="pdf")
        assert _found(db, both).new == {"number": "46"}  # the certain one first
        folder = _comic(db, library, None, f"{SERIES}/2019/{SERIES} 47.pdf", number="47", year=2019, meta_source="pdf")
        assert _found(db, folder) is None
        db.rollback()


def test_the_magazine_only_in_the_users_own_tree(libs):  # noqa: F811
    with session_scope() as db:
        laid_out = _mag_lib(db, libs)
        place = "Zz Hobby/Zz Review World/2024/March.pdf"
        kept = _comic(db, laid_out, None, place, series_name="Zz Hobby", number="3", year=2024, month=3)
        assert _found(db, kept) is None
        tree = Library(name="Zz Tree", path=str(libs / "ZzReviewTree"), kind=KIND_MAGAZINE, mode="in_place", sort_order=9)
        db.add(tree)
        db.flush()
        filed = _comic(db, tree, None, place, series_name="Zz Hobby", publisher_name="Zz Hobby", year=2024)
        fix = _found(db, filed)
        assert fix.new == {"series_name": SERIES, "number": "3", "month": 3, "publisher_name": None}
        assert fix.reason == mc.SERIES and not fix.sure
        db.rollback()


def test_a_special_in_a_series_of_its_own_stays_one(libs):  # noqa: F811
    """Joining it to its magazine is the series page's offer."""
    with session_scope() as db:
        library = _mag_lib(db, libs)
        name = "Retro Gamer The Zz Book"
        alone = _comic(db, library, f"{name} (2019).pdf", f"{name}/{name} (2019).pdf", series_name=name, year=2019)
        assert _found(db, alone) is None
        db.rollback()
