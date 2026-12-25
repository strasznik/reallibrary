"""People are found by their names in any case, with or without accents (services/authors.py). Made-up names only."""

import json

import pytest
from sqlalchemy import event, select

from app.db import get_engine, session_scope
from app.library_access import bind_user
from app.models import Comic, Library, LibraryGrant, Series, User
from app.services import authors, series_merge
from tests.query_threads import foreground
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

NAMES = ("Łukasz Żółć", "Adam Gołąb", "Zora O’Brzask", "Jörg Straße", "Æsa Bjørnsdottir", "Анна Йорк", "김하나",
         "C.J. [Zed] Quillfeather", "Lee* Fir")
FOUND = [
    ("Żółć", 0), ("żółć", 0), ("ŻÓŁĆ", 0), ("zolc", 0), ("ZOLC lukasz", 0), ("Zolc, Łukasz", 0),
    ("gołąb", 1), ("GOLAB", 1), ("O'Brzask", 2), ("obrzask", 2), ("zora", 2),
    ("strasse", 3), ("Straße", 3), ("jorg", 3), ("aesa", 4), ("æsa", 4), ("BJORNSDOTTIR", 4),
    ("анна", 5), ("ЙОРК", 5), ("김하나", 6), ("quillfeather", 7), ("zed", 7), ("fir", 8), ("lee*", 8),
]


@pytest.fixture
def people(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Zp People", path=str(libs / "Zp People"), kind="comic")
        db.add(lib)
        db.flush()
        ids = []
        for n, name in enumerate(NAMES):
            series = Series(library_id=lib.id, name=f"Zp Series {n}", key=f"zpseries{n}")
            db.add(series)
            db.flush()
            comic = Comic(library_id=lib.id, series_id=series.id, path=f"/zp/{n}.cbz", file_name=f"{n}.cbz", file_size=1,
                          file_mtime=1.0, file_ext=".cbz", format="issue",
                          creators_json=json.dumps({"writer": [name], "artist": ["Other Person"]}, ensure_ascii=False))
            db.add(comic)
            db.flush()
            ids.append(comic.id)
    yield ids
    with session_scope() as db:
        db.delete(db.scalar(select(Library).where(Library.name == "Zp People")))


@pytest.mark.parametrize(("typed", "who"), FOUND)
def test_found_however_it_is_typed(people, typed, who):
    with session_scope() as db:
        assert NAMES[who] in [hit["name"] for hit in authors.search(db, typed)]
        assert people[who] in authors.comic_ids_by_person(db, typed, authors.WRITER_ROLES)
        assert not {people[n] for n in range(len(NAMES)) if n != who} & set(
            authors.comic_ids_by_person(db, typed, authors.WRITER_ROLES))


@pytest.mark.parametrize("typed", ["zol", "zolcx", "Other", "*", "?", "[a-z]", "'", "", "zolc golab"])
def test_not_found(people, typed):
    with session_scope() as db:
        assert not set(people) & set(authors.comic_ids_by_person(db, typed, authors.WRITER_ROLES))


def test_the_page_of_a_person_and_the_series_to_merge(people):
    with session_scope() as db:
        assert [c.id for c, _ in authors.matching_comics(db, "zolc lukasz")] == [people[0]]
        first, second = (db.get(Comic, cid).series for cid in people[:2])
        found = series_merge.candidates(db, second, "ŻÓŁ")
        assert [(row["id"], row["author"]) for row in found if row.get("author")] == [(first.id, "Łukasz Żółć")]


def _asked(db, ask) -> list[str]:
    """How SQLite reads the names for a question about people: the plan of each statement on the creators."""
    seen = []

    def record(_conn, _cursor, statement, parameters, *_a):
        if "creators_json" in statement and "EXPLAIN" not in statement and foreground():
            seen.append((statement, parameters))

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        ask(db)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return [" / ".join(row[3] for row in db.connection().exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", parameters))
            for sql, parameters in seen]


@pytest.fixture
def limited(people):
    """A user who may see the library of these people only."""
    with session_scope() as db:
        user = User(username="zp-limited", password_hash="x", limited_libraries=True)
        db.add(user)
        db.flush()
        db.add(LibraryGrant(user_id=user.id, library_id=db.get(Comic, people[0]).library_id))
        uid = user.id
    yield uid
    with session_scope() as db:
        db.delete(db.get(User, uid))


def test_the_names_are_read_from_their_index_alone(people, limited):
    """The rows of a library carry the names of every page: reading them all for each search was a gigabyte in a large one."""
    for user in (None, limited):
        with session_scope() as db:
            if user:
                bind_user(db, db.get(User, user))
            for ask in (lambda db: authors.search(db, "zolc"), lambda db: authors.matching_comics(db, "Nobody Zolc"),
                        lambda db: authors.comic_ids_by_person(db, "zolc", authors.WRITER_ROLES)):
                assert _asked(db, ask) and all("COVERING INDEX ix_comics_people" in plan for plan in _asked(db, ask))


def test_a_change_shows_in_the_next_search(people, limited):
    """Whatever way it comes: nothing is kept between two searches."""
    def names(typed: str) -> list[tuple[str, int]]:
        found = []
        for user in (None, limited):
            with session_scope() as db:
                if user:
                    bind_user(db, db.get(User, user))
                found.append([(hit["name"], hit["count"]) for hit in authors.search(db, typed)])
                assert len(authors.matching_comics(db, typed)) == len(authors.comic_ids_by_person(
                    db, typed, authors.WRITER_ROLES)) == sum(count for _, count in found[-1])
        assert found[0] == found[1]
        return found[0]

    assert names("Lukasz Zolc") == [("Łukasz Żółć", 1)] and names("Quentin Ąęsop") == []
    with session_scope() as db:
        db.get(Comic, people[0]).creators_json = '{"writer": ["Quentin Ąęsop"]}'
    assert names("Lukasz Zolc") == [] and names("quentin aesop") == [("Quentin Ąęsop", 1)]
    with session_scope() as db:  # no event of the ORM tells of this one
        db.connection().exec_driver_sql("UPDATE comics SET creators_json = ? WHERE id IN (?, ?)",
                                        ('{"author": ["QUENTIN AESOP"]}', people[1], people[2]))
    assert names("quentin aesop") == [("QUENTIN AESOP", 3)]
    with session_scope() as db:
        db.get(Comic, people[1]).missing = True
        db.get(Comic, people[2]).book_id = people[0]
    assert names("quentin aesop") == [("Quentin Ąęsop", 1)]


def test_a_limited_user_finds_no_name_of_another_library(people, limited):
    with session_scope() as db:
        other = Library(name="Zp Other", path="/zp-other", kind="comic")
        db.add(other)
        db.flush()
        db.add(Comic(library_id=other.id, path="/zp-other/1.cbz", file_name="1.cbz", file_size=1, file_mtime=1.0, file_ext=".cbz",
                     format="issue", creators_json=json.dumps({"writer": ["Łukasz Żółć", "Hidden Zpperson"]}, ensure_ascii=False)))
        other_id = other.id
    try:
        with session_scope() as db:
            assert authors.search(db, "zpperson") == [{"name": "Hidden Zpperson", "count": 1}]
            assert authors.search(db, "zolc")[0]["count"] == 2
        with session_scope() as db:
            bind_user(db, db.get(User, limited))
            assert authors.search(db, "zolc")[0]["count"] == 1
            assert authors.search(db, "zpperson") == [] and authors.matching_comics(db, "Hidden Zpperson") == []
            assert authors.comic_ids_by_person(db, "Zpperson", authors.WRITER_ROLES) == []
    finally:
        with session_scope() as db:
            db.delete(db.get(Library, other_id))


def test_a_name_that_many_items_list_is_taken_apart_once(people, monkeypatch):
    read = []
    monkeypatch.setattr(authors, "name_words", lambda name, real=authors.name_words: read.append(name) or real(name))

    def found() -> tuple[int, int, int]:
        read.clear()
        with session_scope() as db:
            (hit,) = [h for h in authors.search(db, "other pers") if h["name"] == "Other Person"]
            drawn = set(authors.comic_ids_by_person(db, "person other", authors.ARTIST_ROLES))
        return hit["count"], len(drawn), len(read)

    count, drawn, before = found()
    with session_scope() as db:
        first = db.get(Comic, people[0])
        for n in range(20):
            db.add(Comic(library_id=first.library_id, series_id=first.series_id, path=f"/zp/more {n}.cbz", format="issue",
                         file_name=f"more {n}.cbz", file_size=1, file_mtime=1.0, file_ext=".cbz",
                         creators_json=first.creators_json))
    assert found() == (count + 20, drawn + 20, before)


def test_a_name_in_any_spelling_passes_the_first_look():
    """``holding`` may let a text pass that only looks so, but loses no name."""
    spellings = ("Żółć", "ŻÓŁĆ", "Z\u0307o\u0301łc\u0301", "O’Zorn", "O`Zorn", "Mac'Ta'amu", "Straße", "Æsa", "Ann \"Zip\" Zorn",
                 "A\\B Zorn", "JRR Zorn", "Ann-Marie Zorn [123]", "ﬁnn", "Анна Йорк", "김하나", "İpek")
    for name in spellings:
        text = json.dumps({"writer": ["Somebody Else", name]}, ensure_ascii=False)
        assert authors.holding(authors.name_words(name))(text), name
        assert all(authors.holding([word])(text) for word in authors.name_words(name))
    assert not authors.holding(["zorn"])('{"writer": ["Zor N"]}')
