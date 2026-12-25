"""0.56: highlights and notes imported from KOReader (sidecar, JSON, Markdown exports) and a Kindle's
"My Clippings.txt" (English and Polish devices, unknown header words by shape), matched to library books, stored
per user, searchable, exported as Markdown, and never doubled by a re-import."""

import hashlib
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import session_scope
from app.models import Highlight, Library
from app.services import highlight_parsers as hp
from app.services import highlights
from app.services.kosync import partial_md5
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

# --- fixtures as the devices write them ----------------------------------------------------------------------------

# KOReader 2024+ sidecar (book.sdr/metadata.epub.lua), as its dump() writes it: %q strings (a line break is "\" +
# newline), ["key"] = value, numbered tables; a bookmark sits in the same list without text
SIDECAR = r'''-- we can read Lua syntax here!
return {
    ["annotations"] = {
        [1] = {
            ["chapter"] = "Rozdział pierwszy",
            ["color"] = "yellow",
            ["datetime"] = "2024-03-02 21:15:07",
            ["drawer"] = "lighten",
            ["page"] = "/body/DocFragment[3]/body/p[4]/text().0",
            ["pageno"] = 12,
            ["pos0"] = "/body/DocFragment[3]/body/p[4]/text().0",
            ["pos1"] = "/body/DocFragment[3]/body/p[4]/text().57",
            ["text"] = "Zażółć gęślą jaźń — \"cytat\" z\
dwóch linii",
        },
        [2] = {
            ["chapter"] = "Rozdział drugi",
            ["datetime"] = "2024-03-03 08:01:00",
            ["note"] = "Moja notatka",
            ["page"] = "/body/DocFragment[5]/body/p[1]/text().0",
            ["pageno"] = 31,
            ["pos0"] = "/body/DocFragment[5]/body/p[1]/text().0",
            ["text"] = "Drugie zakreślenie",
        },
        [3] = {
            ["chapter"] = "Rozdział drugi",
            ["datetime"] = "2024-03-03 08:05:00",
            ["page"] = "/body/DocFragment[5]/body/p[9]/text().0",
            ["pageno"] = 33,
        },
    },
    ["cre_dom_version"] = 20240114,
    ["doc_pages"] = 220,
    ["doc_props"] = {
        ["authors"] = "Ann Author",
        ["language"] = "pl",
        ["title"] = "Sidecar Novel",
    },
    ["partial_md5_checksum"] = "%s",
    ["percent_finished"] = 0.25,
    ["summary"] = {
        ["status"] = "reading",
    },
}
'''

# KOReader before 2024: highlight = {[page] = {...}}, bookmarks with the note in "text"
OLD_SIDECAR = r'''return {
    ["bookmarks"] = {
        [1] = {
            ["datetime"] = "2022-05-01 10:00:00",
            ["highlighted"] = true,
            ["notes"] = "Old highlight text",
            ["page"] = "/body/DocFragment[2]/body/p[1]/text().0",
            ["text"] = "A note in the old format",
        },
        [2] = {
            ["datetime"] = "2022-05-01 10:05:00",
            ["highlighted"] = true,
            ["notes"] = "Second old one",
            ["page"] = "/body/DocFragment[2]/body/p[3]/text().0",
            ["text"] = "Page 7 Second old one @ 2022-05-01 10:05:00",
        },
    },
    ["doc_props"] = {
        ["authors"] = "Old Writer\nSecond Writer",
        ["title"] = "Old Format Book",
    },
    ["highlight"] = {
        [5] = {
            [1] = {
                ["chapter"] = "One",
                ["datetime"] = "2022-05-01 10:00:00",
                ["pos0"] = "/body/DocFragment[2]/body/p[1]/text().0",
                ["text"] = "Old highlight text",
            },
        },
        [7] = {
            [1] = {
                ["datetime"] = "2022-05-01 10:05:00",
                ["text"] = "Second old one",
            },
        },
    },
}
'''

KO_JSON = """{
    "author": "Ann Author",
    "entries": [
        {"chapter": "Chapter 1", "drawer": "lighten", "page": 4, "sort": "highlight", "text": "First JSON highlight", "time": 1709410507},
        {"chapter": "Chapter 2", "note": "a thought", "page": 9, "sort": "highlight", "text": "Second JSON highlight", "time": 1709410600},
        {"page": 11, "sort": "bookmark", "text": "", "time": 1709410700}
    ],
    "exported": {"datetime": "2024-03-04 10:00:00", "timestamp": 1709542800},
    "file": "/mnt/onboard/Books/Ann Author - Json Novel.epub",
    "number_of_pages": 120,
    "title": "Json Novel"
}"""

KO_MD = """# Markdown Novel
##### Ann Author

## Chapter 1
### Page 4 @ 02 March 2024 09:15:07 PM
*In the beginning there was a highlight.*

### Page 6 @ 02 March 2024 09:20:00 PM
*A second one
over two lines.*

---
My note on it.

## Chapter 2
### Page 20 @ 03 March 2024 08:00:00 AM
*Last one.*

[View in book](<file:///mnt/onboard/Books/Markdown Novel.epub?pos=/body/DocFragment[4]>)

##
_Generated at: 05 November 2026 10:00:00 AM_"""

CLIPPINGS_EN = """﻿The Hobbit (Tolkien, J.R.R.)
- Your Highlight on page 12 | Location 170-172 | Added on Monday, January 3, 2022 10:01:02 PM

In a lane behind the mill there lived a lamplighter.
==========
The Hobbit (Tolkien, J.R.R.)
- Your Note on page 12 | Location 172 | Added on Monday, January 3, 2022 10:01:30 PM

Famous first line
==========
The Hobbit (Tolkien, J.R.R.)
- Your Bookmark on page 20 | Location 300 | Added on Monday, January 3, 2022 10:05:00 PM


==========
Notes from Underground (Dostoevsky, Fyodor)
- Your Highlight at location 55-56 | Added on Tuesday, February 1, 2022 7:00:00 AM

I am a sick man.
==========
"""

CLIPPINGS_PL = """Wiedźmin: Ostatnie życzenie (Polish Edition) (Sapkowski, Andrzej)
- Twoje zakreślenie na stronie 7 | Pozycja 95-97 | Dodano: wtorek, 4 stycznia 2022 08:15:00

Rano nikt na rynku nie pamiętał, skąd przyszedł wędrowiec.
==========
Wiedźmin: Ostatnie życzenie (Polish Edition) (Sapkowski, Andrzej)
- Twoja notatka na stronie 7 | Pozycja 97 | Dodano: wtorek, 4 stycznia 2022 08:16:00

Początek sagi
==========
Wiedźmin: Ostatnie życzenie (Polish Edition) (Sapkowski, Andrzej)
- Twoja zakładka na stronie 9 | Pozycja 120 | Dodano: wtorek, 4 stycznia 2022 08:20:00


==========
"""

# words no rule knows: decided by shape (a range = location, a date part, an empty text = bookmark)
CLIPPINGS_UNKNOWN = """Some Book (Some Author)
- Xyz abc 14 | Qrs 200-203 | Mon 3 January 2022 10:00:00

Text of an unknown-language highlight.
==========
Some Book (Some Author)
- Xyz def 14 | Qrs 203 | Mon 3 January 2022 10:01:00

short note
==========
"""


# --- parsers -------------------------------------------------------------------------------------------------------

def test_sidecar_annotations():
    [book] = hp.parse("metadata.epub.lua", SIDECAR % ("a" * 32))
    assert book.title == "Sidecar Novel" and book.author == "Ann Author" and book.partial_md5 == "a" * 32
    assert len(book.entries) == 2  # the bookmark (no text) is left out
    first, second = book.entries
    assert first.text == 'Zażółć gęślą jaźń — "cytat" z\ndwóch linii'
    assert first.chapter == "Rozdział pierwszy" and first.page == "12"
    assert first.position == "/body/DocFragment[3]/body/p[4]/text().0"
    assert isinstance(first.created_at, datetime)
    assert second.note == "Moja notatka" and second.page == "31"


def test_old_sidecar_highlight_and_bookmarks():
    [book] = hp.parse("metadata.epub.lua", OLD_SIDECAR)
    assert book.title == "Old Format Book" and book.author == "Old Writer, Second Writer"
    texts = {e.text: e for e in book.entries}
    assert set(texts) == {"Old highlight text", "Second old one"}
    assert texts["Old highlight text"].note == "A note in the old format" and texts["Old highlight text"].page == "5"
    assert texts["Second old one"].note is None  # KOReader's own "Page 7 ... @ date" text is no note


def test_lua_reader_never_runs_code():
    for evil in ('return os.execute("touch /tmp/x")', "return { a = 1 + 2 }", 'return { ["a"] = io.open("x") }',
                 "return {", "print(1)"):
        with pytest.raises(hp.ParseError):
            hp.parse("metadata.epub.lua", evil)
    assert hp.read_lua(r'return { "a\65\u{263A}", [==[long ]] text]==], 0x10, -2.5e1, nil, true }') == \
        ["aA☺", "long ]] text", 16, -25.0, None, True]


def test_koreader_json_and_documents():
    [book] = hp.parse("Json Novel.json", KO_JSON)
    assert book.title == "Json Novel" and book.file_name == "Ann Author - Json Novel.epub"
    assert [e.text for e in book.entries] == ["First JSON highlight", "Second JSON highlight"]
    assert book.entries[1].note == "a thought" and book.entries[0].page == "4"
    assert book.entries[0].created_at == datetime(2024, 3, 2, 20, 15, 7)  # Unix time -> UTC
    many = hp.parse("all-books.json", '{"created_on": 1, "version": "x", "documents": [%s, %s]}' % (KO_JSON, KO_JSON))
    assert len(many) == 2


def test_koreader_markdown():
    [book] = hp.parse("Markdown Novel.md", KO_MD)
    assert book.title == "Markdown Novel" and book.author == "Ann Author"
    assert book.file_name == "Markdown Novel.epub"
    assert [e.text for e in book.entries] == ["In the beginning there was a highlight.", "A second one\nover two lines.",
                                              "Last one."]
    assert book.entries[1].note == "My note on it." and book.entries[1].chapter == "Chapter 1"
    assert book.entries[2].chapter == "Chapter 2" and book.entries[2].page == "20"
    assert book.entries[0].created_at is not None and book.entries[0].created_at.month == 3
    assert all("Generated at" not in (e.note or "") + e.text for e in book.entries)


def test_kindle_english():
    books = hp.parse("My Clippings.txt", CLIPPINGS_EN)
    hobbit = next(b for b in books if b.title == "The Hobbit")
    assert hobbit.author == "Tolkien, J.R.R." and hobbit.source == "kindle"
    assert len(hobbit.entries) == 1  # the note joins its highlight, the bookmark is skipped
    entry = hobbit.entries[0]
    assert entry.text == "In a lane behind the mill there lived a lamplighter."
    assert entry.note == "Famous first line" and entry.page == "12" and entry.location == "170-172"
    assert entry.created_at is not None and entry.created_at.day in (3, 4)  # 22:01 local -> UTC
    notes = next(b for b in books if b.title == "Notes from Underground")
    assert notes.entries[0].location == "55-56" and notes.entries[0].page is None


def test_kindle_polish():
    [book] = hp.parse("My Clippings.txt", CLIPPINGS_PL)
    assert book.title == "Wiedźmin: Ostatnie życzenie (Polish Edition)" and book.author == "Sapkowski, Andrzej"
    [entry] = book.entries
    assert entry.text.startswith("Rano nikt na rynku") and entry.note == "Początek sagi"
    assert entry.page == "7" and entry.location == "95-97"
    assert entry.created_at is not None and (entry.created_at.month, entry.created_at.year) == (1, 2022)


def test_kindle_unknown_words_by_shape():
    [book] = hp.parse("clippings.txt", CLIPPINGS_UNKNOWN)
    [entry] = book.entries
    assert entry.location == "200-203" and entry.page == "14" and entry.note == "short note"


def test_human_dates():
    assert hp.parse_human_date("Added on Monday, January 3, 2022 10:01:02 PM") is not None
    a = hp.parse_human_date("Dodano: poniedziałek, 3 stycznia 2022 22:01:02")
    b = hp.parse_human_date("Added on Monday, 3 January 2022 22:01:02")
    assert a == b == hp.parse_human_date("Added on Monday, January 3, 2022 10:01:02 PM")
    assert hp.parse_human_date("no date here") is None


def test_unknown_file_is_refused():
    with pytest.raises(hp.ParseError):
        hp.parse("notes.txt", "just some text\nwithout any structure")


# --- import, matching, listing --------------------------------------------------------------------------------------

def _books(db, libs):  # noqa: F811
    books = db.scalar(select(Library).where(Library.kind == "book"))
    if books is None:
        books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(books)
        db.flush()
    return books


def _epub(db, libs, title, author="Ann Author", file_name=None):  # noqa: F811
    books = _books(db, libs)
    path = Path(books.path) / author / title / f"{file_name or title}.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    bookfiles.make_epub(path, title, [author], chapters=3)
    return import_file(db, path)


def test_import_matches_dedupes_and_keeps_unmatched(libs):  # noqa: F811
    uid = _user("hl-reader", "reader-pass-0056")
    other = _user("hl-other", "reader-pass-0056")
    with session_scope() as db:
        side = _epub(db, libs, "Hash Matched", file_name="hash-file")
        by_file = _epub(db, libs, "Totally Other Title", file_name="Ann Author - Json Novel")
        hobbit = _epub(db, libs, "The Hobbit", author="J. R. R. Tolkien")
        witcher = _epub(db, libs, "Wiedźmin", author="Andrzej Sapkowski")
        db.commit()
        ids = {"side": side.id, "file": by_file.id, "hobbit": hobbit.id, "witcher": witcher.id}
        doc = partial_md5(side.path)

        r = highlights.import_text(db, uid, "metadata.epub.lua", SIDECAR % doc)
        assert r.matched_books[0]["comic_id"] == ids["side"] and r.added == 2  # by KOReader's document id
        r = highlights.import_text(db, uid, "x.json", KO_JSON)
        assert r.matched_books[0]["comic_id"] == ids["file"]  # by the file name on the device
        r = highlights.import_text(db, uid, "My Clippings.txt", CLIPPINGS_EN)
        assert {b["title"]: b["comic_id"] for b in r.matched_books} == {"The Hobbit": ids["hobbit"]}
        assert [b["title"] for b in r.unmatched_books] == ["Notes from Underground"]  # kept without a book
        r = highlights.import_text(db, uid, "My Clippings.txt", CLIPPINGS_PL)
        # "Wiedźmin: Ostatnie życzenie (Polish Edition)" -> "Wiedźmin" (edition and subtitle left out)
        assert r.matched_books[0]["comic_id"] == ids["witcher"]

        # again: nothing doubled
        r = highlights.import_text(db, uid, "My Clippings.txt", CLIPPINGS_EN)
        assert r.added == 0 and r.unchanged == 2
        r = highlights.import_text(db, uid, "metadata.epub.lua", (SIDECAR % doc).replace("Moja notatka", "Nowa notatka"))
        assert r.added == 0 and r.updated == 1
        assert db.scalar(select(Highlight.note).where(Highlight.user_id == uid, Highlight.text == "Drugie zakreślenie")) == "Nowa notatka"

        # the unmatched book arrives in the library: the next import attaches the kept highlight, still one row
        notes = _epub(db, libs, "Notes from Underground", author="Fyodor Dostoevsky")
        db.commit()
        r = highlights.import_text(db, uid, "My Clippings.txt", CLIPPINGS_EN)
        assert r.added == 0 and not r.unmatched_books
        rows = list(db.scalars(select(Highlight).where(Highlight.user_id == uid, Highlight.text == "I am a sick man.")))
        assert len(rows) == 1 and rows[0].comic_id == notes.id

        # per user: the other user sees none of it
        assert highlights.listing(db, other)["total"] == 0
        listed = highlights.listing(db, uid, comic_id=ids["side"])
        assert [h["text"][:6] for h in listed["items"]] == ["Zażółć", "Drugie"]  # in page order
        assert highlights.listing(db, uid, q="hobbit")["total"] == 1  # the book's title counts too
        assert highlights.listing(db, uid, q="sick")["items"][0]["comic_id"] == notes.id


def test_import_to_this_book_and_ambiguous_titles(libs):  # noqa: F811
    uid = _user("hl-page", "reader-pass-0056")
    with session_scope() as db:
        a = _epub(db, libs, "Twin Title", author="Writer One", file_name="twin-1")
        b = _epub(db, libs, "Twin Title", author="Writer Two", file_name="twin-2")
        target = _epub(db, libs, "Name On The Page", file_name="page-book")
        db.commit()
        clip = "Twin Title (Two, Writer)\n- Your Highlight on page 1 | Location 5-6 | Added on Monday, January 3, 2022 10:00:00 AM\n\nTwin text\n==========\n"
        r = highlights.import_text(db, uid, "My Clippings.txt", clip)
        assert r.matched_books[0]["comic_id"] == b.id  # the author tells the two apart
        clip_no_author = clip.replace(" (Two, Writer)", "")
        r = highlights.import_text(db, uid, "My Clippings.txt", clip_no_author.replace("Twin text", "Other twin"))
        assert r.unmatched_books and not r.matched_books  # two books, nothing to choose by: kept without a book
        # the book page's import: a single book that matches nothing goes to this one
        md = KO_MD.replace("# Markdown Novel", "# Something Else").replace("Markdown Novel.epub", "unknown.epub")
        r = highlights.import_text(db, uid, "x.md", md, comic_id=target.id)
        assert r.matched_books[0]["comic_id"] == target.id
        assert a.id != b.id


def test_highlights_api_search_export_delete(libs):  # noqa: F811
    from app.main import app

    _user("hl-api", "reader-pass-0056")
    _user("hl-api-2", "reader-pass-0056")
    with session_scope() as db:
        book = _epub(db, libs, "Markdown Novel", file_name="Markdown Novel")
        db.commit()
        book_id = book.id
    with TestClient(app) as client:
        _signed_in(client, "hl-api", "reader-pass-0056")
        assert client.post("/api/highlights/import", headers=H, json={"file_name": "a.txt", "text": "nothing"}).status_code == 400
        r = client.post("/api/highlights/import", headers=H, json={"file_name": "book.md", "text": KO_MD})
        assert r.status_code == 200 and r.json()["added"] == 3 and r.json()["matched"][0]["comic_id"] == book_id
        listed = client.get(f"/api/highlights?comic_id={book_id}").json()
        assert listed["total"] == 3
        assert client.get(f"/api/comics/{book_id}/send-info").json()["highlights"] == 3
        assert client.get("/api/highlights?q=beginning").json()["total"] == 1
        md = client.get(f"/api/highlights/export?comic_id={book_id}")
        assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
        assert md.text.startswith("# Markdown Novel\n*Ann Author*") and "> In the beginning there was a highlight." in md.text
        assert "**Note:** My note on it." in md.text and "page 6" in md.text
        hid = listed["items"][0]["id"]
        client.cookies.clear()
        _signed_in(client, "hl-api-2", "reader-pass-0056")
        assert client.delete(f"/api/highlights/{hid}", headers=H).status_code == 404  # not theirs
        assert client.get(f"/api/highlights?comic_id={book_id}").json()["total"] == 0
        client.cookies.clear()
        _signed_in(client, "hl-api", "reader-pass-0056")
        assert client.delete(f"/api/highlights/{hid}", headers=H).status_code == 200
        assert client.get(f"/api/highlights?comic_id={book_id}").json()["total"] == 2


def _clipping(kind: str, location, text: str) -> str:
    return (f"The Lighthouse (Ann Author)\n- Your {kind} | Location {location} | Added on Monday, January 3, 2022 "
            f"10:00:00 PM\n\n{text}\n==========\n")


@pytest.mark.parametrize("name, text, entries", [
    ("metadata.epub.lua", "return {annotations = {" + '{text = "a \\1 line", pageno = 3},' * 40_000 + "}}", 40_000),
    ("metadata.epub.lua", "return {annotations = {" + "".join(f'[{n}] = {{text = "a"}},' for n in range(2, 20_000))
     + "}}", 19_998),
    ("export.md", "# The Lighthouse\n### Page 1" + " " * 80_000 + "b\nA line", 1),
    ("My Clippings.txt", " \n" * 100_000 + _clipping("Highlight", "1-2", "A line"), 1),
    ("My Clippings.txt", "".join(_clipping("Highlight", f"{n}-{n + 2}", f"text {n}") for n in range(0, 9000, 3))
     + "".join(_clipping("Note", n, f"note {n}") for n in range(0, 9000, 3)), 3000),
])
def test_a_large_file_is_read_in_a_moment(name, text, entries):
    start = time.thread_time()
    books = hp.parse(name, text)
    assert time.thread_time() - start < 5  # generous, for a busy machine: the slow way took minutes
    assert [len(b.entries) for b in books] == [entries]


@pytest.mark.parametrize("name, text", [
    ("metadata.epub.lua", "return " + "{" * 5000),
    ("metadata.epub.lua", 'return {"\\xzz"}'),
    ("metadata.epub.lua", 'return {"\\u{ffffffff}"}'),
    ("metadata.epub.lua", "return {[{}] = 1}"),
    ("metadata.epub.lua", "return {stats = {title = 0x" + "f" * 6000 + "}}"),
    ("export.json", "[" * 100_000),
])
def test_a_damaged_file_is_refused_with_a_message(name, text):
    with pytest.raises(hp.ParseError):
        hp.parse(name, text)


def test_a_note_goes_to_the_last_highlight_that_holds_its_place():
    text = "".join((_clipping("Highlight", "10-20", "first"), _clipping("Highlight", "15-30", "second"),
                    _clipping("Highlight", "40-41", "third"), _clipping("Note", 12, "to the first"),
                    _clipping("Note", 18, "to the second"), _clipping("Note", 35, "to none"),
                    _clipping("Note", 41, "to the third"), _clipping("Note", 40, "the third has one"),
                    _clipping("Note", "9" * 5000, "nowhere")))
    [book] = hp.parse("My Clippings.txt", text)
    assert [(e.text, e.note) for e in book.entries] == [
        ("first", "to the first"), ("second", "to the second"), ("third", "to the third"), ("", "to none"),
        ("", "the third has one"), ("", "nowhere")]


def test_fingerprint_is_per_book_and_text():
    e = hp.Entry(text="Same words.")
    assert highlights.fingerprint(1, "x", e) != highlights.fingerprint(2, "x", e)
    assert highlights.fingerprint(1, "x", e) == highlights.fingerprint(1, "y", hp.Entry(text="same  WORDS"))
    assert highlights.fingerprint(None, "Title (Polish Edition)", e) == highlights.fingerprint(None, "Title", e)
    assert len(hashlib.sha1(b"").hexdigest()) == len(highlights.fingerprint(None, "t", e))
