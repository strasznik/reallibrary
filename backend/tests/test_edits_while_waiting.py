"""What a user saves while a job waits for the network stays: the AI and ComicVine answer after seconds or minutes,
and the job reads its row again before it writes (``jobs._fresh``; a session keeps the rows it read, also after a
commit). Every fake answer below saves an edit through a session of its own first, as a request would. No AI and no
outside server is asked. Made-up names."""

import json
import threading
from pathlib import Path

import pytest
from sqlalchemy import select, update

import app.main  # noqa: F401 - the routes are imported before a fixture replaces the ComicVine client
from app import jobs, settings_store
from app.api import comics as comics_api
from app.db import session_scope
from app.models import Article, Author, Comic, Series, User
from app.services import ai_comicvine, ai_fill, articles, author_bio, comicvine, cv_pending
from app.services import series_describe as sd
from app.services.library import lock, locked_fields
from tests.test_ai_comicvine import Ctx, FakeCv
from tests.test_articles_fetch import Site, lib, png  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_46_ai_first import COMPLETE, _pending, cv  # noqa: F401 (fixture)
from tests.test_v0_53_series_describe import series  # noqa: F401 (fixture)


def _user_saves(cid: int, **fields) -> None:
    with session_scope() as db:
        comic = db.get(Comic, cid)
        for name, value in fields.items():
            setattr(comic, name, value)
        lock(comic, *fields)


def _during(monkeypatch, name: str, edit) -> None:
    """The edit is saved while ``ai_comicvine.<name>`` (the pick, the description) is being answered."""
    real = getattr(ai_comicvine, name)

    def answer(*a, **kw):
        edit()
        return real(*a, **kw)

    monkeypatch.setattr(ai_comicvine, name, answer)


ORDERS = ("ai_first", "comicvine_first", "waiting")


@pytest.fixture
def ask_comicvine(libs, cv, monkeypatch):  # noqa: F811
    """One comic asked about on ComicVine with the AI picking, by each of the three ways there are: after the AI's
    fill, before it, and later for a comic marked ``cv_pending``."""
    cv["answer"] = COMPLETE | {"publisher": None, "writer": [], "title": None, "summary": None}
    monkeypatch.setattr(ai_fill, "ai_available", lambda db: True)
    monkeypatch.setattr(cv_pending, "other_ai_waiting", lambda db: False)

    def make(order: str, name: str) -> int:
        if order == "waiting":
            with session_scope() as db:  # the shared database holds other tests' waiting comics
                db.execute(update(Comic).where(Comic.cv_pending.is_(True)).values(cv_pending=False))
            return _pending(libs, cv, name, meta_status="ai", meta_source="ai:local", cv_pending=True, year=2007)
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", order)
        return _pending(libs, cv, name)

    def run(order: str) -> str:
        if order == "waiting":
            with session_scope() as db:
                return cv_pending.run(db, Ctx())
        return jobs.HANDLERS["ai_fill"](Ctx(), {})

    return make, run


@pytest.mark.parametrize("order", ORDERS)
def test_a_title_and_a_description_saved_during_the_pick_stay(ask_comicvine, cv, monkeypatch, order):  # noqa: F811
    make, run = ask_comicvine
    cid = make(order, f"Spirit Rider Vol. 02 (2007) pick {order}.cbz")
    _during(monkeypatch, "_ask", lambda: _user_saves(cid, title="My title", summary="My text"))
    run(order)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.cv_volume_id == 2007  # matched: what the user left open is filled in
        assert (comic.title, comic.summary) == ("My title", "My text")
        assert {"title", "summary"} <= locked_fields(comic)
    assert cv["described"] == []  # nor is the AI asked for a text the comic has now


@pytest.mark.parametrize("order", ORDERS)
def test_a_description_saved_while_the_ai_writes_one_stays(ask_comicvine, cv, monkeypatch, order):  # noqa: F811
    make, run = ask_comicvine
    cid = make(order, f"Spirit Rider Vol. 02 (2007) text {order}.cbz")
    _during(monkeypatch, "describe", lambda: _user_saves(cid, summary="My text"))
    run(order)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.cv_volume_id == 2007 and comic.summary == "My text"
    assert cv["described"] == [1]


@pytest.mark.parametrize("order", ORDERS)
def test_a_description_emptied_and_locked_while_the_ai_writes_one_stays_empty(ask_comicvine, monkeypatch, order):
    make, run = ask_comicvine
    cid = make(order, f"Spirit Rider Vol. 02 (2007) none {order}.cbz")
    _during(monkeypatch, "describe", lambda: _user_saves(cid, summary=None))
    run(order)
    with session_scope() as db:
        assert db.get(Comic, cid).summary is None


@pytest.mark.parametrize("order", ORDERS)
def test_a_comic_deleted_while_the_ai_picks_does_not_end_the_job(ask_comicvine, cv, monkeypatch, order):  # noqa: F811
    make, run = ask_comicvine
    gone = make(order, f"Spirit Rider Vol. 02 (2007) gone {order}.cbz")
    stays = make(order, f"Spirit Rider Vol. 02 (2007) next {order}.cbz")

    def delete() -> None:
        with session_scope() as db:
            if (comic := db.get(Comic, gone)) is not None:
                db.delete(comic)

    _during(monkeypatch, "_ask", delete)
    try:
        run(order)
        with session_scope() as db:
            assert db.get(Comic, gone) is None
            assert db.get(Comic, stays).cv_volume_id == 2007  # the job went on
    finally:
        cv["made"].remove(gone)


def test_a_field_locked_during_a_manual_match_stays_locked(libs, cv, monkeypatch):  # noqa: F811
    """The match dialog asks ComicVine before it writes; it takes the locks of the fields it fills, no other."""
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) dialog.cbz")
    real = FakeCv.issue

    def issue(self, iid):
        _user_saves(cid, language="pl", title="An older title")
        return real(self, iid)

    monkeypatch.setattr(FakeCv, "issue", issue)
    monkeypatch.setattr(comics_api, "ComicVine", FakeCv)
    with session_scope() as db:
        comics_api.match(cid, comics_api.MatchIn(issue_id=200702), db, db.scalar(select(User)))
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.language == "pl" and locked_fields(comic) == {"language"}
        assert comic.title == "The Life and Death"  # the user's choice in the dialog fills in full


def test_the_users_own_author_note_is_never_written_over(monkeypatch):
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    with session_scope() as db:
        author = Author(name="Edna Zzmeanwhile")
        db.add(author)
        db.flush()
        aid = author.id

    def ask(settings, info, web):
        with session_scope() as db:
            row = db.get(Author, aid)
            row.bio, row.bio_source = "My own note.", "owner"
        return {"bio": "The AI's note.", "confidence": 0.9}

    monkeypatch.setattr(author_bio, "ask", ask)
    try:
        with session_scope() as db:
            author_bio.run(db, Ctx(), {"author_ids": [aid], "owner": True})
        with session_scope() as db:
            row = db.get(Author, aid)
            assert (row.bio, row.bio_source) == ("My own note.", "owner")
    finally:
        with session_scope() as db:
            db.delete(db.get(Author, aid))


def test_the_users_own_series_description_is_never_written_over(series, monkeypatch):  # noqa: F811
    monkeypatch.setattr(comicvine, "cached_series_summary", lambda db, vol: None)

    def describe(settings, context, what):
        with session_scope() as db:
            for sid in series[:2]:
                row = db.get(Series, sid)
                row.description, row.description_source = "My own text.", "owner"
        return "The AI's text."

    monkeypatch.setattr("app.services.ai.describe", describe)
    with session_scope() as db:
        sd.run(db, Ctx())
    with session_scope() as db:
        assert [(db.get(Series, sid).description, db.get(Series, sid).description_source) for sid in series[:2]] \
            == [("My own text.", "owner")] * 2


def test_an_article_renamed_while_its_pictures_are_fetched_keeps_the_name(lib):  # noqa: F811
    note = lib / "Inbox" / "Harbour.md"
    note.write_text("# Harbour\n\nText. ![x](https://img.example.com/a.png)\n", encoding="utf-8")
    import os
    import time

    os.utime(note, (time.time() - 3600,) * 2)
    from tests.test_articles import _import_inbox

    picture = (200, {"content-type": "image/png"}, png((3, 77, 3)))

    class Renaming(Site):
        def __call__(self, request):
            with session_scope() as other:
                articles.set_title(other, other.scalar(select(Article).where(Article.id == aid)), "My own name")
            return super().__call__(request)

    with session_scope() as db:
        _import_inbox(db)
        a = db.scalar(select(Article).where(Article.title == "Harbour"))
        aid, folder = a.id, Path(a.path)
        db.commit()
        with Renaming({("img.example.com", "/a.png"): picture}).fetcher() as f:
            assert articles.store_pictures(db, a, fetcher=f) == (1, 0)
    record = json.loads((folder / articles.JSON_NAME).read_text(encoding="utf-8"))
    assert record["title"] == "My own name" and record["locked"] == ["title"]
    with session_scope() as db:
        a = db.get(Article, aid)
        assert a.title == "My own name" and a.image_count == 1


def test_an_article_edited_outside_while_its_pictures_are_fetched_keeps_the_edit(lib, monkeypatch):  # noqa: F811
    """The text another program saved meanwhile gets the fetched pictures; a web picture it added stays a link. The file
    lock is free during the fetch and held for the write."""
    import os
    import time

    from app import locks
    from app.services import atomic
    from tests.test_articles import _import_inbox

    note = lib / "Inbox" / "Pier.md"
    note.write_text("# Pier\n\nText. ![x](https://img.example.com/a.png)\n", encoding="utf-8")
    os.utime(note, (time.time() - 3600,) * 2)
    asked, held = [], []

    class Editing(Site):
        def __call__(self, request):
            held.append(locks.FILES_LOCK._is_owned())  # noqa: SLF001
            asked.append(request.url.path)
            text = (folder / articles.MD_NAME).read_text(encoding="utf-8")
            (folder / articles.MD_NAME).write_text(
                text.replace("Text.", "Text I wrote outside.") + "\n![y](https://img.example.com/b.png)\n", encoding="utf-8")
            return super().__call__(request)

    write = atomic.write_bytes

    def writing(path, data, *args, **more):
        if path.name == articles.MD_NAME:
            held.append(locks.FILES_LOCK._is_owned())  # noqa: SLF001
        return write(path, data, *args, **more)

    with session_scope() as db:
        _import_inbox(db)
        a = db.scalar(select(Article).where(Article.title == "Pier"))
        folder = Path(a.path)
        monkeypatch.setattr(atomic, "write_bytes", writing)
        picture = (200, {"content-type": "image/png"}, png((3, 78, 3)))
        with Editing({("img.example.com", "/a.png"): picture, ("img.example.com", "/b.png"): picture}).fetcher() as f:
            assert articles.store_pictures(db, a, fetcher=f) == (1, 1)
        body = articles.body_of(a)
        assert "Text I wrote outside." in body and "](images/001.png)" in body and "](https://img.example.com/b.png)" in body
        assert a.remote_images == 1 and a.image_count == 1 and a.stamp == articles.folder_stamp(folder)
    assert asked == ["/a.png"] and held == [False, True]

    # a job that is stopped while another one moves the files writes nothing
    before = (folder / articles.MD_NAME).read_bytes()
    monkeypatch.setattr(jobs, "ending", lambda ctx: True)
    busy, done = threading.Event(), threading.Event()

    def hold():
        with locks.FILES_LOCK:
            busy.set()
            done.wait(30)

    other = threading.Thread(target=hold)
    other.start()
    busy.wait(5)
    try:
        with session_scope() as db, Site({("img.example.com", "/b.png"): picture}).fetcher() as f, \
                pytest.raises(ValueError, match="Stopped before"):
            articles.store_pictures(db, db.scalar(select(Article).where(Article.title == "Pier")), fetcher=f)
    finally:
        done.set()
        other.join()
    assert (folder / articles.MD_NAME).read_bytes() == before
