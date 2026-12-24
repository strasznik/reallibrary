"""Restore from the trash when the library was removed from the app meanwhile (its rows go with it): the files of an
audiobook, a video course, a podcast, an article and a saved video go back into the library that has the folder now, and
a scan makes the new entry; without such a library they stay in the trash with a message that says what to do. Ids
come back in the database: an entry that got the old id is never touched. Invented names only."""

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import (KIND_ARTICLE, KIND_AUDIOBOOK, KIND_BOOK, KIND_PODCAST, KIND_VIDEO, KIND_WATCH, Article, Audiobook,
                        Library, Podcast, TrashItem, VideoCourse, WatchVideo)
from app.services import articles, audiobooks, podcasts, scanner, trash, videos, watch_later
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

KINDS = {KIND_AUDIOBOOK: (Audiobook, audiobooks), KIND_VIDEO: (VideoCourse, videos), KIND_PODCAST: (Podcast, podcasts),
         KIND_ARTICLE: (Article, articles), KIND_WATCH: (WatchVideo, watch_later)}
PLACE = "Nora Vale/Tide Clocks"


def _put(folder: Path, kind: str) -> None:
    folder.mkdir(parents=True)
    ext = "mp4" if kind in (KIND_VIDEO, KIND_WATCH) else "mp3"
    if kind == KIND_WATCH:
        (folder / "video.mp4").write_bytes(b"clock")
        watch_later.write_record(folder, {"uid": "tide-clocks", "video_id": "Aa1Bb2Cc3Dd", "title": "Tide Clocks",
                                          "url": "https://www.youtube.com/watch?v=Aa1Bb2Cc3Dd", "file": "video.mp4"})
    elif kind == KIND_ARTICLE:
        (folder / "article.md").write_text("# Tide Clocks\n\nA clock that shows the tide.\n")
        articles.write_record(folder, {"uid": "tide-clocks", "title": "Tide Clocks"})
    else:
        for n in (1, 2):
            (folder / f"0{n} part.{ext}").write_bytes(bytes([n]) * 400)


@pytest.fixture
def shelf(libs, monkeypatch):  # noqa: F811
    """(library, its folder, the jobs asked for) of one kind; ``add`` again after the library was removed."""
    queued: list[tuple] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 1)
    root = libs / "Shelf for the trash"

    def add(kind: str) -> int:
        root.mkdir(parents=True, exist_ok=True)
        with session_scope() as db:
            row = Library(name="Shelf", path=str(root), kind=kind, sort_order=70)
            db.add(row)
            db.flush()
            return row.id

    yield add, root, queued
    with session_scope() as db:
        for item in db.scalars(select(TrashItem).where(TrashItem.library_name == "Shelf")):
            db.delete(item)
        for lib in db.scalars(select(Library).where(Library.path == str(root))):
            db.delete(lib)
    shutil.rmtree(root, ignore_errors=True)


def _trashed(kind: str, lib_id: int, root: Path) -> tuple[int, int]:
    """(row id, trash item id) of ``PLACE`` scanned and moved to the trash."""
    model, service = KINDS[kind]
    _put(root / PLACE, kind)
    with session_scope() as db:
        scanner.scan_library(db, db.get(Library, lib_id))
        row = db.scalar(select(model).where(model.path == str(root / PLACE)))
        return row.id, service.trash(db, row).id


def _remove(lib_id: int) -> None:
    with session_scope() as db:
        db.delete(db.get(Library, lib_id))


@pytest.mark.parametrize("kind", KINDS)
def test_restore_after_the_library_was_removed_and_added_again(shelf, kind):
    from app.main import app

    add, root, queued = shelf
    model = KINDS[kind][0]
    lib_id = add(kind)
    row_id, item_id = _trashed(kind, lib_id, root)
    _remove(lib_id)
    lib_id = add(kind)
    with session_scope() as db:  # another item gets the freed id
        db.add(model(id=row_id, path=str(root / "Other"), library_id=lib_id, title="Other", missing=True,
                     **({"video_id": "Zz9Yy8Xx7Ww"} if model is WatchVideo else {})))
    client = _client(app, "trash-keeper", admin=True)
    r = client.post(f"/api/trash/{item_id}/restore", headers=H)
    assert r.status_code == 200, r.text
    assert not any(r.json().get(k) for k in ("audiobook_id", "video_id", "podcast_id", "article_id", "watch_id"))
    assert len(list((root / PLACE).iterdir())) == 2
    assert ("scan_paths", {"paths": [str(root / PLACE)]}) in queued
    with session_scope() as db:
        assert db.get(TrashItem, item_id) is None
        assert db.get(model, row_id).title == "Other" and db.get(model, row_id).path == str(root / "Other")
        scanner.scan_paths(db, [db.get(Library, lib_id)], [root / PLACE])
        new = db.scalar(select(model).where(model.path == str(root / PLACE)))
        assert new is not None and not new.missing and not new.trashed and new.id != row_id


@pytest.mark.parametrize("now", [None, KIND_BOOK])
def test_without_a_library_for_it_the_files_stay_in_the_trash(shelf, now):
    add, root, queued = shelf
    lib_id = add(KIND_AUDIOBOOK)
    _row, item_id = _trashed(KIND_AUDIOBOOK, lib_id, root)
    _remove(lib_id)
    if now:
        add(now)
    with session_scope() as db:
        item = db.get(TrashItem, item_id)
        with pytest.raises(ValueError, match="add it again"):
            trash.restore_item(db, item)
        db.rollback()
        assert Path(db.get(TrashItem, item_id).trash_path).is_dir() and not (root / PLACE).exists()


def test_a_restore_that_fails_leaves_the_item_and_its_files_in_the_trash(shelf, monkeypatch):
    add, root, queued = shelf
    lib_id = add(KIND_PODCAST)
    _row, item_id = _trashed(KIND_PODCAST, lib_id, root)
    _remove(lib_id)
    add(KIND_PODCAST)
    with session_scope() as db:
        item = db.get(TrashItem, item_id)
        kept = Path(item.trash_path)
        with monkeypatch.context() as busy:
            busy.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("database is locked")))
            with pytest.raises(RuntimeError):
                trash.put_files_back(db, item)
        assert len(list(kept.iterdir())) == 2 and not (root / PLACE).exists()
        assert db.get(TrashItem, item_id) is not None and queued == []


def test_an_episode_file_never_goes_into_another_podcast(shelf):
    add, root, _queued = shelf
    lib_id = add(KIND_PODCAST)
    folder = root / "Tide Talk"
    _put(folder, KIND_PODCAST)
    with session_scope() as db:
        scanner.scan_library(db, db.get(Library, lib_id))
        p = db.scalar(select(Podcast).where(Podcast.path == str(folder)))
        kept = folder.parent / "kept"
        kept.mkdir()
        shutil.move(folder / "02 part.mp3", kept / "02 part.mp3")
        db.add(item := TrashItem(podcast_id=p.id, original_path=str(folder / "02 part.mp3"), trash_path=str(kept),
                                 file_name="02 part.mp3", library_name="Shelf", snapshot_json=json.dumps(
                                     {"episode_file": True, "folder": str(folder), "files": ["02 part.mp3"]})))
        db.commit()
        item_id, freed = item.id, p.id
    _remove(lib_id)
    lib_id = add(KIND_PODCAST)
    (root / "Another Show").mkdir()
    with session_scope() as db:
        db.add(Podcast(id=freed, path=str(root / "Another Show"), library_id=lib_id, title="Another Show"))
        db.commit()
        podcasts.restore(db, db.get(TrashItem, item_id))
        assert (folder / "02 part.mp3").is_file() and not list((root / "Another Show").iterdir())
