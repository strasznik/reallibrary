"""The corrections of stored languages and of descriptions in the wrong one (services/language_corrections.py): only from
what the database and the full-text index keep. Every title, name and number is made up."""

import json
from itertools import count
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import FMT_ATTACHMENT, Comic, IsbnCache
from app.services import contents_text, fulltext
from app.services import language_corrections as lc
from app.services.corrections import KINDS, Fix
from tests.test_publisher_of_the_run import _library
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

PL_ISBN, EN_ISBN = "9788300000000", "9780000000000"
PL_TEXT = "To jest opowieść o małym mieście, które nie śpi, i o ludziach, którzy wiedzą, że już nie wrócą. "
EN_TEXT = "This is the story of a small town and of the people who know that they are not going back to it. "
_ids = count(1)


@pytest.fixture
def item(libs):  # noqa: F811
    """``make(kind of library, name, **columns)``: a file as an older version filed it. Everything goes at the end."""
    made: list[int] = []

    def make(kind: str, name: str, folder: str = "Zq Author", texts=(), **columns) -> int:
        with session_scope() as db:
            lib = _library(db, libs, kind)
            path = Path(lib.path) / folder / f"{next(_ids)}{Path(name).suffix}"
            comic = Comic(library_id=lib.id, path=str(path), file_name=path.name, original_name=name, file_size=1,
                          file_mtime=0, file_ext=path.suffix, page_count=9,
                          **{"format": "book" if kind == "book" else "issue", "title": Path(name).stem} | columns)
            db.add(comic)
            db.flush()
            made.append(comic.id)
            if texts:
                contents_text.keep(db, comic, list(texts))
            return comic.id

    yield make
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id.in_(made)).order_by(Comic.id.desc())):
            db.delete(comic)
    fulltext.forget(made)


def _index(comic_id: int, text: str) -> None:
    """The book's words as the full-text job keeps them: a first page that says nothing, then nine chapters."""
    target = fulltext.Target(comic_id, comic_id, "zq.epub", ".epub", "x")
    conn = fulltext.connect()
    with conn:
        fulltext._replace(conn, target, [(0, None, "Example Press 2011")] + [(i, None, text * 10) for i in range(1, 10)],
                          "ok")
    conn.close()


def _fixes(ids, key="language") -> dict[int, Fix]:
    with session_scope() as db:
        found = [f for f in KINDS[key].propose(db) if f.entity_id in ids]
        for f in found:  # what the review asks of every provider
            comic = db.get(Comic, f.entity_id)
            assert f.entity == "comic" and set(f.old) == set(f.new) and f.old != f.new and f.reason and f.label
            assert all(getattr(comic, name) == value for name, value in f.old.items())
        db.rollback()
    assert len({f.entity_id for f in found}) == len(found)
    return {f.entity_id: f for f in found}


@pytest.mark.parametrize("kind, name, stored, columns, new, reason, sure", [
    # a word of the title was taken for the language
    ("book", "Learn Japanese in 30 Days.pdf", ("ja", "filename"), {}, None, lc.TITLE_WORD, True),
    ("book", "Learn Japanese in 30 Days.pdf", ("ja", "filename"), {"isbn": EN_ISBN}, "en",
     "The ISBN is of a country with this language", True),
    ("book", "Kurs angielski dla kazdego.pdf", ("en", "filename"), {}, "pl", "The file name says the language", True),
    # nobody chose the "en" of the metadata
    ("book", "zq-noce.mobi", ("en", "mobi"), {"title": "Żółte noce"}, "pl", "The title is in this language", True),
    ("book", "zq-noce.mobi", ("en", "mobi"), {"title": "Noce", "publisher_name": "Egmont Polska"}, "pl",
     "The publisher prints in this language", True),
    # the assumed language
    ("comic", "Zqnight 01.cbz", ("en", "default"), {"isbn": PL_ISBN}, "pl",
     "The ISBN is of a country with this language", True),
    ("comic", "Zqnight 01.cbz", ("en", "default"), {"publisher_name": "Egmont Polska"}, "pl",
     "The publisher prints in this language", False),  # the publisher may be the translation's by mistake
    ("comic", "Zqnight 01 (PL).cbz", ("en", "ocr"), {}, "pl", "The file name says the language", True),
    ("comic", "Zqnight 01.cbz", ("en", "default"), {"texts": [PL_TEXT * 3]}, "pl",
     "The pages of the book are in this language", True),
])
def test_a_language_read_differently_today(item, kind, name, stored, columns, new, reason, sure):
    cid = item(kind, name, language=stored[0], language_source=stored[1], **columns)
    fix = _fixes([cid])[cid]
    assert (fix.old, fix.new) == ({"language": stored[0]}, {"language": new})
    assert (fix.reason, fix.sure) == (reason, sure)


def test_what_stays(item):
    en, pl = {"language": "en"}, {"language": "pl"}
    ids = [
        item("comic", "Zqnight 02.cbz", **en, language_source="ocr", publisher_name="Egmont Polska"),
        item("comic", "Zqnight 03.cbz", **en, language_source="publisher", publisher_name="Marvel"),
        item("comic", "Zqnight 04.cbz", **en, language_source="default"),
        item("comic", "Zqnight 05 (PL).cbz", **en, language_source="manual"),
        item("comic", "Zqnight 06 (PL).cbz", **en, language_source="ocr", locked_fields_json='["language"]'),
        item("comic", "Zqnight 07.cbz", **pl, language_source="filename"),  # filed under another name since
        item("comic", "Zqnight 08 (PL).cbz", **en, language_source="ocr", trashed=True),
        item("book", "Zq Example.epub", **en, language_source="epub", isbn=EN_ISBN),
        item("book", "Zq Example (PL).pdf", **en, language_source="ocr", format=FMT_ATTACHMENT),
        item("book", "Zq Example.pdf"),
    ]
    assert _fixes(ids) == {}


def test_the_text_of_a_book_and_its_formats(item):
    epub = item("book", "zq-one.epub", language="en", language_source="epub")
    mobi = item("book", "zq-one.mobi", language="en", language_source="mobi", book_id=epub)
    english = item("book", "zq-two.pdf", language="en", language_source="ocr", publisher_name="Egmont Polska")
    unsure = item("book", "zq-three.epub", language="fr", language_source="epub")
    _index(epub, PL_TEXT)
    _index(english, EN_TEXT)
    _index(unsure, "42 ")
    fixes = _fixes([epub, mobi, english, unsure])
    assert {cid: (f.new["language"], f.reason, f.sure) for cid, f in fixes.items()} == {
        epub: ("pl", "The book's text is in this language", True), mobi: ("pl", lc.OTHER, True)}


def test_a_catalogue_is_a_hint(item):
    isbn = "9783000000010"
    with session_scope() as db:
        db.add(IsbnCache(key=f"openlibrary:{isbn}", payload=json.dumps({"title": "Zq", "language": "de"})))
        db.add(IsbnCache(key=f"google:{EN_ISBN}", payload=json.dumps({"none": True})))
    try:
        read = item("book", "Zq Example.pdf", language="pl", language_source="ocr", isbn=isbn)
        title_word = item("book", "Zq Learn Japanese.pdf", language="ja", language_source="filename", isbn=isbn)
        # the ISBN was read from an advert: the record is another book's, unless the user typed it
        advert = item("book", "Quiet Rooms.pdf", language=None, language_source=None, isbn=isbn, isbn_source="pdf")
        typed = item("book", "Quiet Rooms.epub", language=None, language_source=None, isbn=isbn, isbn_source="manual")
        # their names say the stored one too: the next search would correct it back
        named = (item("comic", "Zqnight 01 (PL).cbz", language="pl", language_source="comicinfo", isbn=isbn),
                 item("book", "Zq Example (PL).epub", language="pl", language_source="epub", isbn=isbn),
                 item("book", "Zq Example.epub", folder="Polish", language="pl", language_source="epub", isbn=isbn))
        agreed = item("book", "Zq Example (GER).epub", language="pl", language_source="epub", isbn=isbn)
        fixes = _fixes([read, title_word, advert, typed, agreed, *named])
        assert {cid: (f.new["language"], f.reason, f.sure) for cid, f in fixes.items()} == {
            read: ("de", lc.CATALOGUE, False), agreed: ("de", lc.CATALOGUE, False),
            title_word: ("de", lc.CATALOGUE, True), typed: ("de", lc.CATALOGUE, True)}
    finally:
        with session_scope() as db:
            for key in (f"openlibrary:{isbn}", f"google:{EN_ISBN}"):
                db.delete(db.get(IsbnCache, key))


def test_written_with_its_source_and_undone(item):
    cid = item("book", "zq-noce.mobi", language="en", language_source="mobi", title="Żółte noce")
    fix = _fixes([cid])[cid]
    with session_scope() as db:
        kept = json.loads(json.dumps(KINDS["language"].apply(db, fix)))
        assert (db.get(Comic, cid).language, db.get(Comic, cid).language_source) == ("pl", "title")
    assert _fixes([cid]) == {}
    with session_scope() as db:
        KINDS["language"].undo(db, Fix(**{**fix.__dict__, "kept": kept}))
        assert (db.get(Comic, cid).language, db.get(Comic, cid).language_source) == ("en", "mobi")


def test_descriptions_in_another_language(item):
    text = {"language": "pl", "language_source": "ocr", "meta_source": "ai:test", "summary": EN_TEXT}
    wrong = item("comic", "Zqnight 11.cbz", **text)
    ids = [wrong,
           item("comic", "Zqnight 12.cbz", **text | {"summary": PL_TEXT}),
           item("comic", "Zqnight 13.cbz", **text | {"meta_source": "comicvine"}),
           item("comic", "Zqnight 14.cbz", **text | {"language_source": "default"}),  # not known
           item("comic", "Zqnight 15.cbz", **text | {"language": "nl"}),  # written in the app's language
           item("book", "Zq Example.epub", **text, isbn_meta_json='{"fields": {"summary": "openlibrary"}}'),
           item("comic", "Zqnight 16.cbz", **text, locked_fields_json='["summary"]')]
    assert _fixes(ids, "description_language") == {}  # descriptions are in the app's language
    with session_scope() as db:
        settings_store.set_setting(db, "description_language_mode", "publication")
    try:
        fixes = _fixes(ids, "description_language")
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "description_language_mode", "app")
    assert list(fixes) == [wrong]
    assert (fixes[wrong].old, fixes[wrong].new, fixes[wrong].sure) == ({"summary": EN_TEXT}, {"summary": None}, False)
