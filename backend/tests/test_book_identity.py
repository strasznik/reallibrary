"""Which book files are one book (services/book_identity.py): the edition, the volume, the title and the authors; how a
file that arrives alone finds the library's book (dump_books.match). Made-up names only; no file is read."""

import json

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.models import Base, Comic, Library, OrganizeItem, Series
from app.services import book_duplicates, book_identity, book_versions, dump_book_frames, dump_books, library
from app.services.books import file_ext
from app.services.filename_parser import series_key

ADAM, EWA = "Adam Zorvo", "Ewa Zorn"
# ISBN-13 with valid check digits: two neighbours, one far away
NEAR_A, NEAR_B, FAR = "9788324635160", "9788324635177", "9780131103627"


def book(name: str, title: str | None = None, author=ADAM, **cols) -> Comic:
    authors = [author] if isinstance(author, str) else list(author or [])
    values = {"path": "/x/" + name, "file_name": name, "file_ext": file_ext(name), "file_size": 1000, "format": "book",
              "file_role": "", "title": title, "series_name": title, "missing": False, "trashed": False,
              "creators_json": json.dumps({"author": authors} if authors else {}, ensure_ascii=False),
              "locked_fields_json": "[]"}
    return Comic(**(values | cols))


# --- the edition -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a, b, other", [
    # each format has an ISBN of its own: between two file types it says nothing
    (("Lampa.epub", {"isbn": NEAR_A}), ("Lampa.pdf", {"isbn": FAR}), False),
    (("Lampa.epub", {"isbn": NEAR_A, "year": 2014}), ("Lampa.pdf", {"isbn": FAR, "year": 2015}), False),
    # ... but the year does, unless the numbers are neighbours or the same
    (("Lampa.epub", {"isbn": NEAR_A, "year": 2021}), ("Lampa.pdf", {"isbn": FAR, "year": 2012}), True),
    (("Lampa.epub", {"isbn": NEAR_A, "year": 2021}), ("Lampa.pdf", {"isbn": NEAR_B, "year": 2012}), False),
    (("Lampa.epub", {"isbn": FAR, "year": 2021}), ("Lampa.pdf", {"isbn": FAR, "year": 2012}), False),
    # one file name of three words: the year of a MOBI or PDF is often the day it was made
    (("Lampa - Adam Zorvo.epub", {"year": 2009}), ("Lampa - Adam Zorvo.mobi", {"year": 2016}), False),
    (("Lampa.epub", {"year": 2009}), ("Lampa.mobi", {"year": 2016}), True),
    (("Lampa - Adam Zorvo.epub", {"year": 2009, "isbn": NEAR_A}), ("Lampa - Adam Zorvo.mobi",
                                                                  {"year": 2016, "isbn": FAR}), True),
    # one file type: two ISBNs are two editions, neighbours too; the very same ISBN beats the year
    (("Lampa.epub", {"isbn": NEAR_A}), ("Lampa (1).epub", {"isbn": NEAR_B}), True),
    (("Lampa.epub", {"isbn": FAR, "year": 2009}), ("Lampa (1).epub", {"isbn": FAR, "year": 2016}), False),
    (("Lampa.epub", {"year": 2009}), ("Lampa (1).epub", {"year": 2016}), True),
    # a label always
    (("Lampa.epub", {"isbn": FAR, "edition": "Second edition"}), ("Lampa.pdf", {"isbn": FAR, "edition": "Third edition"}),
     True),
    # its number counts, not how it is written
    (("Lampa.epub", {"edition": "Wydanie II"}), ("Lampa.pdf", {"edition": "Wydanie 2 poprawione"}), False),
    (("Lampa.epub", {"edition": "Wydanie II"}), ("Lampa.pdf", {"edition": "Wydanie III"}), True),
    # only one says it: another type may just leave it out, a second file of one type is the older edition
    (("Lampa.epub", {"edition": "Second edition"}), ("Lampa.pdf", {}), False),
    (("Lampa.epub", {"edition": "Second edition"}), ("Lampa (1).epub", {}), True),
    (("Lampa.epub", {"edition": "Wydanie II"}), ("Lampa (1).epub", {"edition": "Wydanie 1"}), True),
    (("Lampa.epub", {"edition": "Wydanie 1"}), ("Lampa (1).epub", {}), False),
    (("Lampa.epub", {"edition": "Wydanie II", "isbn": FAR}), ("Lampa (1).epub", {"isbn": FAR}), False),
])
def test_another_edition(a, b, other):
    x, y = book(a[0], "Lampa", **a[1]), book(b[0], "Lampa", **b[1])
    assert book_identity.other_edition(x, y) is other and book_identity.other_edition(y, x) is other


def test_of_two_editions_the_one_that_says_the_same_is_the_book():
    first, second = book("Lampa.epub", "Lampa", id=1, year=2014), book("Lampa (1).epub", "Lampa", id=2, year=2014,
                                                                       edition="Wydanie II")
    hits = [(first, first), (second, second)]
    for edition, wanted in (("Wydanie II", second), (None, first), ("Wydanie 1", first)):
        assert dump_books._nearest(book("Lampa.mobi", "Lampa", id=3, year=2014, edition=edition), hits) is wanted


def test_neighbouring_isbns():
    assert book_identity.neighbours(NEAR_A, NEAR_B) and book_identity.neighbours(FAR, FAR)
    assert not book_identity.neighbours(NEAR_A, FAR)
    assert not book_identity.neighbours(NEAR_A, None) and not book_identity.neighbours("8324635160", "8324635179")


# --- the volume ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, numbers, volume", [
    ("Example Saga tom 2.epub", (2,), 2),
    ("Example Saga Vol. 03.epub", (3,), 3),
    ("Example Saga Band 4.epub", (4,), 4),
    ("Example Saga tome 5.pdf", (5,), 5),
    ("Example Saga II.epub", (2,), 2),
    ("Example Saga III - Lampa.epub", (3,), 3),
    ("Karl Fox - Most (IV) - Adam Zorvo.mobi", (4,), 4),
    ("Example Saga Book Two.epub", (2,), 2),
    ("Example Saga. Część druga.epub", (2,), 2),
    ("Example Saga 03 - Lampa, część 1.epub", (1, 3), 1),
    ("Law of Gardens, wydanie II.pdf", (2,), None),  # an edition is no volume
    ("law-of-gardens-wydanie-ii-adam-zorvo-ebookpoint.pdf", (2,), None),
    ("example-saga-tom-ii-lampa.epub", (2,), 2),
    ("example_saga_vol_3.epub", (3,), 3),
    ("example-saga-tom-3-lampa.epub", (3,), 3),
    ("Law of Gardens 7.pdf", (7,), None),
    # numbers that are none
    ("Example Fox X.epub", (), None),
    ("Example King V.epub", (), None),
    ("The First Lamp.epub", (), None),
    ("My First Book of Gardens.epub", (1,), None),
    ("The Book I Love.epub", (1,), None),
    ("Mix and Match.epub", (), None),
    ("The Tank T-34.epub", (34,), None),
    ("Lampa 2019.epub", (), None),
])
def test_the_numbers_of_a_name(name, numbers, volume):
    info = dump_book_frames.name_info(name)
    assert (info.numbers, info.volume) == (numbers, volume)


@pytest.mark.parametrize("a, b, other", [
    # a set's ISBN in every volume
    (("Saga 01 - Lampa.pdf", "Lampa", {"number": "1", "isbn": FAR}), ("Saga 03 - Most.pdf", "Most",
                                                                     {"number": "3", "isbn": FAR}), True),
    # the cycle's name as the title of every volume
    (("Zorvo Saga 1.epub", "Zorvo Saga", {}), ("Zorvo Saga 2.epub", "Zorvo Saga", {}), True),
    (("Zorvo Saga II.epub", "Zorvo Saga", {}), ("Zorvo Saga.pdf", "Zorvo Saga", {}), True),
    (("Zorvo Saga Teil 1.epub", "Zorvo Saga", {}), ("Zorvo Saga Teil 2.pdf", "Zorvo Saga", {}), True),
    # a title with a number of its own
    (("Pokój 101.epub", "Pokój 101", {}), ("Pokój 101 - tom 2.epub", "Pokój 101", {"number": "2"}), True),
    # one book: its place in the cycle in one file, its part or nothing in the other
    (("Saga 03 - Lampa.epub", "Lampa", {"number": "3", "series_name": "Saga"}), ("Lampa.pdf", "Lampa", {}), False),
    (("Saga 03 - Lampa, część 1.epub", "Lampa", {"number": "3", "series_name": "Saga"}),
     ("Lampa, część 1.pdf", "Lampa", {"number": "1"}), False),
    (("Saga 03 - 101 lamp.epub", "101 lamp", {"number": "3", "series_name": "Saga"}), ("101 lamp.pdf", "101 lamp", {}),
     False),
    (("Lampa.epub", "Lampa", {"number": "2", "isbn": FAR}), ("skan 0001.pdf", "skan", {"isbn": FAR}), False),
    # the numbers count the files, not volumes
    (("skan 1.pdf", "Lampa", {}), ("skan 2.pdf", "Lampa", {}), False),
    (("Lampa.epub", "Lampa", {"number": "2"}), ("Lampa (1).epub", "Lampa", {"number": "2"}), False),
    (("Lampa 2012.pdf", "Lampa", {}), ("Lampa.epub", "Lampa", {}), False),
])
def test_another_volume(a, b, other):
    x, y = book(a[0], a[1], **a[2]), book(b[0], b[1], **b[2])
    assert book_identity.volumes_differ(x, y) is other and book_identity.volumes_differ(y, x) is other


# --- the title and the authors ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, title, author, whole", [
    # "Title - Author" may be read the other way round: an author is no title
    ("Winter Gardens - Ewa Zorn.epub", "Winter Gardens", EWA, {"winter gardens"}),
    ("Ewa Zorn - Winter Gardens.epub", "Winter Gardens", EWA, {"winter gardens"}),
    ("Winter Gardens.epub", "Ewa Zorn", EWA, {"winter gardens"}),
    # the name's title next to the file's own: only when it says the same
    ("Winter Gardens. A Diary.epub", "Winter Gardens", EWA, {"winter gardens", "winter gardens a diary"}),
    ("Night Lamps.epub", "Winter Gardens", EWA, {"winter gardens"}),
    # ... or when the name is made of fields
    ("Winter Gardens -- Ewa Zorn -- 1, 2020 -- Zorn Press -- 9781462921546 -- 68d748a53e246c38aa2bb1f0c2ddee11 -- "
     "Anna’s Archive.pdf", "untitled", EWA, {"winter gardens", "untitled"}),
])
def test_the_titles_of_a_file(name, title, author, whole):
    assert dump_books.titles_of_file(book(name, title, author))[1] == whole


def test_authors_meet_by_the_words_of_a_name():
    meet = book_identity.authors_meet
    assert meet(["adam zorvo"], ["ewa zorn", "adam zorvo"])
    assert meet(["adam zorvo ewa zorn"], ["ewa zorn"])  # two people in one field
    assert not meet(["adam zorvo"], ["ewa zorvo"]) and not meet(["zorvo"], ["adam zorvo"]) and not meet([], ["zorvo"])
    strangers = book_identity.strangers
    assert strangers(["adam zorvo"], ["ewa zorn"]) and not strangers(["a zorvo"], ["adam zorvo"])
    assert not strangers([], ["ewa zorn"])
    assert not strangers(["admin"], ["ewa zorn"], ("winter", "gardens", "ewa", "zorn"))  # the name both files have


def test_volumes_are_neither_versions_nor_duplicates():
    one, two = (book(f"Zorvo Saga {n}.epub", "Zorvo Saga", id=n, isbn=FAR, language="pl") for n in (1, 2))
    assert not book_versions.same_book(one, two) and not book_duplicates.same_isbn(one, two)
    copy = book("Zorvo Saga 1 (1).epub", "Zorvo Saga", id=3, isbn=FAR, language="pl")
    assert book_versions.same_book(one, copy) and book_duplicates.same_isbn(one, copy)


# --- a file that arrives alone ----------------------------------------------------------------------------------------

@pytest.fixture
def shelf():
    """A library of its own in memory: (put a book in it, match a Dump file with it)."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    books = Library(name="Books", path="/b", kind="book")
    dump = Library(name="Dump", path="/d", kind="comic", is_dump=True)
    db.add_all([books, dump])
    db.flush()
    dump_books.forget()

    def put(name: str, title: str | None = None, author=ADAM, **cols) -> Comic:
        comic = book(name, title, author, library_id=books.id, library=books, **(cols | {"path": f"/b/{name}"}))
        db.add(comic)
        db.flush()
        return comic

    def match(name: str, title: str | None = None, author=ADAM, edited=(), **cols):
        comic = book(name, title, author, library_id=dump.id, library=dump, **(cols | {"path": f"/d/{name}"}))
        db.add(comic)
        db.flush()
        item = OrganizeItem(comic_id=comic.id, library_id=books.id, title=title, number=comic.number, format="book",
                            status="proposed", edited_json=json.dumps(list(edited)))
        db.add(item)
        db.flush()
        found = dump_books.match(db, item, comic)
        db.delete(item)
        db.delete(comic)
        db.flush()
        return found and (found.book.id, found.how, found.joins)

    yield put, match
    db.close()
    dump_books.forget()


def test_every_format_of_a_book_leads_to_it(shelf):
    put, match = shelf
    main = put("Lampa.epub", "Lampa", isbn=NEAR_A, year=2014)
    put("Lampa.pdf", "Lampa. Powieść", isbn=FAR, year=2014, book_id=main.id, file_role="format")
    zipped = put("Lampa.zip", "Lampa dodatki", isbn="9780000000019", format="attachment", book_id=main.id,
                 file_role="attachment")
    assert match("x1.mobi", "Tytuł", isbn=FAR) == (main.id, "isbn", "format")
    assert match("x1.mobi", "Lampa. Powieść") == (main.id, "title", "format")
    assert match("x1.mobi", "Tytuł", isbn=zipped.isbn) is None  # an attachment stands for no book
    # an EPUB with another ISBN: another edition of the book's EPUB, though the PDF's title fits
    assert match("x1.epub", "Lampa. Powieść", isbn="9780000000026") is None


def test_an_isbn_is_no_proof_for_another_volume(shelf):
    put, match = shelf
    one = put("Zorvo Saga 01 - Lampa.epub", "Lampa", isbn=FAR, number="1", series_name="Zorvo Saga")
    assert match("Zorvo Saga 02 - Most.epub", "Most", isbn=FAR, number="2") is None
    assert match("Zorvo Saga 01 - Lampa.pdf", "Lampa", isbn=FAR, number="1") == (one.id, "isbn", "format")
    # a number that only the copyright page lists needs the title or the author
    listed = json.dumps([FAR])
    assert match("Ogrody.pdf", "Ogrody", EWA, isbn=NEAR_A, isbn_alternates=listed) is None
    assert match("Ogrody.pdf", "Ogrody", ADAM, isbn=NEAR_A, isbn_alternates=listed) is None
    assert match("Zorvo 01.pdf", "Lampa", EWA, isbn=NEAR_A, isbn_alternates=listed) == (one.id, "isbn", "format")


def test_volumes_with_one_title_stay_apart(shelf):
    put, match = shelf
    one = put("Karl Fox - Adam Zorvo.mobi", "Karl Fox", year=2011)
    assert match("Karl Fox - Most (IV) - Adam Zorvo.mobi", "Karl Fox", year=2011) is None
    assert match("Karl Fox II.epub", "Karl Fox", year=2011) is None
    assert match("Karl Fox.epub", "Karl Fox", year=2011) == (one.id, "title", "format")


def test_authors_written_as_one_name(shelf):
    put, match = shelf
    one = put("Lampa.epub", "Lampa", "Jan Kowal Ewa Zorn")
    assert match("x1.pdf", "Lampa", [EWA, "Jan Kowal"]) == (one.id, "title", "format")
    assert match("x1.pdf", "Lampa", "Ewa Most") is None


@pytest.mark.parametrize("a, b", [("Lamps in C", "Lamps in C++"), ("Lamps in C", "Lamps in C#"),
                                  ("Lamps in C++", "Lamps in C#")])
def test_the_signs_of_a_name_make_another_book(shelf, a, b):
    put, match = shelf
    one = put(f"{a}.epub", a, year=2014)
    assert match(f"{b}.pdf", b, year=2014) is None
    assert match(f"{a}.pdf", a, year=2014) == (one.id, "title", "format")


def test_two_books_by_one_author_named_title_and_author(shelf):
    put, match = shelf
    put("Winter Gardens - Ewa Zorn.mobi", "Winter Gardens", EWA)
    assert match("Night Lamps - Ewa Zorn.mobi", "Night Lamps", EWA) is None


# --- two cycles of one name -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cycle, held, new, joins", [
    # two books of one title by two people
    ("Sahara", [("Sahara.epub", "Sahara", ADAM, {})], ("Sahara (2).pdf", "Sahara", EWA, {}), False),
    ("Sahara", [("Sahara.epub", "Sahara", ADAM, {})], ("Sahara.pdf", "Sahara", "A. Zorvo", {}), True),
    ("Sahara", [("Sahara.epub", "Sahara", ADAM, {})], ("Sahara - Adam Zorvo.pdf", "Sahara", "admin", {}), True),
    ("Sahara", [("Sahara.epub", "Sahara", ADAM, {})], ("Sahara.pdf", "Sahara", None, {}), True),
    # a title so long is one book whatever its files say about the author
    ("A Garden Guide to Night Lamps", [("x.epub", "A Garden Guide to Night Lamps", ADAM, {})],
     ("y.pdf", "A Garden Guide to Night Lamps", EWA, {}), True),
    # a cycle: another author goes on with it, or both have a volume 1
    ("Lampy", [("a.epub", "Most", ADAM, {"number": "1"}), ("b.epub", "Dom", ADAM, {"number": "2"})],
     ("c.epub", "Las", EWA, {"number": "3"}), True),
    ("Lampy", [("a.epub", "Most", ADAM, {"number": "1"}), ("b.epub", "Dom", ADAM, {"number": "2"})],
     ("c.epub", "Las", EWA, {"number": "1"}), False),
    # many people write it
    ("Lampy", [("a.epub", "Most", ADAM, {"number": "1"}), ("b.epub", "Dom", "Jan Kowal", {"number": "2"})],
     ("c.epub", "Las", EWA, {"number": "1"}), True),
])
def test_two_cycles_of_one_name(cycle, held, new, joins):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        books = Library(name="Books", path="/b", kind="book")
        db.add(books)
        db.flush()
        run = Series(library_id=books.id, key=series_key(cycle), name=cycle)
        db.add(run)
        db.flush()

        def put(name, title, author, cols, **more):
            number = cols.get("number")
            comic = book(name, title, author, **({"series_name": cycle, "library_id": books.id, "library": books,
                                                  "number_value": float(number) if number else None} | cols | more))
            db.add(comic)
            db.flush()
            return comic

        for n, row in enumerate(held):
            put(*row, series_id=run.id, path=f"/b/{n}")
        comic = put(*new)
        assert (library._pick_run(db, comic, books, run.key) is run) is joins
        library.lock(comic, "series_name")  # the user typed the name of the series
        assert library._pick_run(db, comic, books, run.key) is run


# --- the formats of a book in a big folder ----------------------------------------------------------------------------

def test_only_the_files_that_may_be_the_book_are_loaded():
    """A proposal in a folder of many files reads their names, and loads the rows of the few that are alike."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    dump = Library(name="Dump", path="/d", kind="comic", is_dump=True)
    db.add(dump)
    db.flush()

    def put(path: str, title: str, author=ADAM, **cols) -> int:
        comic = book(path.rsplit("/", 1)[1], title, author, library_id=dump.id, **(cols | {"path": path}))
        db.add(comic)
        db.flush()
        db.add(OrganizeItem(comic_id=comic.id, title=title, format="book", status="proposed", edited_json="[]"))
        return comic.id

    for n in range(300):
        put(f"/d/New/Lampa i {'abcdefghijklmnopqrst'[n % 20]}{'uvwxyzabcdefghi'[n // 20]} noc.pdf", f"Noc {n}", EWA)
    mine = put("/d/New/Zimowe ogrody.epub", "Zimowe ogrody")
    same = put("/d/New/Zimowe ogrody - Adam Zorvo.pdf", "scan0001")  # its name and author
    stem = put("/d/New/zimowe OGRODY.mobi", "x")
    title = put("/d/Other/ZO final.pdf", "Zimowe ogrody")  # its title and author, elsewhere
    for path, cols in (("/d/New/Zimowe ogrody 2.pdf", {}), ("/d/New/deep/Zimowe ogrody.pdf", {}),
                       ("/d/News/Zimowe ogrody.pdf", {}), ("/d/New/Zimowe ogrody (1).pdf", {"trashed": True}),
                       ("/d/New/Zimowe ogrody_.pdf", {"language": "de", "language_source": "epub"})):
        put(path, "scan", None, **({"language": None} | cols))
    db.commit()
    db.expunge_all()
    comic = db.get(Comic, mine)
    comic.language, comic.language_source = "pl", "epub"
    loaded = []
    count = lambda target, _context: loaded.append(target.file_name)  # noqa: E731
    event.listen(Comic, "load", count)
    try:
        found = dump_books.format_siblings(db, comic)
    finally:
        event.remove(Comic, "load", count)
    assert {c.id for c, _ in found} == {same, stem, title}
    assert len(loaded) < 10
    db.close()
