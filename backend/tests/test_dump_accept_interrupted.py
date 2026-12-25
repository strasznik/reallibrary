"""An accept the app was stopped in the middle of (a crash, a power cut): the next start leaves the file either in the
Dump with its proposal, or in the library with everything its card said. Never a comic that is on no list."""

import errno
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app import audit, jobs
from app.config import get_config
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import audiobooks, organizer, safe_move
from tests.test_fast_accept import _clean_queues  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

TYPED = {"series": "Lantern Row", "number": "7", "title": "The Long Way Home", "publisher": "Orchard House"}


class Stopped(BaseException):
    """The app is gone: no handler of the accept runs its ``except Exception``."""


def _typed_item(libs: Path, name: str) -> tuple[int, Path]:  # noqa: F811
    path = make_cbz(libs / "Dump" / "Stopped" / f"{name}.cbz")
    with session_scope() as db:
        item = organizer.propose(db, import_file(db, path))
        organizer.update_item(db, item, dict(TYPED))
        return item.id, path


def _stopped(*_a, **_kw):
    raise Stopped


def _stop_in(monkeypatch, item_id: int, module, name: str, stopped=_stopped) -> None:
    """Accepts the item; the app stops when it gets to ``module.name``."""
    with session_scope() as db:
        db.get(OrganizeItem, item_id).status = "queued"
    with monkeypatch.context() as m:
        m.setattr(module, name, stopped)
        with pytest.raises(Stopped), session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))


def _start() -> None:
    """What a start does about accepts (``main.bootstrap``, then ``jobs._recover``)."""
    with session_scope() as db:
        organizer.recover_accepts(db)
    jobs._recover()


def _journals() -> list[Path]:
    return sorted((get_config().data_dir / "accept-moves").glob("*.json"))


def _comic(db, item_id: int) -> Comic:
    return db.get(Comic, db.get(OrganizeItem, item_id).comic_id)


def _is_typed(db, item_id: int) -> None:
    comic = _comic(db, item_id)
    assert comic.series_id is not None and db.get(Series, comic.series_id).name == TYPED["series"]
    assert (comic.series_name, comic.number, comic.title, comic.publisher_name) == (
        TYPED["series"], TYPED["number"], TYPED["title"], TYPED["publisher"])


def test_stopped_between_the_move_and_the_database(libs, monkeypatch):  # noqa: F811
    item_id, path = _typed_item(libs, "Wrong Name 001 (2015)")
    sidecar = path.with_name(path.name + ".comicvine.json")
    assert sidecar.exists()
    _stop_in(monkeypatch, item_id, audit, "record")
    assert not path.exists() and sidecar.exists() and len(_journals()) == 1  # moved, and nothing in the database
    with session_scope() as db:
        assert _comic(db, item_id).path == str(path)
        target = Path(json.loads(_journals()[0].read_text())["target"])
        assert target.exists()
    _start()
    assert path.exists() and sidecar.exists() and not _journals()
    assert not target.parent.exists()  # the folders made for it
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert (item.status, item.message) == ("error", jobs.RELEASED_RESTART)
        assert {f: getattr(item, f) for f in TYPED} == TYPED
        organizer.apply_item(db, item)
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).status == "applied"
        _is_typed(db, item_id)
    assert not _journals()


def test_stopped_where_the_new_name_was_only_reserved(libs, monkeypatch):  # noqa: F811
    """A disk without hard links: the accept has taken the name with an empty file and is not there yet."""
    def no_link(*_a, **_kw):
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    monkeypatch.setattr(safe_move.os, "link", no_link)
    item_id, path = _typed_item(libs, "Sixth Name 001 (2020)")
    whole, reserve = path.read_bytes(), safe_move.rename_noreplace
    with monkeypatch.context() as m:
        def reserved(src, dest, **kw):  # the file itself never comes
            m.setattr(safe_move.os, "rename", _stopped)
            reserve(src, dest, **kw)

        m.setattr(audiobooks.Move, "finish", lambda _self: None)  # nor does anything after it
        _stop_in(m, item_id, safe_move, "rename_noreplace", reserved)
    target = Path(json.loads(_journals()[0].read_text())["target"])
    assert target.read_bytes() == b"" and path.read_bytes() == whole
    _start()
    assert not target.exists() and path.read_bytes() == whole and not _journals()
    with session_scope() as db:
        organizer.apply_item(db, db.get(OrganizeItem, item_id))
        assert _comic(db, item_id).path == str(target)  # the name its card says, no " (2)"
    assert target.read_bytes() == whole and not path.exists()


def test_stopped_after_the_database_had_the_new_place(libs, monkeypatch):  # noqa: F811
    item_id, path = _typed_item(libs, "Other Name 001 (2016)")
    _stop_in(monkeypatch, item_id, organizer, "_finish_applied")
    with session_scope() as db:
        comic = _comic(db, item_id)
        assert not comic.library.is_dump and comic.series_id is None  # on no list
        where = comic.path
    _start()
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert (item.status, item.message) == ("applied", None)
        assert _comic(db, item_id).path == where and Path(where).exists() and not path.exists()
        _is_typed(db, item_id)


def test_stopped_there_and_accepted_again_before_a_start(libs, monkeypatch):  # noqa: F811
    item_id, _path = _typed_item(libs, "Third Name 001 (2017)")
    _stop_in(monkeypatch, item_id, organizer, "_finish_applied")
    with session_scope() as db:
        organizer.apply_item(db, db.get(OrganizeItem, item_id))
        _is_typed(db, item_id)


def test_a_library_that_is_not_there_waits(libs, monkeypatch):  # noqa: F811
    item_id, _path = _typed_item(libs, "Fourth Name 001 (2018)")
    _stop_in(monkeypatch, item_id, organizer, "_finish_applied")
    with session_scope() as db:
        file = Path(_comic(db, item_id).path)
    away = file.rename(file.with_name("away"))
    _start()
    with session_scope() as db:
        assert _comic(db, item_id).series_id is None
    away.rename(file)
    _start()
    with session_scope() as db:
        _is_typed(db, item_id)


def test_a_finished_accept_is_never_done_again(libs):  # noqa: F811
    item_id, _path = _typed_item(libs, "Fifth Name 001 (2019)")
    with session_scope() as db:
        organizer.apply_item(db, db.get(OrganizeItem, item_id))
    assert not _journals()
    with session_scope() as db:  # the user's later change of the comic, and a series-less book, are left alone
        _comic(db, item_id).title = "Changed Later"
        book = Library(name="Loose Books", path=str(libs / "Loose"), kind="book", sort_order=90)
        db.add(book)
        db.flush()
        loose = make_cbz(libs / "Loose" / "A Book.cbz")
        comic = Comic(path=str(loose), file_name=loose.name, file_ext="cbz", library_id=book.id, format="epub",
                      file_size=1, file_mtime=1.0, title="A Book")
        db.add(comic)
        db.flush()
        db.add(OrganizeItem(comic_id=comic.id, library_id=book.id, status="applied", title="Another Title"))
        book_id, comic_id = book.id, comic.id
    _start()
    with session_scope() as db:
        assert _comic(db, item_id).title == "Changed Later"
        assert db.get(Comic, comic_id).title == "A Book"
        db.delete(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic_id)))
        db.delete(db.get(Comic, comic_id))
        db.flush()
        db.delete(db.get(Library, book_id))
