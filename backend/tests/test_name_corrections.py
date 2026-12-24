"""What the corrections review proposes for comics and manga filed under older rules (services/name_corrections.py):
only where the stored value is the one the older rules read. Invented names only."""

import json
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem
from app.services import name_corrections as nc
from app.services.corrections import KINDS
from tests.test_number_range import _clean, manga_library  # noqa: F401 (autouse fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _comic(db, library, name, **values):
    values = {"series_name": "Silver Fox", "number": None, "number_kind": "none", "format": "issue", "page_count": 20,
              "file_ext": ".cbz", "file_size": 1, "file_mtime": 0, "reading_direction": "rtl", **values}
    comic = Comic(library_id=library.id, path=f"{library.path}/Nmcorr/{len(name)}{name}", file_name=name, **values)
    db.add(comic)
    db.flush()
    return comic


def _found(db, kind, *comics):
    ids = {x.id for x in comics}
    found = {f.entity_id: f for f in KINDS[kind].propose(db) if f.entity_id in ids}
    for f in found.values():  # what the review asks of every provider
        comic = db.get(Comic, f.entity_id)
        assert f.entity == "comic" and set(f.old) == set(f.new) and f.old != f.new and f.reason
        assert all(getattr(comic, name) == value for name, value in f.old.items())
        assert json.loads(json.dumps(f.new)) == f.new
    return [found[x.id].new if x.id in found else None for x in comics]


def _apply(comic, new):
    for name in sorted(new):  # the order the review writes them in
        setattr(comic, name, new[name])


@pytest.mark.parametrize("name, stored, new", [
    ("Silver Fox c001-010.cbz", {"number": "1", "number_kind": "chapter"}, {"number_last": "10"}),
    ("Silver Fox v01-03.cbz", {"number": "1", "number_kind": "vol", "format": "manga", "page_count": 570},
     {"number_last": "3"}),
    ("Silver Fox Ch. 001.cbz", {"number": "1", "number_kind": "chapter", "format": "manga", "page_count": 120},
     {"format": "issue"}),
    ("Silver Fox Kapitel 12.cbz", {"series_name": "Silver Fox Kapitel", "number": "12", "number_kind": "issue"},
     {"number_kind": "chapter", "series_name": "Silver Fox"}),
    ("Silver Fox [2004].cbz", {}, {"year": 2004}),
    ("Silver Fox v02 [2004-11].cbz", {"number": "2", "number_kind": "vol", "format": "manga"}, {"year": 2004, "month": 11}),
    ("Silver Fox v02 (3-in-1 Edition).cbz", {"number": "2", "number_kind": "vol", "format": "manga", "page_count": 580},
     {"format": "omnibus"}),
    # nothing to correct
    ("Silver Fox v02 (2004).cbz", {"number": "2", "number_kind": "vol", "format": "manga", "year": 2004}, None),
    ("Silver Fox 012.cbz", {"number": "12", "number_kind": "issue"}, None),
    # the stored value came from somewhere else: a catalogue, the ComicInfo, a person
    ("Silver Fox [2004].cbz", {"year": 2006}, None),
    ("Silver Fox c001-010.cbz", {"number": "5", "number_kind": "chapter"}, None),
    ("Silver Fox 012.cbz", {}, None),
    ("Silver Fox Kapitel 12.cbz", {"series_name": "Moon Fox", "number": "12", "number_kind": "chapter"}, None)])
def test_what_the_file_name_says_now(libs, name, stored, new):  # noqa: F811
    with session_scope() as db:
        comic = _comic(db, manga_library(db, libs), name, **stored)
        assert _found(db, "file_names", comic) == [new]
        if new:
            _apply(comic, new)
            db.flush()
            assert _found(db, "file_names", comic) == [None]  # settled


def test_the_name_a_file_came_with_and_other_kinds(libs):  # noqa: F811
    with session_scope() as db:
        manga = manga_library(db, libs)
        dump = db.query(Library).filter_by(is_dump=True).one()
        renamed = _comic(db, manga, "Silver Fox Vol. 01.cbz", original_name="Silver Fox c001-010.cbz", number="1",
                         number_kind="chapter")
        waiting = _comic(db, dump, "Silver Fox c001-010.cbz", number="1", number_kind="chapter")
        magazine = _comic(db, dump, "Silver Fox c002-010.cbz", number="2", number_kind="chapter")
        gone = _comic(db, manga, "Silver Fox c003-010.cbz", number="3", number_kind="chapter", missing=True)
        monthly = Library(name="Nmcorr", path=str(libs / "Nmcorr"), kind="magazine", sort_order=9)
        db.add(monthly)
        db.flush()
        db.add_all([OrganizeItem(comic_id=waiting.id, library_id=manga.id),
                    OrganizeItem(comic_id=magazine.id, library_id=monthly.id)])
        db.flush()
        assert _found(db, "file_names", renamed, waiting, magazine, gone) == [{"number_last": "10"}] * 2 + [None] * 2
        db.rollback()


def test_a_comic_is_filed_by_its_length_as_before(libs):  # noqa: F811
    with session_scope() as db:
        comics = db.query(Library).filter_by(kind="comic", is_dump=False).first()
        kept = _comic(db, comics, "Silver Fox Chapter 1.cbz", number="1", number_kind="chapter", format="tpb",
                      page_count=140)
        assert _found(db, "file_names", kept) == [None]


def test_titles_that_repeat_the_number(libs):  # noqa: F811
    with session_scope() as db:
        manga = manga_library(db, libs)
        a = _comic(db, manga, "Silver Fox v04.cbz", number="4", title="Volume 4")
        b = _comic(db, manga, "Silver Fox v05.cbz", number="5", title="First Snow")
        d = _comic(db, manga, "Silver Fox.cbz", title="Volume 4")
        assert _found(db, "repeated_titles", a, b, d) == [{"title": None}, None, None]


def test_webtoons_filed_right_to_left(libs):  # noqa: F811
    with session_scope() as db:
        manga = manga_library(db, libs)
        strips = _comic(db, manga, "Tower Climber 001.cbz", page_width=800, page_height=8000)
        named = _comic(db, manga, "Tower Climber 002 [Webtoon].cbz")
        printed = _comic(db, manga, "Tower Climber 003.cbz", page_width=800, page_height=1200)
        unknown = _comic(db, manga, "Tower Climber 004.cbz")
        settled = _comic(db, manga, "Tower Climber 005.cbz", page_width=800, page_height=8000, file_direction="ltr")
        turned = {"file_direction": "ltr", "reading_direction": "ltr"}
        assert _found(db, "strips_direction", strips, named, printed, unknown, settled) == [turned, turned, None, None, None]


def test_every_text_is_translated():
    pl = (Path(__file__).parents[2] / "frontend/src/locales/pl.ts").read_text(encoding="utf-8")
    kinds = [KINDS[k] for k in ("file_names", "repeated_titles", "strips_direction")]
    texts = [nc.RANGE, nc.CHAPTER, nc.NUMBER, nc.DATE, nc.OMNIBUS, nc.TITLE, nc.STRIPS,
             *(k.label for k in kinds), *(k.hint for k in kinds)]
    assert [t for t in texts if f"  {json.dumps(t, ensure_ascii=False)}: " not in pl] == []
