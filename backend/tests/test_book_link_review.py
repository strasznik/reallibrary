"""The review lists about the links between books through the whole review (services/corrections.py): found, applied,
taken back, not offered again. Invented names, real rows, files on disk only for their sidecars."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.db import session_scope
from app.models import Comic, Correction, CorrectionRun, Series, SeriesMerge
from app.services import book_link_corrections as links
from app.services import corrections, dump_books, scanner
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

ADAM = "Zzlink Zorvo"


@pytest.fixture
def shelf(libs, monkeypatch):  # noqa: F811
    """Books on disk and in the database: (add one, the review's rows of a kind)."""
    monkeypatch.setattr(corrections, "PROVIDERS", ("book_link_corrections",))
    monkeypatch.setattr(corrections, "KINDS", {k: v for k, v in corrections.KINDS.items()
                                               if v.propose.__module__ == links.__name__})
    dump_books.forget()

    def clean():
        with session_scope() as db:
            db.execute(delete(Correction))
            db.execute(delete(CorrectionRun))
            for comic in db.scalars(select(Comic).where(Comic.file_name.like("Zzlink%")).order_by(Comic.id.desc())):
                db.delete(comic)
            db.flush()
            db.execute(delete(SeriesMerge).where(SeriesMerge.source_json.like("%Zzlink%")))
            db.execute(delete(Series).where(Series.name.like("Zzlink%")))

    clean()

    def add(name: str, title: str, *, of: int | None = None, series: str | None = None, key: str | None = None, **cols):
        with session_scope() as db:
            library = _books_lib(db, libs)
            path = bookfiles.make_epub(Path(library.path) / "Zzlink" / name, title, [ADAM], publisher="Zzlink Press",
                                       year=2020, language="en", chapters=1)
            comic = scanner.process_file(db, library, path, path.stat())
            comic.title, comic.series_name = title, series or title
            comic.creators_json, comic.number = json.dumps({"author": [ADAM]}), cols.pop("number", None)
            comic.number_value = float(comic.number) if comic.number else None
            for field, value in cols.items():
                setattr(comic, field, value)
            if of is not None:
                comic.book_id, comic.file_role, comic.series_id = of, "format", None
            else:
                row = db.scalar(select(Series).where(Series.key == (key or "")))
                if row is None:
                    row = Series(library_id=library.id, key=key or f"zzlink{path.stem.lower()}", name=comic.series_name)
                    db.add(row)
                    db.flush()
                comic.series_id = row.id
            db.flush()
            return comic.id

    yield add
    clean()
    dump_books.forget()


def _open(kind: str) -> list[int]:
    with session_scope() as db:
        return [r.id for r in db.scalars(select(Correction).where(Correction.kind == kind, Correction.status == "open"))
                if "Zzlink" in r.old_json + r.new_json + r.label]


def _state(ids) -> list[tuple]:
    with session_scope() as db:
        db.expire_all()
        return [(c.book_id, c.file_role, c.series_id, c.series_name, c.locked_fields_json, c.series and c.series.universe)
                for c in (db.get(Comic, i) for i in ids)]


@pytest.mark.parametrize("kind, books", [
    ("book_apart", [("Zzlink Lamp.epub", "Zzlink Lamp", {}),
                    ("Zzlink Lamp (2).epub", "Winter Gardens", {"of": 0, "original_name": "Winter Gardens.epub"})]),
    ("book_together", [("Zzlink Lamp.epub", "Zzlink Lamp", {}), ("Zzlink Lamp copy.epub", "Zzlink Lamp: a novel", {})]),
    ("cycle_together", [("Zzlink a.epub", "Zzlink One", {"series": "Zzlink Saga", "key": "zzlinksaga", "number": "1"}),
                        ("Zzlink b.epub", "Zzlink Two", {"series": "Zzlink Saga", "key": "zzlinksaga@2015", "number": "2"})]),
    ("series_universe", [("Zzlink c.epub", "Zzlink Three", {"series": "Star Trek: Zzlink"})]),
])
def test_found_applied_taken_back(shelf, kind, books):
    ids: list[int] = []
    for name, title, cols in books:
        of = cols.get("of")
        ids.append(shelf(name, title, **(cols | ({"of": ids[of]} if of is not None else {}))))
    before = _state(ids)
    assert corrections.scan()["failed"] == 0
    (cid,) = _open(kind)
    with session_scope() as db:
        assert db.get(Correction, cid).sure is False
        run = corrections.start_run(db, kind, by="tester")
        out = corrections.apply(db, run, [cid])
        assert out["done"] == 1, out
    assert _state(ids) != before
    corrections.scan()
    assert not _open(kind)
    with session_scope() as db:
        out = corrections.undo(db, run, corrections.to_undo(db, run))
        assert out["done"] == 1, out
    assert _state(ids) == before
    corrections.scan()
    assert not _open(kind)  # taken back: not offered again


def test_what_was_joined_on_one_list_is_not_taken_apart_on_the_other(shelf):
    """One volume of one cycle under two titles: only its place in the cycle says that it is one book."""
    cycle = {"series": "Zzlink Saga", "key": "zzlinksaga", "number": "1"}
    first = shelf("Zzlink a.epub", "Zzlink Harbour Stories", original_name="Zzlink Harbour Stories.epub", **cycle)
    second = shelf("Zzlink b.epub", "Winter Gardens", original_name="Winter Gardens.epub", **cycle)
    corrections.scan()
    (cid,) = _open("book_together")
    with session_scope() as db:
        run = corrections.start_run(db, "book_together", by="tester")
        assert corrections.apply(db, run, [cid])["done"] == 1
        assert {db.get(Comic, i).book_id for i in (first, second)} == {None, first} or \
            {db.get(Comic, i).book_id for i in (first, second)} == {None, second}
    corrections.scan()
    assert not _open("book_apart")
    with session_scope() as db:
        assert corrections.undo(db, run, corrections.to_undo(db, run))["done"] == 1
        for i in (first, second):  # the same link made another way is judged as every link
            row = db.get(Comic, i)
            row.book_id, row.file_role, row.series_id = (first, "format", None) if i == second else (None, "", row.series_id)
    corrections.scan()
    assert len(_open("book_apart")) == 1
