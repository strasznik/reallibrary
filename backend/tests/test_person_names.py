"""People's names in books (services/person_names.py, books.people, book_authors): what is no person, which word is the
given name, two people written as one, degrees. Invented names and famous public ones only."""

import json

import pytest

from app.db import session_scope
from app.models import Author, AuthorAlias, Comic
from app.services import book_authors, data_lists, person_names
from app.services.authors import author_key
from app.services.books import people
from app.services.library import lock
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_authors_cycles import _author_of, _book


def _filed(db, libs, title: str, authors: list[str]):  # noqa: F811
    book = _book(db, libs, "Zznames", title, authors)
    book_authors.sync_all(db)
    return book


@pytest.fixture
def filed(libs):  # noqa: F811
    """Books filed by one test; they are gone after it."""
    books = []
    yield lambda db, title, authors: books.append(_filed(db, libs, title, authors)) or books[-1]
    with session_scope() as db:
        for book in books:
            db.delete(db.get(Comic, book.id))
        db.flush()
        book_authors.prune(db)


def test_the_name_lists_hold_what_their_text_says():
    given = data_lists.shipped("given_names")
    assert set(given["surnames"]) <= set(given["names"]) and set(given["words"]) <= set(given["names"])
    assert all(w == w.casefold() and " " not in w for w in given["names"])
    words = data_lists.shipped("author_words")
    assert not set(words["placeholders"]) & set(words["logins"])
    assert not {w for w in words["honorifics"] if w in ("king", "król", "könig")}  # common family names


@pytest.mark.parametrize("written,read", [
    # a family name with initials behind it
    ("Zornicki M.", "M. Zornicki"), ("Zornicki Adam V.", "Adam V. Zornicki"), ("Zornicki Adam V", "Adam V. Zornicki"),
    ("ZORNICKI ADAM V.", "Adam V. Zornicki"), ("Tolkien J.R.R.", "J.R.R. Tolkien"), ("Le Guin U. K.", "U. K. Le Guin"),
    # not every last letter is an initial of a given name
    ("Adam Z.", "Adam Z."), ("Adam Z", "Adam Z"), ("Zqbor S", "Zqbor S"), ("Malcolm X", "Malcolm X"),
    ("Adam Zornicki J.", "Adam Zornicki J."), ("H. G.", "H. G."), ("J.R.R. Tolkien", "J.R.R. Tolkien"),
    # three initials without dots; a name in capitals has a vowel or stands in a line of capitals
    ("JRR Zornicki", "JRR Zornicki"), ("Zornicki JRR", "Zornicki JRR"), ("JAN Zornicki", "Jan Zornicki"),
    ("ZORNICKI JAN", "Jan Zornicki"), ("JRR ZORNICKI", "Jrr Zornicki"), ("JQ Zornicki", "JQ Zornicki"),
    # the second word is the given name
    ("Zornicki Adam", "Adam Zornicki"), ("King Stephen", "Stephen King"), ("Zornicki Jan Maria", "Jan Maria Zornicki"),
    ("Зорницкий Иван", "Иван Зорницкий"), ("Nagy László", "László Nagy"),
    # as written: a given name that is a family name too, two given names, an honorific, nothing known
    ("Piers Anthony", "Piers Anthony"), ("Dylan Thomas", "Dylan Thomas"), ("Thomas Harris", "Thomas Harris"),
    ("Mother Teresa", "Mother Teresa"), ("Anna Maria", "Anna Maria"), ("Zornicki Zqbor", "Zornicki Zqbor"),
    ("Jordan B. Peterson", "Jordan B. Peterson"), ("Vincent van Gogh", "Vincent van Gogh"), ("Homer", "Homer"),
    ("Zornicki, Adam", "Adam Zornicki"), ("Adam, Zqbor", "Zqbor Adam"),  # the comma says it, whatever the list knows
    # degrees
    ("Daniel Zorn, M.D.", "Daniel Zorn"), ("Daniel Zorn PhD", "Daniel Zorn"), ("Zorn, Daniel, Ph.D.", "Daniel Zorn"),
    ("Daniel Zorn, Jr.", "Daniel Zorn Jr."), ("Jack Ma", "Jack Ma"), ("Rahman, Md", "Md Rahman"),
    ("Zorn, M.A.", "M.A. Zorn"),
    # what a mail program writes
    ("Adam Zornicki <adam@example.org>", "Adam Zornicki"), ("<ZQMARA>", "ZQMARA"),
])
def test_one_person_is_read_the_same_way(written, read):
    assert people([written]) == [read]


@pytest.mark.parametrize("name", [
    "Unknown author", "unknown", "Nieznany autor", "Autor desconocido", "неизвестный автор", "user", "Admin",
    "Windows User", "?", "x", "...", "someone@example.org", "www.example.org", "https://example.org/x",
    "Zqmatic PDF Converter", "N/A", "who?! he asked",
])
def test_what_names_nobody_is_no_author(name):
    assert people([name]) == []
    assert people([name, "Adam Zornicki"]) == ["Adam Zornicki"]


@pytest.mark.parametrize("name", ["Mystery", "Sun Tzu", "Homer", "ACME", "山田花子", "のの", "Bó", "Praca zbiorowa", "Various",
                                  "Anonymous", "Userowicz Zq", "Dr. Seuss", "Example.com", "Zqbor Q! Zornicki"])
def test_short_and_odd_names_stay(name):
    assert people([name]) == [name]


@pytest.mark.parametrize("name,parts", [
    ("Adam Zornicki Daniel Brandl", ["Adam Zornicki", "Daniel Brandl"]),
    ("Juan Carlos Maria Lopez", None),  # "Juan Carlos" is no whole name
    ("Maria Zornicka Brandl Zq", None), ("Zqbor Zornicki Qadam Brandl", None),
    ("Adam Zornicki Daniel", None), ("Adam Zornicki (Daniel Brandl)", None), ("Adam Zornicki 2 Daniel Brandl", None),
])
def test_two_people_written_as_one(name, parts):
    assert person_names.two_people(name) == (parts or [name])


def test_two_people_written_as_one_that_the_library_knows():
    known = {author_key("Zqbor Zornicki"), author_key("Qadam de Brandl")}
    assert person_names.two_people("Zqbor Zornicki Qadam de Brandl", known) == ["Zqbor Zornicki", "Qadam de Brandl"]
    assert person_names.two_people("Zqbor Zornicki Qadam de Brandl", {author_key("Zqbor Zornicki")}) \
        == ["Zqbor Zornicki Qadam de Brandl"]


def test_the_file_name_may_show_two_people_in_a_joined_name():
    joined = "Zqbor Zornicki Qadam Brandl"
    assert person_names.two_people_in_name(joined, "Qadam Brandl, Zqbor Zornicki - The Quiet Rooms") \
        == ["Zqbor Zornicki", "Qadam Brandl"]
    assert person_names.two_people_in_name(joined, "Zqbor Zornicki Qadam Brandl - The Quiet Rooms") == [joined]
    assert person_names.two_people_in_name(joined, "The Quiet Rooms") == [joined]


def test_the_users_own_field_keeps_his_order_and_everybody():
    assert people(["Zornicki Adam"], typed=True) == ["Zornicki Adam"]
    assert people(["Zornicki, Adam"], typed=True) == ["Adam Zornicki"]
    assert people(["Unknown author; user"], typed=True) == ["Unknown author", "user"]
    assert people(["Ann Zorn, MBA, Daniel Zorn, M.D."], typed=True) == ["Ann Zorn MBA", "Daniel Zorn M.D."]
    assert people(["Zorn, Daniel PhD"], typed=True) == ["Daniel Zorn PhD"]


@pytest.mark.parametrize("text,read", [
    ("Adam Zornicki", True), ("ADAM ZORNICKI", True), ("José Ortega y Gasset", True), ("J.K. Rowling", True),
    ("Miles O'Zorn", True), ("Quiet Rooms", True),  # it only looks at the shape
    ("The Quiet Rooms", False), ("Rooms of Glass", False), ("Homer", False), ("adam zornicki", False),
    ("Python 3", False), ("HTML Basics", False), ("Adam, Zornicki", False), ("Zeszyt ćwicz. Zq", False), ("", False),
])
def test_the_shape_of_one_person(text, read):
    assert person_names.one_person(text) is read


@pytest.mark.parametrize("text,read", [
    ("Adam Zornicki", ["Adam Zornicki"]), ("Zornicki, Adam", ["Adam Zornicki"]), ("de Zorn, Adam", ["Adam de Zorn"]),
    ("Adam Zornicki, Ann Brandl", ["Adam Zornicki", "Ann Brandl"]),
    ("Adam Zornicki, Ann Brandl i Zqbor Zq", ["Adam Zornicki", "Ann Brandl", "Zqbor Zq"]),
    ("Adam Zornicki & Ann Brandl", ["Adam Zornicki", "Ann Brandl"]), ("Zornicki, Adam & Brandl, Ann", ["Adam Zornicki", "Ann Brandl"]),
    ("José Ortega y Gasset", ["José Ortega y Gasset"]), ("Zornicki V_", ["Zornicki V."]),
    ("Adam Zornicki et al.", ["Adam Zornicki"]), ("Zornicki et al.", ["Zornicki"]),
    ("Adam Zornicki, M.D.", ["Adam Zornicki"]), ("Adam Zornicki, tłum. Ann Brandl", ["Adam Zornicki"]),
    ("The Quiet Rooms", None), ("Rooms, Halls and Gardens", None), ("Cooking and Baking", None), ("", None),
    ("Quiet Rooms, 2nd Edition", None), ("a, b, c", None),
])
def test_the_people_a_part_of_a_file_name_names(text, read):
    assert person_names.people_in(text) == read


def test_long_text_is_read_in_no_time():
    import time

    start = time.monotonic()
    for text in ("a " * 20000, "Zorn, " * 9000, "A & " * 9000, "Zorn " * 9000, "(" * 40000, "." * 40000, "Zorn. " * 9000):
        people([text[:512]])
        person_names.people_in(text)
        person_names.one_person(text)
        person_names.two_people(text, {"zorn"})
    assert time.monotonic() - start < 2


def test_the_first_spelling_seen_does_not_turn_every_later_book(filed):
    """A stored author filed family name first ("Zzornicki Adam") no longer turns a right name round; a name the user
    gave the author is the library's spelling, whatever the words say."""
    with session_scope() as db:
        first = filed(db, "Zzorder One", ["Adam Zzornicki"])
        author = _author_of(db, first)[0]
        author.name = "Zzornicki Adam"  # as an older version stored it
        assert book_authors.clean_names(db, ["Adam Zzornicki"]) == ["Adam Zzornicki"]
        assert book_authors.clean_names(db, ["Zzornicki Adam"]) == ["Adam Zzornicki"]
        book_authors.refresh_names(db, [author.id])
        assert author.name == "Adam Zzornicki"
        author.name, author.name_locked = "Zzornicki Adam", True
        assert book_authors.clean_names(db, ["Adam Zzornicki"]) == ["Zzornicki Adam"]
        # two words no list knows: the library's order stays the only evidence
        second = filed(db, "Zzorder Two", ["Zqbor Zzbrandl"])
        assert _author_of(db, second)[0].name == "Zqbor Zzbrandl"
        assert book_authors.clean_names(db, ["Zzbrandl Zqbor"]) == ["Zqbor Zzbrandl"]


def test_a_typed_order_stays_the_authors_name(filed):
    with session_scope() as db:
        book = filed(db, "Zztyped One", ["Zqbor Zztyped"])
        book_authors.set_by_owner(db, book, ["Zztyped Adam"])
        assert json.loads(book.creators_json)["author"] == ["Zztyped Adam"]
        assert _author_of(db, book)[0].name == "Zztyped Adam"


def test_the_people_the_library_knows(filed):
    with session_scope() as db:
        book = filed(db, "Zzknown One", ["Zqbor Zzknown"])
        key = author_key("Zqbor Zzknown")
        assert key in book_authors.KnownPeople(db)
        assert key not in book_authors.KnownPeople(db, but=book.id)  # a book is no evidence for itself
        assert "" not in book_authors.KnownPeople(db) and author_key("Qadam Zznobody") not in book_authors.KnownPeople(db)
        lock(book, "creators")
        author = _author_of(db, book)[0]
        author.name_locked = True
        db.flush()
        assert key in book_authors.KnownPeople(db, but=book.id)
        filed(db, "Zzknown Two", ["Qadam Zzbrandl"])
        third = filed(db, "Zzknown Three", ["Qadam Zzbrandl Zqbor Zzknown"])
        assert json.loads(third.creators_json)["author"] == ["Qadam Zzbrandl", "Zqbor Zzknown"]
        assert db.query(AuthorAlias).filter_by(key=author_key("Qadam Zzbrandl Zqbor Zzknown")).count() == 0
        assert db.query(Author).filter_by(name="Qadam Zzbrandl Zqbor Zzknown").count() == 0
