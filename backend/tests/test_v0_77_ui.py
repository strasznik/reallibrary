"""0.77 UI pass: the small backend bits behind the frontend changes. A book's edition is edited in
the book editor and on the Dump card (``PATCH /comics/{id}`` ``edition``, locked like every other field: no automatic
path fills it again), the Dump card and comic tiles carry it / the cover month, and the scan's result names the files
still being copied. Made-up titles only."""

import os
import re
import time

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Library, User
from app.services import ai_fill, scanner
from app.services.library import locked_fields
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_53_book_types import books  # noqa: F401 (fixture: three made-up books)


def test_editor_sets_and_locks_the_edition(books, monkeypatch):  # noqa: F811
    from app.api.comics import ComicEdit, _edit_comic

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    monkeypatch.setattr(jobs, "link_book_authors", lambda *a, **kw: None)
    with session_scope() as db:
        user = db.scalar(select(User))
        out = _edit_comic(books[0], ComicEdit(edition="  II  "), db, user, [])
        assert out["edition"] == "II" and "edition" in out["locked_fields"]
        out = _edit_comic(books[1], ComicEdit(edition=""), db, user, [])  # "no edition" is the owner's choice too
        assert out["edition"] is None and "edition" in out["locked_fields"]
        out = _edit_comic(books[2], ComicEdit(edition="x" * 80), db, user, [])
        assert out["edition"] == "x" * 64  # the column's size


def test_a_locked_edition_is_never_filled_again(books, monkeypatch):  # noqa: F811
    from app.api.comics import ComicEdit, _edit_comic

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    monkeypatch.setattr(jobs, "link_book_authors", lambda *a, **kw: None)
    with session_scope() as db:
        user = db.scalar(select(User))
        _edit_comic(books[0], ComicEdit(edition=""), db, user, [])
        comic = db.get(Comic, books[0])
        assert "edition" in locked_fields(comic)
        # the AI's title carries an edition: without the lock it would fill the empty field
        ai_fill.apply_book(comic, {"confidence": 0.9, "title": "Zorvex Kernel Hacking. Wydanie III"}, "test")
        assert comic.edition is None
        # an unlocked book takes it
        other = db.get(Comic, books[1])
        other.edition = None
        ai_fill.apply_book(other, {"confidence": 0.9, "title": "Glimmer Mind. Wydanie II"}, "test")
        assert other.edition == "Wydanie II"
        db.rollback()


def test_dump_item_and_comic_summary_carry_edition_and_month(books):  # noqa: F811
    from app.api.common import comic_summary
    from app.api.manage import _item_dict

    with session_scope() as db:
        comic = db.get(Comic, books[0])
        comic.edition, comic.month = "II", 5
        assert comic_summary(comic)["month"] == 5
        assert _item_dict(None, comic, None)["comic"]["edition"] == "II"
        db.rollback()


def test_scan_result_names_the_files_still_being_copied(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    scanner._copying.clear()
    folder = libs / "Dump" / "Zz077Copying"
    done = make_cbz(folder / "Zz077 Done 001.cbz")
    t = time.time() - 600
    os.utime(done, (t, t))
    (folder / "Zz077 Empty 002.cbz").write_bytes(b"")
    (folder / "Zz077 Fresh 003.cbz").write_bytes(make_cbz(libs / "staging" / "Zz077 Fresh 003.cbz").read_bytes())
    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **kw: None)
    try:
        with session_scope() as db:
            dump_id = db.scalar(select(Library.id).where(Library.is_dump.is_(True)))
        msg = jobs.HANDLERS["scan"](jobs.JobContext(0), {"library_id": dump_id})
        # other tests' files may still be "being copied" in the shared Dump: at least these two
        m = re.search(r"\. (\d+) file\(s\) still being copied", msg)
        assert msg.startswith("Files: ") and m and int(m.group(1)) >= 2
        scanner._copying.clear()
        for p in folder.iterdir():
            os.utime(p, (t, t))
        (folder / "Zz077 Empty 002.cbz").unlink()
        (folder / "Zz077 Fresh 003.cbz").unlink()
        scanner._copying.clear()
        msg = jobs.HANDLERS["scan"](jobs.JobContext(0), {"library_id": dump_id})
        m2 = re.search(r"\. (\d+) file\(s\) still being copied", msg)
        assert m2 is None or int(m2.group(1)) < int(m.group(1))  # ours are read now
    finally:
        scanner._copying.clear()
        for p in folder.iterdir():
            p.unlink()
        folder.rmdir()


def test_series_cover_state_names_the_items(books):  # noqa: F811
    from app.services import series_cover

    with session_scope() as db:
        comic = db.get(Comic, books[0])
        series = comic.series
        if series is None:
            db.rollback()
            return  # the fixture's books have no series row here: the API test below covers it
        assert series_cover.state(series, comic, items=1)["items"] == 1
        assert "items" not in series_cover.state(series, comic)
        db.rollback()


def test_comic_page_hides_set_as_cover_in_a_series_of_one(books, monkeypatch):  # noqa: F811
    from app.api.comics import get_comic
    from app.services.library import assign_series

    with session_scope() as db:
        user = db.scalar(select(User).where(User.is_admin.is_(True))) or db.scalar(select(User))
        user.is_admin = True
        comic = db.get(Comic, books[0])
        assign_series(db, comic, comic.library)
        db.commit()
        state = get_comic(books[0], db, user)["series_cover"]
        assert state is not None and state["items"] == 1
