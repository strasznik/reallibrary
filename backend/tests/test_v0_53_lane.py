"""0.53 on the 0.52 AI lane (PriorityLane, OWNER_AI_TYPES, yield_point): the owner's "Ask the AI about uncertain tags"
is tier 2; the background book types pass and the bulk series descriptions are tier 3 and step aside between two
items for the owner's AI request (same job, the items left); the owner's "Ask the AI now" for books is tier 2."""

import json
import queue

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job, Library, Series
from app.services import ai_fill, book_classify
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture: the shared libraries exist first)


@pytest.fixture
def lanes(monkeypatch):
    ai = jobs.PriorityLane()
    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())
    monkeypatch.setattr(jobs, "_fast_queue", queue.Queue())
    monkeypatch.setattr(jobs, "_ai_queue", ai)
    yield ai


def _drain(lane) -> list[int]:
    out = []
    while True:
        try:
            out.append(lane.get(timeout=0))
        except queue.Empty:
            return out


def _finish(*ids) -> None:
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.id.in_(ids))):
            if job.status in ("queued", "running"):
                job.status = "done"


def test_tiers_and_order(lanes):
    assert "tag_review_ai" in jobs.OWNER_AI_TYPES
    for t in ("book_classify", "series_describe"):
        assert t in jobs.BACKGROUND_AI_JOBS and jobs.tier_for(t) == jobs.TIER_BACKGROUND
    assert jobs.tier_for("book_classify", by_owner=True) == jobs.TIER_OWNER
    books = jobs.enqueue("book_classify", {"lane_test": 53})
    series = jobs.enqueue("series_describe", {"lane_test": 53})
    review = jobs.enqueue("tag_review_ai", {"lane_test": 53}, dedupe=False)  # no by_owner: still tier 2
    owner_books = jobs.enqueue("book_classify", {"lane_test": 54}, by_owner=True, dedupe=False)
    assert _drain(lanes) == [review, owner_books, books, series]
    _finish(books, series, review, owner_books)


def test_background_book_types_step_aside_for_the_owners_ai_request(libs, tmp_path, lanes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    with session_scope() as db:
        # The answer must be a type of the list: set the list here instead of relying on what an earlier test left
        old_types = settings_store.get_setting(db, "book_types")
        settings_store.set_setting(db, "book_types", ["Tech", "Stories"])
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books", path=str(tmp_path / "Books"), kind="book", sort_order=3)
            db.add(lib)
            db.flush()
        for c in db.scalars(book_classify.candidates_query()):
            c.book_classified = True  # other tests' books stay out
        ids = []
        for i in range(3):
            c = Comic(path=str(tmp_path / f"zz053lane{i}.epub"), library_id=lib.id, file_name=f"zz053lane{i}.epub",
                      file_ext=".epub", format="book", series_name=f"Zz053 Lane {i}", title=f"Zz053 Lane {i}")
            db.add(c)
            db.flush()
            ids.append(c.id)
    asked, owner = [], []

    def ask(settings, comic, types, in_use):
        asked.append(comic.id)
        if len(asked) == 1:
            owner.append(jobs.enqueue("dump_frame_ai", {"suggestion_id": 0, "lane_test": 53}, dedupe=False))
        return {"book_type": "Tech", "tags": [], "confidence": 0.9}

    monkeypatch.setattr(book_classify, "ask", ask)
    try:
        _step_aside(lanes, ids, asked, owner)
    finally:  # the rows point at files that do not exist: never leave them for later tests (full-text index)
        with session_scope() as db:
            for i in ids:
                if (c := db.get(Comic, i)) is not None:
                    db.delete(c)
            settings_store.set_setting(db, "book_types", old_types)


def _step_aside(lanes, ids, asked, owner) -> None:
    job = jobs.enqueue("book_classify", {"lane_test": 55}, dedupe=False)
    assert _drain(lanes) == [job]
    jobs._run(job)
    with session_scope() as db:
        row = db.get(Job, job)
        assert row.status == "queued" and row.message == jobs.PAUSED and row.priority == jobs.TIER_BACKGROUND
        rest = json.loads(row.params_json)[jobs.REST_IDS]
        assert asked[0] not in rest and set(ids) - {asked[0]} <= set(rest)
    assert _drain(lanes) == [owner[0], job]  # the owner's request first, then the rest of the books
    _finish(owner[0])
    jobs._run(job)
    with session_scope() as db:
        assert db.get(Job, job).status == "done"
        assert sorted(asked) == sorted(ids) and all(db.get(Comic, i).book_type == "Tech" for i in ids)


def test_series_descriptions_step_aside_too(libs, tmp_path, lanes, monkeypatch):  # noqa: F811
    from app.services import series_describe as sd

    monkeypatch.setattr(settings_store, "enabled_ai_providers", lambda db: [{"id": "p1"}])
    monkeypatch.setattr(settings_store, "provider_chain",
                        lambda db, p, lang=None: [{"_provider_id": "p1", "ai_provider": "local", "_language": lang}])
    monkeypatch.setattr("app.services.comicvine.cached_series_summary", lambda db, vol: None)
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Comics", path=str(tmp_path), kind="comic")
            db.add(lib)
            db.flush()
        for s in db.scalars(sd.candidates_query()):
            s.description_source = "zz-lane-skip"
        ids = []
        for i in range(2):
            s = Series(library_id=lib.id, key=f"zz053lane{i}", name=f"Zz053 Lane Series {i}")
            db.add(s)
            db.flush()
            db.add(Comic(path=str(tmp_path / f"zz053-lane-s{i}.cbz"), library_id=lib.id, file_name=f"s{i}.cbz",
                         file_ext=".cbz", series_id=s.id, series_name=s.name))
            ids.append(s.id)
        settings_store.set_setting(db, sd.ON, True)
        settings_store.set_setting(db, sd.USED, None)
    owner = []

    def describe(settings, context, what):
        if not owner:
            owner.append(jobs.enqueue("reading_plan", {"lane_test": 53}, dedupe=False))
        return "Zz053 text."

    monkeypatch.setattr("app.services.ai.describe", describe)
    job = jobs.enqueue("series_describe", {"lane_test": 56}, dedupe=False)
    assert _drain(lanes) == [job]
    jobs._run(job)
    with session_scope() as db:
        assert db.get(Job, job).message == jobs.PAUSED
    assert _drain(lanes) == [owner[0], job]
    _finish(owner[0])
    jobs._run(job)
    with session_scope() as db:
        assert all(db.get(Series, i).description == "Zz053 text." for i in ids)
        for s in db.scalars(select(Series).where(Series.description_source == "zz-lane-skip")):
            s.description_source = None
        for i in ids:
            for c in db.scalars(select(Comic).where(Comic.series_id == i)):
                db.delete(c)
            db.delete(db.get(Series, i))
        settings_store.set_setting(db, sd.ON, False)
