"""Page previews ("Allow spoilers"): chosen pages, the job, the endpoint, series picks, cleanup."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import iostats, jobs, settings_store
from app.db import session_scope
from app.models import Comic, User
from app.services import previews
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **_kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append({"id": item_id, "error": error})


def _spoilers(on: bool) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "allow_spoilers", on)


def test_preview_pages_are_stable_inside_and_skip_tiny_comics():
    for count in (8, 20, 37, 200):
        for cid in (1, 2, 99):
            comic = SimpleNamespace(id=cid, page_count=count, cover_page=0)
            picks = previews.preview_pages(comic)
            assert picks == previews.preview_pages(comic)  # same comic, same pages
            assert len(picks) == 3 and len(set(picks)) == 3
            assert all(int(count * 0.15) <= p < int(count * 0.85) and 0 < p < count - 1 for p in picks)
    assert previews.preview_pages(SimpleNamespace(id=1, page_count=200, cover_page=0)) != \
        previews.preview_pages(SimpleNamespace(id=2, page_count=200, cover_page=0))
    assert previews.preview_pages(SimpleNamespace(id=1, page_count=3, cover_page=0)) == []
    short = previews.preview_pages(SimpleNamespace(id=5, page_count=5, cover_page=0))
    assert 1 <= len(short) < 3 and all(0 < p < 4 for p in short)


def test_job_builds_three_previews_in_one_archive_open_and_skips_the_second_time(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Previews" / "Preview Style 001.cbz", pages=20)
    with session_scope() as db:
        comic = import_file(db, path)
        comic_id = comic.id
    before = iostats.summary()["totals"]["archive_open"]
    out = jobs.HANDLERS["page_previews"](Ctx(), {"comic_ids": [comic_id]})
    assert out == "Built previews for 1 comics"
    assert iostats.summary()["totals"]["archive_open"] == before + 1  # three pages, one pass
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        picks = previews.stored(comic)
        assert picks == previews.preview_pages(comic) and len(picks) == 3
        files = [previews.preview_path(comic, i) for i in picks]
        assert all(f.exists() and f.read_bytes()[8:12] == b"WEBP" for f in files)
    again = jobs.HANDLERS["page_previews"](Ctx(), {"comic_ids": [comic_id]})
    assert again == "Built previews for 0 comics"  # done for this file: skipped, no disk access
    assert iostats.summary()["totals"]["archive_open"] == before + 1


def test_preview_endpoint_follows_the_setting(libs):  # noqa: F811
    from app.api import comics as comics_api

    path = make_cbz(libs / "Comics" / "Previews" / "Preview Endpoint 001.cbz", pages=12)
    with session_scope() as db:
        comic_id = import_file(db, path).id
    jobs.HANDLERS["page_previews"](Ctx(), {"comic_ids": [comic_id]})
    _spoilers(False)
    with session_scope() as db:
        with pytest.raises(HTTPException) as err:
            comics_api.get_preview(comic_id, 0, db, None)
        assert err.value.status_code == 404
        user = db.scalar(select(User))
        assert comics_api.get_comic(comic_id, db, user)["previews"] == []
    _spoilers(True)
    try:
        with session_scope() as db:
            resp = comics_api.get_preview(comic_id, 0, db, None)
            assert resp.status_code == 200 and resp.media_type == "image/webp"
            assert "immutable" in resp.headers["cache-control"]
            with pytest.raises(HTTPException):
                comics_api.get_preview(comic_id, 3, db, None)
            detail = comics_api.get_comic(comic_id, db, db.scalar(select(User)))
            assert [p["url"].split("?")[0] for p in detail["previews"]] == \
                [f"/api/comics/{comic_id}/preview/{n}" for n in range(3)]
    finally:
        _spoilers(False)


def test_series_previews_are_spread_across_the_run(libs):  # noqa: F811
    from app.api import library as library_api

    ids = []
    with session_scope() as db:
        for n in range(1, 6):
            ids.append(import_file(db, make_cbz(libs / "Comics" / "Spread" / f"Spread Run {n:03d}.cbz", pages=10)).id)
        series_id = db.get(Comic, ids[0]).series_id
    jobs.HANDLERS["page_previews"](Ctx(), {"comic_ids": ids})
    _spoilers(True)
    try:
        with session_scope() as db:
            data = library_api.get_series(series_id, db, db.scalar(select(User)))
            assert [p["comic_id"] for p in data["previews"]] == [ids[0], ids[2], ids[4]]  # first, middle, last
            assert [p["label"] for p in data["previews"]] == ["#1", "#3", "#5"]
    finally:
        _spoilers(False)
    with session_scope() as db:
        assert library_api.get_series(series_id, db, db.scalar(select(User)))["previews"] == []


def test_follow_up_queues_previews_only_when_allowed(libs, monkeypatch):  # noqa: F811
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(job_type))
    make_cbz(libs / "Comics" / "Previews" / "Preview Follow 001.cbz", pages=12)
    with session_scope() as db:
        import_file(db, libs / "Comics" / "Previews" / "Preview Follow 001.cbz")
        jobs._follow_up(db, changed=False)
        assert "page_previews" not in queued
        settings_store.set_setting(db, "allow_spoilers", True)
        jobs._follow_up(db, changed=False)
        assert "page_previews" in queued
        settings_store.set_setting(db, "allow_spoilers", False)


def test_turning_spoilers_on_queues_the_job(libs, monkeypatch):  # noqa: F811
    from app.api import admin

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(job_type))
    with session_scope() as db:
        with pytest.raises(HTTPException):
            admin.put_settings({"allow_spoilers": "yes"}, db, None)
        assert admin.put_settings({"allow_spoilers": True}, db, None)["allow_spoilers"] is True
        assert queued == ["page_previews"]
        admin.put_settings({"allow_spoilers": True}, db, None)  # already on: nothing new
        assert queued == ["page_previews"]
        admin.put_settings({"allow_spoilers": False}, db, None)


def test_cleanup_removes_orphaned_previews_and_changed_files_lose_them(libs):  # noqa: F811
    from app.config import get_config
    from app.services import maintenance, pages

    path = make_cbz(libs / "Comics" / "Previews" / "Preview Orphan 001.cbz", pages=12)
    with session_scope() as db:
        comic = import_file(db, path)
        previews.build(comic)
        kept = [previews.preview_path(comic, i) for i in previews.stored(comic)]
        valid = {comic.id: int(comic.file_mtime)}
    folder = get_config().thumbs_root / "previews"
    orphan = folder / "999999_3_1.webp"
    stale = folder / f"{comic.id}_5_1.webp"  # an older version of the file
    orphan.write_bytes(b"x")
    stale.write_bytes(b"x")
    maintenance._cache_cleanup(valid, set())
    assert not orphan.exists() and not stale.exists() and all(f.exists() for f in kept)
    pages.drop_caches(comic.id)  # file changed / trashed: previews go with the cover
    assert not any(f.exists() for f in kept)
