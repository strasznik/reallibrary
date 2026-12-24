"""What a scan costs: the walk holds a light row per known file (no item is loaded for a file that did not change), and
a batch of files that are gone is handled in one pass, not file by file. Made-up names only."""

import shutil
from contextlib import contextmanager

import pytest
from sqlalchemy import delete, event, func, select

from app.db import get_engine, session_scope
from app.models import ROLE_FORMAT, Comic, Library, Tag, TagSuggestion
from app.services import autotag, book_files, duplicates, scanner
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


@contextmanager
def loaded():
    """The comics whose rows are loaded meanwhile."""
    seen = []

    def on_load(comic, _context):
        seen.append(comic.id)

    event.listen(Comic, "load", on_load)
    try:
        yield seen
    finally:
        event.remove(Comic, "load", on_load)


def test_a_scan_loads_only_the_items_it_changes(shelf):  # noqa: F811
    s = shelf("Light walk", files=12)
    with loaded() as rows:
        assert s.scan()["seen"] == 12
    assert rows == []
    (s.root / "Pub" / "Lamplight (2001)" / "Lamplight 003 (2001).cbz").unlink()
    with loaded() as rows:
        assert s.scan()["missing"] == 1
    assert len(set(rows)) == 1


def test_files_gone_at_once_are_one_pass(shelf, monkeypatch):  # noqa: F811
    s = shelf("Light gone", kind="book", files=12)
    make_cbz(s.root / "Pub" / "lamplight_(2001)" / "Lamplight 001 (2001).cbz")  # another folder for the database too
    s.scan()
    folder = s.root / "Pub" / "Lamplight (2001)"
    gone = sorted(folder.iterdir())
    shutil.rmtree(folder)
    passes = []
    real = book_files.repair
    monkeypatch.setattr(book_files, "repair", lambda db, library: passes.append(1) or real(db, library))
    with session_scope() as db:
        stats = scanner.scan_paths(db, list(db.scalars(select(Library))), [*gone, folder])
    assert stats["missing"] == 12 == len(set(stats["ids"])) and len(passes) == 1
    with session_scope() as db:
        left = db.scalars(select(Comic.path).where(Comic.library_id == s.id, Comic.missing.is_(False))).all()
        assert left == [str(s.root / "Pub" / "lamplight_(2001)" / "Lamplight 001 (2001).cbz")]


@pytest.mark.parametrize("by_name", [True, False])
def test_the_other_format_takes_the_place_of_a_book_that_is_gone(shelf, by_name):  # noqa: F811
    s = shelf("Light books", kind="book", files=2)
    with session_scope() as db:
        book, other = db.scalars(select(Comic).where(Comic.library_id == s.id).order_by(Comic.path)).all()
        other.book_id, other.file_role = book.id, ROLE_FORMAT
        path, other_id = book.path, other.id
    from pathlib import Path

    Path(path).unlink()
    if by_name:
        with session_scope() as db:
            scanner.scan_paths(db, list(db.scalars(select(Library))), [Path(path)])
    else:
        s.scan()
    with session_scope() as db:
        assert db.get(Comic, other_id).book_id is None
        assert db.scalar(select(func.count(Comic.id)).where(Comic.library_id == s.id, Comic.missing)) == 1


@pytest.mark.parametrize("whole_library_pass", [duplicates.detect, autotag.suggest])
def test_a_pass_over_the_whole_library_leaves_the_long_texts(shelf, whole_library_pass):  # noqa: F811
    """The page lists are most of a row: every item's at once took gigabytes in a large library."""
    s = shelf("Light passes", files=4)
    with session_scope() as db:
        db.add(Tag(kind="tag", name="Lamplight"))
        comic = db.scalar(select(Comic).where(Comic.library_id == s.id))
        comic.title, comic.series_name = "Lamplight at sea", "Harbour"
    asked = []

    def on_execute(_conn, _cursor, statement, *_a):
        asked.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        with session_scope() as db:
            whole_library_pass(db)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
        with session_scope() as db:
            db.execute(delete(TagSuggestion).where(TagSuggestion.tag_name == "Lamplight"))
            db.execute(delete(Tag).where(Tag.name == "Lamplight"))
    # the copies found before and the files of one book are a handful of items
    whole = [q for q in asked if "duplicate_members" not in q and "comics.book_id = ?" not in q]
    assert any("comics.series_id" in q for q in whole) and not [q for q in whole if "pages_json" in q]
