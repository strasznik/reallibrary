"""Admin -> Tools: the numbers on a button are the numbers of what it does. "Forget missing files" names every missing
file, also when the panel lists only the newest, and stops when more are missing than its question said; "Convert to CBZ"
gets its count and size without the list, and "all of them" without a list of ids."""

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, event, select

from app import jobs
from app.api import admin
from app.db import get_engine, session_scope
from app.models import Comic, Library, Series


@pytest.fixture
def library(tmp_path):
    with session_scope() as db:
        lib = Library(name="Counted", path=str(tmp_path / "Counted"), kind="comic")
        db.add(lib)
        db.flush()
        lib_id = lib.id
    yield lib_id
    with session_scope() as db:
        db.execute(delete(Comic).where(Comic.library_id == lib_id))
        db.execute(delete(Series).where(Series.library_id == lib_id))
        db.execute(delete(Library).where(Library.id == lib_id))


def _files(library: int, n: int, ext: str = ".cbz", **values) -> list[int]:
    with session_scope() as db:
        rows = [Comic(path=f"/none/{library}/{ext[1:]}-{i}{ext}", library_id=library, file_name=f"File {i}{ext}", file_ext=ext,
                      file_size=10 + i, format="issue", series_name=f"Series {i}", **values) for i in range(n)]
        db.add_all(rows)
        db.flush()
        return [r.id for r in rows]


def _left(ids: list[int]) -> int:
    with session_scope() as db:
        return len(db.scalars(select(Comic.id).where(Comic.id.in_(ids))).all())


def test_every_missing_file_is_counted_and_only_some_are_listed(library, monkeypatch):
    with session_scope() as db:
        before = admin.list_missing(db, None)["total"]
    monkeypatch.setattr(admin, "MISSING_SHOWN", 3)
    _files(library, 5, missing=True)
    _files(library, 2, ".cbr")
    with session_scope() as db:
        out = admin.list_missing(db, None)
    assert out["total"] == before + 5 and len(out["items"]) == 3


def test_more_files_missing_than_the_question_said_are_not_forgotten(library):
    ids = _files(library, 3, missing=True)
    with session_scope() as db:
        seen = admin.list_missing(db, None)["total"]
    ids += _files(library, 1, ".cbr", missing=True)  # another file goes while the question stands there
    with session_scope() as db:
        with pytest.raises(HTTPException) as refused:
            admin.purge_missing(admin.ForgetIn(expected=seen), db, None)
        assert refused.value.status_code == 409 and str(seen + 1) in refused.value.detail
    assert _left(ids) == 4
    with session_scope() as db:
        assert admin.purge_missing(admin.ForgetIn(comic_ids=ids[:1]), db, None) == {"removed": 1}
        assert admin.purge_missing(admin.ForgetIn(expected=seen), db, None) == {"removed": seen}
    assert _left(ids) == 0


def test_the_files_to_convert_are_counted_like_the_list(library):
    with session_scope() as db:
        listed, before = admin.convertible(db, None), admin.convertible_count(db, None)
        assert (len(listed), sum(c["size"] for c in listed)) == (before["count"], before["size"])
    ids = _files(library, 3, ".cbr")
    _files(library, 2)
    _files(library, 1, ".cb7", missing=True)
    with session_scope() as db:
        now = admin.convertible_count(db, None)
        listed = {c["id"]: c for c in admin.convertible(db, None)}
    assert now == {"count": before["count"] + 3, "size": before["size"] + 33, "newest": max(listed)}
    assert set(ids) <= set(listed) and listed[ids[0]]["series_name"] == "Series 0"


def test_the_list_of_files_to_convert_reads_the_series_in_one_go(library):
    ids = _files(library, 12, ".cbr")
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids))):
            comic.series = Series(name=f"Own {comic.file_name}", key=f"own {comic.id}", library_id=library)
    asked = []

    def note(_conn, _cursor, statement, *_):
        asked.append(statement)

    event.listen(get_engine(), "before_cursor_execute", note)
    try:
        with session_scope() as db:
            names = {c["series_name"] for c in admin.convertible(db, None) if c["id"] in ids}
    finally:
        event.remove(get_engine(), "before_cursor_execute", note)
    assert len(names) == 12 and all(n.startswith("Own ") for n in names)
    assert len([q for q in asked if "FROM series" in q]) == 1


def test_all_files_are_converted_but_those_taken_out_and_those_added_since(library, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job, params, dedupe=True, **_kw: queued.append((job, params)) or 7)
    with session_scope() as db:
        others = [c["id"] for c in admin.convertible(db, None)]
    ids = _files(library, 4, ".cbr")
    with session_scope() as db:
        newest = admin.convertible_count(db, None)["newest"]
    _files(library, 1, ".cb7")  # it came after the page was loaded
    with session_scope() as db:
        body = admin.ConvertIn(every=True, without=[ids[1], *others], up_to=newest)
        assert admin.start_conversion(body, db, None) == {"job_id": 7}
        with pytest.raises(HTTPException) as nothing:
            admin.start_conversion(admin.ConvertIn(), db, None)
    assert queued == [("convert_cbz", {"comic_ids": [ids[0], ids[2], ids[3]]})]
    assert nothing.value.status_code == 400
