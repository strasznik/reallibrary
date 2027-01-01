"""Saved articles and saved videos whose folder is no longer on disk (deleted or moved away outside the app): they leave
the lists after a scan and come back with their read states when the folder is back; "Delete" on one of them removes
it. A folder that cannot be looked at, or a library folder that is not there, says nothing about them. Invented names."""

import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import (KIND_ARTICLE, KIND_WATCH, Article, ArticleState, Library, User, WatchState, WatchVideo, utcnow)
from app.services import articles, scanner, watch_later
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_scan_unreadable_folder import _unreadable
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

KINDS = {KIND_ARTICLE: (Article, "/api/articles", "unread"), KIND_WATCH: (WatchVideo, "/api/watch-later", "unwatched")}
ONE, TWO = "2024/2024-03-05 Tide Clocks", "2024/2024-03-06 Lamp Oil"


def _put(folder: Path, kind: str) -> None:
    folder.mkdir(parents=True)
    title = folder.name[11:]
    if kind == KIND_WATCH:
        (folder / "video.mp4").write_bytes(b"clock")
        watch_later.write_record(folder, {"uid": title, "video_id": "Aa1Bb2Cc3Dd", "title": title, "file": "video.mp4",
                                          "url": "https://www.youtube.com/watch?v=Aa1Bb2Cc3Dd"})
    else:
        (folder / "article.md").write_text(f"# {title}\n\nA clock that shows the tide.\n")
        articles.write_record(folder, {"uid": title, "title": title})


class Shelf:
    def __init__(self, kind: str, root: Path, lib_id: int):
        from app.main import app

        self.kind, self.root, self.lib_id = kind, root, lib_id
        self.model, self.url, self.unseen = KINDS[kind]
        self.client = _client(app, "gone-keeper", admin=True)

    def scan(self) -> dict:
        with session_scope() as db:
            return scanner.scan_library(db, db.get(Library, self.lib_id))

    def listed(self, **params) -> dict[str, int]:
        r = self.client.get(self.url, params=params)
        assert r.status_code == 200 and r.json()["total"] == len(r.json()["items"])
        return {i["title"]: i["id"] for i in r.json()["items"]}

    def seen(self, item_id: int) -> None:
        with session_scope() as db:
            user = db.scalar(select(User.id).where(User.username == "gone-keeper"))
            db.add(ArticleState(article_id=item_id, user_id=user, read_at=utcnow()) if self.kind == KIND_ARTICLE
                   else WatchState(watch_id=item_id, user_id=user, watched_at=utcnow()))

    def delete(self, item_id: int):
        return self.client.delete(f"{self.url}/{item_id}", headers=H)


@pytest.fixture(params=KINDS)
def shelf(libs, request):  # noqa: F811
    root = libs / f"Shelf gone {request.param}"
    root.mkdir(parents=True)
    with session_scope() as db:
        lib = Library(name=root.name, path=str(root), kind=request.param, sort_order=71)
        db.add(lib)
        db.flush()
        lib_id = lib.id
    for place in (ONE, TWO):
        _put(root / place, request.param)
    out = Shelf(request.param, root, lib_id)
    out.scan()
    yield out
    with session_scope() as db:
        for row in db.scalars(select(out.model).where(out.model.library_id == lib_id)):
            db.delete(row)
        db.flush()
        db.delete(db.get(Library, lib_id))
    shutil.rmtree(root, ignore_errors=True)


def test_one_that_is_gone_leaves_the_list_and_comes_back_read(shelf, tmp_path):
    ids = shelf.listed()
    assert set(ids) == {"Tide Clocks", "Lamp Oil"}
    shelf.seen(ids["Tide Clocks"])
    kept = shutil.move(shelf.root / ONE, tmp_path / "kept")
    assert shelf.scan()["missing"] == 1
    assert shelf.listed() == {"Lamp Oil": ids["Lamp Oil"]}
    shutil.move(kept, shelf.root / ONE)
    shelf.scan()
    assert shelf.listed() == ids
    assert shelf.listed(filter=shelf.unseen) == {"Lamp Oil": ids["Lamp Oil"]}


@pytest.mark.parametrize("scanned", [True, False])
def test_delete_of_one_that_is_gone_removes_it(shelf, scanned):
    ids = shelf.listed()
    shutil.rmtree(shelf.root / ONE)
    if scanned:
        shelf.scan()
    r = shelf.delete(ids["Tide Clocks"])
    assert r.status_code == 200 and r.json()["trash_id"] is None
    with session_scope() as db:
        assert db.get(shelf.model, ids["Tide Clocks"]) is None
    assert shelf.listed() == {"Lamp Oil": ids["Lamp Oil"]}


@pytest.mark.parametrize("mount_point", ["empty", "with a file in it", None])
def test_delete_is_refused_while_the_disk_is_away(shelf, mount_point):
    ids = shelf.listed()
    away = shelf.root.rename(shelf.root.with_name("unplugged"))
    if mount_point:
        shelf.root.mkdir()
    if mount_point == "with a file in it":
        (shelf.root / "not mounted.txt").write_text("The disk goes here.")
    try:
        r = shelf.delete(ids["Tide Clocks"])
        assert r.status_code == 404 and "not on disk now" in r.json()["detail"]
    finally:
        if mount_point:
            shutil.rmtree(shelf.root)
        away.rename(shelf.root)
    shelf.scan()
    assert shelf.listed() == ids


def test_a_folder_that_cannot_be_read_takes_nothing_out_of_the_list(shelf, monkeypatch):
    ids = shelf.listed()
    with monkeypatch.context() as patch:
        _unreadable(patch, shelf.root / "2024")
        stats = shelf.scan()
        assert stats["missing"] == 0 and stats["errors"] == 1
        assert shelf.listed() == ids
