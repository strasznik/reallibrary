"""A Dump file proposed for a library that takes no files any more (switched off, made in-place, removed): it gets a new
proposal, also when the user had picked that library on the card, and an accept never puts a file there."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, watcher
from app.api import admin
from app.db import session_scope
from app.models import Comic, Job, Library, OrganizeItem
from app.services import organizer
from tests.test_fast_accept import _clean_queues, _drain  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def second(libs, monkeypatch):  # noqa: F811
    """A second comic library, picked by hand for the files of this test."""
    monkeypatch.setattr(watcher, "restart", lambda: None)
    with session_scope() as db:
        lib = Library(name="Second Shelf", path=str(libs / "Second"), kind="comic", sort_order=70)
        db.add(lib)
        db.flush()
        lib_id = lib.id
    yield lib_id
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.path.contains("/Dump/Off/"))):
            Path(comic.path).unlink(missing_ok=True)
            db.delete(comic)
        db.flush()
        if (lib := db.get(Library, lib_id)) is not None:
            db.delete(lib)


def _picked(libs: Path, second: int, *names: str) -> list[int]:  # noqa: F811
    with session_scope() as db:
        items = [organizer.propose(db, import_file(db, make_cbz(libs / "Dump" / "Off" / f"{n}.cbz"))) for n in names]
        organizer.update_item(db, items[0], {"library_id": second, "title": "Typed Title"})
        assert {it.library_id for it in items} == {second}  # the others of its series follow
        return [it.id for it in items]


def _asked_again(ids: list[int]) -> None:
    """Runs the job the change queued; it must name exactly these files."""
    with session_scope() as db:
        job = db.scalars(select(Job).where(Job.type == "dump_analyze").order_by(Job.id.desc())).first()
        assert job.status == "queued"
        assert json.loads(job.params_json)["comic_ids"] == sorted(db.get(OrganizeItem, i).comic_id for i in ids)
        job_id = job.id
    _drain()  # (the scan of the changed library would go first)
    jobs._run(job_id)


@pytest.mark.parametrize("change", [{"enabled": False}, {"mode": "in_place"}, None])
def test_the_files_proposed_for_it_get_a_new_proposal(libs, second, change):  # noqa: F811
    ids = _picked(libs, second, "Quiet Harbor 001 (2014)", "Quiet Harbor 002 (2014)")
    with session_scope() as db:
        if change is None:
            admin.delete_library(second, db=db, user=None)
        else:
            admin.edit_library(second, admin.LibraryIn(**change), db=db, user=None)
    _asked_again(ids)
    with session_scope() as db:
        items = [db.get(OrganizeItem, i) for i in ids]
        assert {db.get(Library, it.library_id).name for it in items} == {"Comics"}
        assert all(it.dest_path.startswith(str(libs / "Comics")) for it in items)
        assert json.loads(items[0].edited_json) == ["title"] and items[0].title == "Typed Title"  # only the pick went


def test_an_accept_never_files_into_it(libs, second):  # noqa: F811
    [item_id] = _picked(libs, second, "Quiet Lagoon 001 (2014)")
    with session_scope() as db:
        db.get(OrganizeItem, item_id).status = "queued"
        db.get(Library, second).enabled = False  # the job comes later
    job_id = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        comic = db.get(Comic, item.comic_id)
        assert (item.status, item.message) == ("error", organizer.LIBRARY_OFF)
        assert comic.library.is_dump and Path(comic.path).exists() and not (libs / "Second").exists()
        organizer.propose(db, comic)  # another library is proposed: an ordinary card again
        assert (item.status, item.message) == ("proposed", None)
        assert db.get(Library, item.library_id).name == "Comics"


def test_other_changes_of_a_library_ask_nothing(libs, second):  # noqa: F811
    [item_id] = _picked(libs, second, "Quiet Meadow 001 (2014)")
    with session_scope() as db:
        before = db.scalar(select(Job.id).order_by(Job.id.desc()).limit(1)) or 0
        admin.edit_library(second, admin.LibraryIn(name="Third Shelf"), db=db, user=None)
        assert db.scalar(select(Job.id).where(Job.type == "dump_analyze", Job.id > before)) is None
        organizer.propose(db, db.get(OrganizeItem, item_id).comic)
        assert db.get(OrganizeItem, item_id).library_id == second  # the user's pick stays
