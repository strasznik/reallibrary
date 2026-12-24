"""People are found by their names in any case, with or without accents (services/authors.py). Made-up names only."""

import json

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import authors, series_merge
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
