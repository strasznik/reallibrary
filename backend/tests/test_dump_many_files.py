"""What the Dump asks again for every file, asked once: the index of the library's books follows the changed rows, one
proposal asks once whether the library changed, a frame's edit groups the frame once."""

import json
import random
from datetime import timedelta

import pytest
from sqlalchemy import inspect, select

from app.db import session_scope
from app.models import FMT_ATTACHMENT, KIND_BOOK, KIND_COMIC, Comic, Library, OrganizeItem, utcnow
from app.services import dump_books, organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def books(tmp_path):
    """Two libraries of books of their own, away from the other modules' ones, switched off when the test ends."""
    dump_books.forget()
    with session_scope() as db:
        rows = [Library(name=f"Zz many {tmp_path.name} {n}", path=str(tmp_path / str(n)), kind=KIND_BOOK) for n in (1, 2)]
        db.add_all(rows)
        db.flush()
        ids = [r.id for r in rows]
    yield ids
    dump_books.forget()
    with session_scope() as db:
        for library_id in ids:
            db.delete(db.get(Library, library_id))


def _book(library_id: int, n: int, tmp_path, **values) -> Comic:
    name = f"Zz Quiet Harbour {n} - Ann Writer.epub"
    return Comic(library_id=library_id, path=str(tmp_path / f"{library_id}-{n}.epub"), file_name=name, file_ext=".epub",
                 file_size=n, file_mtime=1.0, original_mtime=1.0, quick_hash=f"zz-many-{n}", title=f"Zz Quiet Harbour {n}",
                 series_name="Zz Quiet Harbour", format="book", isbn=f"97800000{n:05}", **values)


def _tables(files: dump_books._Files) -> tuple:
    return tuple({k: v for k, v in table.items() if v} for table in (files.isbn, files.title, files.name))


def _read_whole(db, library_id: int) -> tuple:
    out = dump_books._Files(())
    for cid, values in dump_books._rows(db, library_id):
        out.put(cid, values)
    return _tables(out)


@pytest.mark.parametrize("seed", range(4))
def test_the_index_that_follows_changes_equals_one_read_anew(books, tmp_path, seed):
    rnd = random.Random(seed)
    first, second = books
    with session_scope() as db:
        db.add_all(_book(first, n, tmp_path) for n in range(1, 13))
    for step in range(30):
        with session_scope() as db:
            rows = list(db.scalars(select(Comic).where(Comic.library_id.in_(books)).order_by(Comic.id)))
            comic = rnd.choice(rows)
            match rnd.randrange(8):
                case 0 | 1:
                    db.add(_book(first, 100 + step, tmp_path))
                case 2:
                    comic.title = rnd.choice(["Zz Quiet Harbour 1", "Zz Long Night", None])
                case 3:
                    comic.isbn_alternates = rnd.choice([None, '["9780000000001"]', "not a list"])
                case 4:
                    comic.trashed = not comic.trashed
                case 5:
                    comic.format = FMT_ATTACHMENT if comic.format == "book" else "book"
                case 6:
                    comic.library_id = second if comic.library_id == first else first
                case 7:
                    comic.file_name, comic.original_name = f"Zz Other Name {step}.epub", comic.file_name
                    if rnd.random() < 0.3 and len(rows) > 3:
                        db.delete(rnd.choice(rows))
        with session_scope() as db:
            for library_id in books:
                assert _tables(dump_books._index(db, library_id)) == _read_whole(db, library_id), (step, library_id)


def test_one_changed_book_does_not_read_the_whole_library(books, tmp_path, monkeypatch):
    first, _ = books
    with session_scope() as db:
        db.add_all(_book(first, n, tmp_path, updated_at=utcnow() - timedelta(days=n)) for n in range(1, 41))
        db.flush()
        dump_books._index(db, first)
    read = []
    rows = dump_books._rows
    monkeypatch.setattr(dump_books, "_rows", lambda *a, **kw: (read.append(r[0]) or r for r in rows(*a, **kw)))
    with session_scope() as db:
        db.add(_book(first, 41, tmp_path))
    with session_scope() as db:
        files = dump_books._index(db, first)
        assert len(files.title) == 41 and len(read) == 2  # the new one, and the newest one known before
        dump_books._index(db, first)
        assert len(read) == 2
    # an hour after the last full read a change reads everything, whatever the stamps say
    files.read_at -= dump_books.ALL_ROWS_EVERY + 1
    with session_scope() as db:
        db.get(Comic, files.title[dump_books._folded("Zz Quiet Harbour 7")][0]).title = "Zz Another"
    with session_scope() as db:
        assert dump_books._folded("Zz Another") in dump_books._index(db, first).title and len(read) == 2 + 41


def test_inside_one_proposal_the_library_is_asked_once(books, tmp_path):
    first, _ = books
    with session_scope() as db:
        with dump_books.library_at_rest(db):
            before = dump_books._fingerprint(db, first)
            db.add(_book(first, 1, tmp_path))
            db.flush()
            assert dump_books._fingerprint(db, first) == before
            with session_scope() as other:  # another session asks for itself
                assert dump_books._fingerprint(other, first)[0] == 0
        assert dump_books._fingerprint(db, first)[0] == 1  # and the next proposal asks again


@pytest.mark.parametrize("fmt", ["tpb", "issue"])
def test_an_edit_that_goes_to_the_whole_frame_groups_it_once(libs, monkeypatch, fmt):  # noqa: F811
    name = "Zz Many Omega" if fmt == "tpb" else "Zz Many Delta"
    with session_scope() as db:
        ids = []
        for n in range(1, 13):
            comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {n:03} ({2014 + n // 7}).cbz"))
            item = organizer.propose(db, comic)
            organizer.update_item(db, item, {"format": fmt}, propagate=False)
            ids.append(item.id)
    calls = []
    grouping = organizer.dump_group_keys
    monkeypatch.setattr(organizer, "dump_group_keys", lambda *a, **kw: calls.append(1) or grouping(*a, **kw))
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, ids[0]), {"publisher": "Zz House"})
    assert len(calls) <= 4  # the frame, the edited card (its run and its folder), the eleven that follow
    monkeypatch.undo()
    for changes in ({}, {"series": f"{name} Again", "publisher": "Zz Other House"}):
        with session_scope() as db:
            if changes:
                organizer.update_item(db, db.get(OrganizeItem, ids[0]), changes)
        with session_scope() as db:
            items = [db.get(OrganizeItem, i) for i in ids]
            shown = [(i.publisher, i.series, i.dest_path) for i in items]
            assert {s[:2] for s in shown} == {(changes.get("publisher", "Zz House"), changes.get("series", name))}
            for item in items:  # the folder every card shows is the one a look of its own gives
                organizer.refresh_destination(db, item)
            assert [(i.publisher, i.series, i.dest_path) for i in items] == shown
            assert all("publisher" not in json.loads(i.edited_json) for i in items[1:])


def test_the_pages_of_the_other_files_are_not_read(libs):  # noqa: F811
    with session_scope() as db:
        for n in (1, 2, 3):
            organizer.propose(db, import_file(db, make_cbz(libs / "Dump" / f"Zz Many Pages {n:03} (2016).cbz")))
        first = db.scalar(select(Comic).where(Comic.file_name == "Zz Many Pages 001 (2016).cbz")).id
    with session_scope() as db:
        comic = db.get(Comic, first)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == first))
        others = [c for _, c in organizer._dump_siblings(db, comic, {item.series_key})]
        assert len(others) == 2
        assert all("pages_json" in inspect(c).unloaded for c in others)
        assert all(json.loads(c.pages_json) for c in others)  # there when somebody asks
        assert db.get(Library, comic.library_id).kind == KIND_COMIC
