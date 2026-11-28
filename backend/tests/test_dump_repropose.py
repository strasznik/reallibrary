"""Dump proposals that kept what an older rule or an older name said.

A. A Dump book the AI named (job ``book_titles_ai``) a minute after the book names pass had asked for its analysis kept
   the pass's slug name in its proposal: ``jobs.queue_dump_analysis`` skips files it asked for in the last hour. The
   renaming jobs now ask through ``jobs.queue_dump_refresh``.
B. Proposals made before the magazine hint (a Linux Magazine EPUB proposed for Books) were never proposed again: the
   job ``dump_repropose`` (once after the update, and Admin -> Tools "Refresh Dump proposals") proposes again every
   ``proposed`` Dump file whose library, series and title were not edited by hand; ``propose`` keeps the rest of the
   manual choices.

Made-up files in the shapes real installs have (no real names)."""

import json
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job, Library, OrganizeItem
from app.services import ai_fill, book_titles, coverage_recalc, dump_repropose, magazines, organizer
from tests.test_file_safety_0_26 import H, _books_lib
from tests.test_magazines import _dump as _propose_file
from tests.test_magazines import _mag_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


def _edited(item) -> set[str]:
    return set(json.loads(item.edited_json or "[]"))


@pytest.fixture
def made(libs, monkeypatch):  # noqa: F811
    """The comics a test adds; the pass and the candidates see only those (the test database is shared)."""
    ids: list[int] = []
    real = dump_repropose.candidates
    monkeypatch.setattr(dump_repropose, "candidates", lambda db: [i for i in real(db) if i in ids])
    with session_scope() as db:
        sidecars = settings_store.get_setting(db, "write_sidecars")
        settings_store.set_setting(db, "write_sidecars", False)
    yield ids
    with session_scope() as db:
        for cid in ids:
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == cid)):
                db.delete(item)
            if (c := db.get(Comic, cid)) is not None:
                if c.path and Path(c.path).exists():
                    Path(c.path).unlink()
                db.delete(c)
        settings_store.set_setting(db, "write_sidecars", sidecars)
        settings_store.set_setting(db, book_titles.AI_ANSWERS, {})
        for job in db.scalars(select(Job).where(Job.type.in_(("dump_analyze", dump_repropose.JOB)),
                                                Job.status.in_(("queued", "running")))):
            job.status = "done"  # never run by a worker in tests
    jobs._analysis_asked.clear()


def _book_row(db, made, lib, name, title, *, series=None, edited=None, proposal=None):
    """A Dump book row with its proposal (``proposal``: the stale series/title it still says)."""
    comic = Comic(path=str(Path(lib.path) / "Books" / name), library_id=lib.id, file_name=name,
                  file_ext=Path(name).suffix, format="book", title=title, series_name=series or title,
                  creators_json=json.dumps({"author": ["Zz Autorka"]}), locked_fields_json="[]")
    db.add(comic)
    db.flush()
    stale = proposal or title
    books = db.scalar(select(Library.id).where(Library.kind == "book", Library.is_dump.is_(False)))
    db.add(OrganizeItem(comic_id=comic.id, library_id=books, series=stale, title=stale, format="book",
                        status="proposed", edited_json=json.dumps(edited or ["book_type_ai"])))
    db.flush()
    made.append(comic.id)
    return comic.id


def _dump_lib(db) -> Library:
    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


# --- a rename by a background job is proposed again at once -------------------------------------------------------

def test_refresh_is_not_held_by_the_hour_wait_of_files_without_a_proposal(made):
    with session_scope() as db:
        cid = _book_row(db, made, _dump_lib(db), "zz-geologia-notatki-zz-autorka-ebookpoint.pdf",
                        "Zz Geologia. Notatki", proposal="Zz geologia notatki")
    asked = jobs.queue_dump_analysis([cid])  # the book names pass asked for it a minute ago
    assert asked is not None
    with session_scope() as db:
        db.get(Job, asked).status = "running"  # ... and its analysis is running (it may have passed the file)
    assert jobs.queue_dump_analysis([cid]) is None  # the wait meant for files without a proposal
    refresh = jobs.queue_dump_refresh([cid])
    assert refresh is not None and refresh != asked
    with session_scope() as db:
        assert cid in json.loads(db.get(Job, refresh).params_json)["comic_ids"]
    assert jobs.queue_dump_refresh([]) is None


def test_ai_name_of_a_dump_book_reaches_its_proposal_after_the_pass_asked(made, monkeypatch):
    """The pass queued the analysis (``_analysis_asked``), the AI named the book
    a minute later, the analysis it asked for left the book out and the Dump card kept "Geologia notatki
    turysty". A title edited by hand stays."""
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    monkeypatch.setattr(book_titles, "ask", lambda settings, comic, known=None, hints=None: {
        "title": "Zz Geologia. Notatki turysty", "series": None, "number": None, "authors": ["Danuta Zorn"],
        "confidence": 0.9})
    slug = "zzgeologia-notatki-turysty-danuta-zorn-ebookpoint"
    with session_scope() as db:
        dump = _dump_lib(db)
        cid = _book_row(db, made, dump, f"{slug}.pdf", "Zzgeologia notatki turysty")
        owner = _book_row(db, made, dump, f"{slug}-kopia.pdf", "Zzgeologia notatki turysty",
                          edited=["book_type_ai", "title"], proposal="Mój własny tytuł")
    jobs.queue_dump_analysis([cid, owner])  # the pass's request
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.type == "dump_analyze", Job.status == "queued")):
            job.status = "done"  # ... and its analysis ran before the AI answered
        out = book_titles.run(db, Ctx(), {"comic_ids": [cid, owner]})
        assert "1 got a name from the AI (1 in the Dump)" in out  # a manually edited title: not asked
    with session_scope() as db:
        waiting = list(db.scalars(select(Job).where(Job.type == "dump_analyze", Job.status == "queued")))
        assert any(cid in json.loads(j.params_json).get("comic_ids", []) for j in waiting)
        # what the queued analysis does for the book: propose
        organizer.propose(db, db.get(Comic, cid))
        organizer.propose(db, db.get(Comic, owner))
        db.flush()
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
        assert (item.series, item.title) == ("Zz Geologia. Notatki turysty",) * 2
        kept = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == owner))
        assert kept.title == "Mój własny tytuł" and "title" in _edited(kept)


def test_book_names_pass_asks_through_the_refresh(made, monkeypatch):
    called = []
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: called.append(list(ids)))
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda ids=None: pytest.fail("the hour wait would drop it"))
    monkeypatch.setattr(book_titles, "dump_candidates", lambda db: [
        (c, i) for c, i in db.execute(select(Comic, OrganizeItem).join(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                                      .where(Comic.id.in_(made))).all()])
    monkeypatch.setattr(book_titles, "library_candidates", lambda db: [])
    monkeypatch.setattr(ai_fill, "ai_available", lambda db: False)
    with session_scope() as db:
        cid = _book_row(db, made, _dump_lib(db), "zzgoniec-mgiel-jan-zz-ebookpoint.epub", "Zzgoniec mgieł. eBook")
    with session_scope() as db:
        book_titles.run_pass(db, Ctx(), {})
    assert called and cid in called[0]


# --- the one-time refresh of stale proposals ----------------------------------------------------------------------

def test_refresh_moves_a_stale_magazine_and_a_stale_name_and_keeps_manual_choices(made, libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        books = _books_lib(db, libs)
        dump = _dump_lib(db)
        # a Linux Magazine EPUB proposed for Books before the magazine hint existed (a typical shape)
        stale, item = _propose_file(db, bookfiles.make_epub(libs / "Dump" / "Books" / "lm137_epub.epub",
                                                            "LinuxMagazine nr 137 4LM0137", ["Zz Redakcja"], year=2025))
        made.append(stale.id)
        item.library_id, item.series, item.title, item.number = books.id, stale.title, stale.title, None
        item.edited_json = json.dumps(["book_type_ai"])
        # "not a magazine": another issue sent back to Books by hand
        mine, own = _propose_file(db, bookfiles.make_epub(libs / "Dump" / "Books" / "lm138_epub.epub",
                                                          "LinuxMagazine nr 138 4LM0138", ["Zz Redakcja"], year=2025))
        made.append(mine.id)
        organizer.update_item(db, own, {"library_id": books.id})
        # the AI's name came after the proposal ; a title typed by hand; a book type picked by hand
        named = _book_row(db, made, dump, "zzbiologia-notatki-zz-autorka-ebookpoint.pdf",
                          "Zz Biologia. Notatki", proposal="Zzbiologia notatki")
        typed = _book_row(db, made, dump, "zzinna-ksiazka-zz-autorka-ebookpoint.pdf", "Zz Inna książka",
                          edited=["title"], proposal="Tytuł ręczny")
        picked = _book_row(db, made, dump, "zzporadnik-zz-autorka-ebookpoint.pdf", "Zz Poradnik",
                           edited=["book_type"])
        db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == picked)).book_type = "zz-typ-reczny"
        queued = _book_row(db, made, dump, "zzwybrana-zz-autorka-ebookpoint.pdf", "Zz Wybrana",
                           proposal="zz stara nazwa")
        db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == queued)).status = "queued"  # being accepted
        ids = (stale.id, mine.id, named, typed, picked, queued)
    with session_scope() as db:
        assert set(dump_repropose.candidates(db)) == {stale.id, named, picked}
        out = dump_repropose.run(db, Ctx(), {})
        assert out.startswith("Dump proposals refreshed: 3 checked, 1 to another library, 1 with another name")
    with session_scope() as db:
        items = {cid: db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid)) for cid in ids}
        it = items[stale.id]
        assert (it.library_id, it.series, it.number) == (mags.id, "Linux Magazine", "137")
        assert magazines.HINT in _edited(it) and magazines.hinted(db, it)  # the card's chip
        assert items[mine.id].library_id == books.id and "library_id" in _edited(items[mine.id])
        assert (items[named].series, items[named].title) == ("Zz Biologia. Notatki",) * 2
        assert items[typed].title == "Tytuł ręczny"
        assert items[picked].book_type == "zz-typ-reczny"
        assert items[queued].title == "zz stara nazwa"  # the accepted proposal stays
        assert dump_repropose.PASS_KEY in settings_store.get_setting(db, "_startup_passes_done")
        again = dump_repropose.run(db, Ctx(), {})
        assert again.startswith("Dump proposals refreshed: 3 checked, 0 to another library, 0 with another name")


def test_refresh_steps_aside_and_resumes_with_the_rest(made, libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        dump = _dump_lib(db)
        ids = [_book_row(db, made, dump, f"zzksiazka-{n}-zz-autorka-ebookpoint.pdf", f"Zz Książka {n}",
                         proposal=f"zz ksiazka {n}") for n in ("jeden", "dwa")]
    ctx = jobs.JobContext(0, dump_repropose.JOB, jobs.TIER_BACKGROUND)
    calls = iter([False, True])
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: next(calls, False))
    with session_scope() as db:
        with pytest.raises(jobs.JobYielded) as stepped:
            dump_repropose.run(db, ctx, {})
    rest = stepped.value.params
    assert rest[jobs.REST_IDS] == [ids[1]] and rest[jobs.DONE_BEFORE]["named"] == 1
    with session_scope() as db:
        assert db.scalar(select(OrganizeItem.title).where(OrganizeItem.comic_id == ids[0])) == "Zz Książka jeden"
        assert db.scalar(select(OrganizeItem.title).where(OrganizeItem.comic_id == ids[1])) == "zz ksiazka dwa"
        ctx2 = jobs.JobContext(0, dump_repropose.JOB, jobs.TIER_BACKGROUND)
        ctx2.done_before = rest[jobs.DONE_BEFORE]
        out = dump_repropose.run(db, ctx2, rest)
        assert out.startswith("Dump proposals refreshed: 2 checked, 0 to another library, 2 with another name")
        assert db.scalar(select(OrganizeItem.title).where(OrganizeItem.comic_id == ids[1])) == "Zz Książka dwa"


def test_startup_queues_the_refresh_once_and_it_can_be_run_by_hand(made):
    from app import main
    from app.main import app
    from tests.test_duplicates_bulk import _client

    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != dump_repropose.PASS_KEY])
        for job in db.scalars(select(Job).where(Job.type == dump_repropose.JOB, Job.status.in_(("queued", "running")))):
            job.status = "done"
    main._dump_repropose_once()
    main._dump_repropose_once()  # one waiting job is enough
    with session_scope() as db:
        waiting = list(db.scalars(select(Job).where(Job.type == dump_repropose.JOB, Job.status == "queued")))
        assert len(waiting) == 1 and waiting[0].priority == jobs.TIER_BACKGROUND
        waiting[0].status = "done"
        settings_store.set_setting(db, "_startup_passes_done", done + [dump_repropose.PASS_KEY])
    main._dump_repropose_once()  # done: never again at startup
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == dump_repropose.JOB, Job.status == "queued")) is None
    res = _client(app, "repropose-admin", admin=True).post("/api/jobs", json={"type": dump_repropose.JOB}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        assert db.get(Job, res.json()["job_id"]).priority == jobs.TIER_OWNER
