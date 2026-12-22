"""An article whose filing fails or is cut off by a crash: the dropped file is the user's and is never deleted with the
half-written article (services/articles.file_article, recover_staging). Every file here is invented."""

import errno
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import KIND_ARTICLE, Article, Library
from app.services import articles, health, safe_move
from app.services.replace import LEFTOVERS
from tests.test_articles import article_library
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

NOTE = "# Tide tables\n\nThe first note about the tides, long enough to be an article of its own.\n"
OTHER = "# Tide tables\n\nAnother note that took the same name meanwhile.\n"


@pytest.fixture
def lib(libs):  # noqa: F811
    with article_library(libs) as root:
        yield root


def _library(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == KIND_ARTICLE))


def _full_disk(*_a, **_kw):
    raise OSError(errno.ENOSPC, "No space left on device")


def _stages(root: Path) -> list[Path]:
    return sorted(root.glob(f"{articles.STAGING}*"))


def _import(path: Path) -> None:
    with session_scope() as db:
        with pytest.raises(OSError):
            articles.import_file(db, _library(db), path)
        db.rollback()


def test_a_dropped_file_survives_when_its_name_is_taken_meanwhile(lib, monkeypatch):
    note = lib / "Inbox" / "tides.md"
    note.write_text(NOTE)

    def fail(*_a, **_kw):
        note.write_text(OTHER)  # another file of that name is dropped while this one is being filed
        _full_disk()

    monkeypatch.setattr(articles, "write_record", fail)
    _import(note)
    assert note.read_text() == OTHER
    assert (lib / "Inbox" / "tides (2).md").read_text() == NOTE
    assert not _stages(lib)


def test_a_dropped_file_that_cannot_go_back_keeps_its_folder(lib, monkeypatch):
    note = lib / "Inbox" / "currents.md"
    note.write_text(NOTE)
    real = safe_move.move_file

    def one_way(src, dest, **kw):
        if articles.STAGING in str(src):
            raise OSError(errno.EIO, "Input/output error")
        return real(src, dest, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(articles, "write_record", _full_disk)
        mp.setattr(safe_move, "move_file", one_way)
        _import(note)
    [stage] = _stages(lib)
    assert (stage / articles.ORIGINAL_DIR / "currents.md").read_text() == NOTE
    with session_scope() as db:
        assert str(stage) in settings_store.get_setting(db, LEFTOVERS)
        [shown] = [c for c in health.run_checks(db) if c["key"] == "leftovers"]
        assert str(stage) in shown["detail"]
        db.commit()
        assert articles.recover_moves(db) == 1  # the next start puts it back
    assert note.read_text() == NOTE and not _stages(lib)
    with session_scope() as db:
        settings_store.set_setting(db, LEFTOVERS, [])


def test_a_crash_while_filing_gives_the_dropped_file_back_at_the_next_start(lib):
    stage = lib / f"{articles.STAGING}0123456789ab"  # what a stop leaves right after the dropped files moved in
    for name, text in (("notes/harbour.md", NOTE), ("notes/pics/pier.png", "picture")):
        path = stage / articles.ORIGINAL_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (stage / articles.MD_NAME).write_text("half written")
    fetched = lib / f"{articles.STAGING}ba9876543210"  # and a saved page's: nothing of the user's in it
    fetched.mkdir()
    (fetched / articles.MHTML_NAME).write_text("page")
    with session_scope() as db:
        assert articles.recover_moves(db) == 2
    assert not _stages(lib)
    assert (lib / "Inbox" / "notes" / "harbour.md").read_text() == NOTE
    assert (lib / "Inbox" / "notes" / "pics" / "pier.png").read_text() == "picture"
    with session_scope() as db:
        a = articles.import_file(db, _library(db), lib / "Inbox" / "notes" / "harbour.md")
        assert db.get(Article, a.id) is not None and articles.original_file(a).read_text() == NOTE
