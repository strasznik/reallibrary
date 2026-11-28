"""The job
``dump_book_types`` asks the AI again for the type of every Dump book (services/dump_book_types.py), and every AI
prompt that sends the type list says its order is the user's preference. No AI is called: the questions are faked.
Made-up titles."""

import json

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job, OrganizeItem
from app.services import ai, ai_fill, ai_frames, book_classify, book_types, coverage_recalc, dump_book_types, organizer
from tests.test_file_safety_0_26 import H, _admin
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_55_dump_book_type import TYPES, _dump_book

PREFIX = "Zz1117"


class Ctx:
    def __init__(self):
        self.failed = []
        self.total = None

    def update(self, **kw):
        self.total = kw.get("total", self.total)

    def fail_item(self, item, error):
        self.failed.append((item, error))


@pytest.fixture(autouse=True)
def _setup(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "book_types", list(TYPES))
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    real = dump_book_types.candidates
    # other modules' Dump files are not this test's business
    monkeypatch.setattr(dump_book_types, "candidates",
                        lambda db: [it for it in real(db) if it.comic.file_name.startswith(PREFIX)])
    yield
    with session_scope() as db:
        for item in db.scalars(select(OrganizeItem).join(Comic).where(Comic.file_name.like(f"{PREFIX}%"))):
            item.status = "trashed"  # out of every later Dump list


def _answers(table: dict, asked: list):
    def fake(settings, book, types, in_use):
        asked.append(book["file_name"])
        assert types == TYPES and in_use == []
        key = next(k for k in table if k in book["file_name"])
        return {"book_type": table[key], "tags": ["ignored"], "confidence": 0.9}

    return fake


def _item(db, item_id) -> OrganizeItem:
    return db.get(OrganizeItem, item_id)


def _edited(item) -> set:
    return set(json.loads(item.edited_json))


def test_dump_books_get_the_ai_type_never_over_the_owners(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _b, _c, shared_epub = _dump_book(db, libs, f"{PREFIX} Shared Kernel")
        _b, _c, shared_pdf = _dump_book(db, libs, f"{PREFIX} Shared Kernel", pdf=True)
        _b, _c, owner = _dump_book(db, libs, f"{PREFIX} Owner Mind")
        organizer.update_item(db, owner, {"book_type": "Mind"})
        _b, _c, earlier = _dump_book(db, libs, f"{PREFIX} Earlier Ashvale")
        organizer.update_item(db, earlier, {organizer.BOOK_TYPE_AI: "Stories"})
        _b, _c, none = _dump_book(db, libs, f"{PREFIX} Nothing Fits")
        db.commit()
        ids = {"shared_epub": shared_epub.id, "shared_pdf": shared_pdf.id, "owner": owner.id,
               "earlier": earlier.id, "none": none.id}
        assert _item(db, ids["earlier"]).book_type == "Stories"
    asked: list = []
    monkeypatch.setattr(book_classify, "ask_book", _answers(
        {"Shared Kernel": "tech", "Owner Mind": "Tech", "Earlier Ashvale": "Tech", "Nothing Fits": None}, asked))
    ctx = Ctx()
    with session_scope() as db:
        out = dump_book_types.run(db, ctx, {dump_book_types.SINCE: "2000-01-01T00:00:00"})
    assert ctx.total == 4  # books, not files: the EPUB and the PDF of one book are one question
    assert sorted(asked) == sorted([f"{PREFIX} Shared Kernel.epub", f"{PREFIX} Earlier Ashvale.epub",
                                    f"{PREFIX} Nothing Fits.epub"])  # the manually typed book is not asked
    with session_scope() as db:
        for key in ("shared_epub", "shared_pdf"):  # formats share the answer, in the list's spelling, as the AI's
            item = _item(db, ids[key])
            assert item.book_type == "Tech" and organizer.BOOK_TYPE_AI in _edited(item)
            assert "book_type" not in _edited(item)
        owner = _item(db, ids["owner"])
        assert owner.book_type == "Mind" and "book_type" in _edited(owner)  # untouched
        earlier = _item(db, ids["earlier"])
        assert earlier.book_type == "Tech" and organizer.BOOK_TYPE_AI in _edited(earlier)  # the AI's type refreshed
        none = _item(db, ids["none"])
        assert none.book_type is None and organizer.BOOK_TYPE_AI not in _edited(none)  # null: still untyped
        assert all(_item(db, i).book_type_asked_at is not None for i in ids.values())
        # a proposal pass keeps the AI's type (the card shows the "AI" hint, the accept applies it as before)
        organizer.propose(db, _item(db, ids["shared_epub"]).comic)
        assert _item(db, ids["shared_epub"]).book_type == "Tech"
    assert "3 books asked" in out and "2 got a type" in out and "1 replaced an earlier AI type" in out and "1 typed by the owner" in out


def test_unsure_answer_changes_nothing(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _b, _c, item = _dump_book(db, libs, f"{PREFIX} Unsure Tome")
        db.commit()
        item_id = item.id
    monkeypatch.setattr(book_classify, "ask_book",
                        lambda s, book, types, in_use: {"book_type": "Tech", "tags": [], "confidence": 0.1})
    with session_scope() as db:
        dump_book_types.run(db, Ctx(), {dump_book_types.SINCE: "2000-01-01T00:00:00"})
    with session_scope() as db:
        assert _item(db, item_id).book_type is None


def test_a_restart_resumes_and_a_new_run_asks_again(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        for name in ("Alpha", "Beta", "Gamma"):
            _dump_book(db, libs, f"{PREFIX} Resume {name}")
        db.commit()
    params = {dump_book_types.SINCE: "2000-01-01T00:00:00"}

    class Crash(Exception):
        pass

    asked: list = []

    def crashing(settings, book, types, in_use):
        if len(asked) == 1:
            raise Crash  # the application died while the AI answered about the second book
        asked.append(book["file_name"])
        return {"book_type": "Tech", "tags": [], "confidence": 0.9}

    monkeypatch.setattr(book_classify, "ask_book", crashing)
    with session_scope() as db, pytest.raises(Crash):
        dump_book_types.run(db, Ctx(), params)
    assert asked == [f"{PREFIX} Resume Alpha.epub"]
    asked.clear()
    monkeypatch.setattr(book_classify, "ask_book", _answers({"Resume": "Mind"}, asked))
    with session_scope() as db:  # AUTO_RESUME runs it again with the same params: the first book is done
        dump_book_types.run(db, Ctx(), params)
    assert asked == [f"{PREFIX} Resume Beta.epub", f"{PREFIX} Resume Gamma.epub"]
    asked.clear()
    with session_scope() as db:  # the same run once more: nothing left (idempotent)
        dump_book_types.run(db, Ctx(), params)
    assert asked == []
    queued: list = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **k: queued.append((t, p, k)) or 7)
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.type == dump_book_types.JOB, Job.status.in_(("queued", "running")))):
            job.status = "done"
        db.commit()
        assert dump_book_types.queue(db) == 7  # a new run by hand: asks every book again
        (job_type, new_params, kw), = queued
        assert job_type == "dump_book_types" and kw == {"by_owner": True}
    with session_scope() as db:
        dump_book_types.run(db, Ctx(), new_params)
    assert len(asked) == 3


def test_steps_aside_for_the_owners_ai_request(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _dump_book(db, libs, f"{PREFIX} Waiting Owner")
        db.commit()
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: True)
    monkeypatch.setattr(book_classify, "ask_book", lambda *a: pytest.fail("asked while a user waits"))
    queued: list = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **k: queued.append((t, p, k)) or 8)
    with session_scope() as db:
        out = dump_book_types.run(db, Ctx(), {dump_book_types.SINCE: "2000-01-01T00:00:00"})
    assert out.startswith(dump_book_types.YIELDED)
    (job_type, params, kw), = queued
    assert job_type == "dump_book_types" and params[dump_book_types.SINCE] == "2000-01-01T00:00:00"
    assert kw["by_owner"] is True


def test_job_registration_and_endpoint(libs, monkeypatch):  # noqa: F811
    t = "dump_book_types"
    assert t in jobs.AI_LANE and t in jobs.OWNER_AI_TYPES and t in jobs.AUTO_RESUME and t in jobs.HANDLERS
    assert t not in jobs.BACKGROUND_AI_JOBS and t not in jobs.FILE_CHANGING and t in jobs.JOB_LABELS
    assert jobs.tier_for(t) == jobs.TIER_OWNER
    queued: list = []
    monkeypatch.setattr(jobs, "enqueue", lambda job, p=None, **k: queued.append((job, p, k)) or 9)
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.type == t, Job.status.in_(("queued", "running")))):
            job.status = "done"
    client = _admin()
    r = client.post("/api/admin/book-types/classify-dump", headers=H)
    assert r.status_code == 200 and r.json() == {"job_id": 9}, r.text
    mine = [q for q in queued if q[0] == t]  # the app's start queues jobs of its own
    assert len(mine) == 1 and dump_book_types.SINCE in mine[0][1] and mine[0][2] == {"by_owner": True}
    assert "dump_classify" in client.get("/api/book-types").json()
    with session_scope() as db:
        settings_store.set_setting(db, "book_types", [])
    assert client.post("/api/admin/book-types/classify-dump", headers=H).status_code == 400


# --- the list's order is the user's preference, in every prompt that sends the list --------------------------------

def test_every_prompt_with_the_type_list_carries_the_order_rule(libs, monkeypatch):  # noqa: F811
    rule = book_types.ORDER_RULE
    assert "order of preference" in rule and "earliest" in rule
    sent: dict = {}

    def fake_ask(settings, prompt, cover, system=None, schema=None):
        sent["classify"] = system
        return {"book_type": None, "tags": [], "confidence": 0}

    monkeypatch.setattr(ai, "_ask", fake_ask)
    book_classify.ask_book({"ai_provider": "local"}, {"file_name": "x.epub"}, TYPES, [])
    assert rule in sent["classify"]

    def fake_web(settings, prompt, cover, system, schema, plan):
        sent.setdefault("web", []).append((prompt, system))
        return {}

    monkeypatch.setattr(ai, "_ask_web", fake_web)
    ai_frames.ask({"ai_provider": "local"}, {"files": [], "book_types": TYPES}, ["book"])
    ai_frames.ask({"ai_provider": "local"}, {"files": [], "book_types": TYPES, "batch": 2}, ["book"])
    assert all(rule in system for _prompt, system in sent["web"])
    assert rule in ai.book_prompt()  # ai.suggest for a book: the prompt starts with book_prompt()


def test_an_owner_pick_made_while_the_ai_answers_wins(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _b, _c, epub = _dump_book(db, libs, f"{PREFIX} Race Novel")
        _b, _c, pdf = _dump_book(db, libs, f"{PREFIX} Race Novel", pdf=True)
        db.commit()
        epub_id, pdf_id = epub.id, pdf.id

    def owner_meanwhile(settings, book, types, in_use):
        with session_scope() as other:  # a manual Dump edit, from a request
            organizer.update_item(other, other.get(OrganizeItem, pdf_id), {"book_type": "Mind"}, propagate=False)
        return {"book_type": "Tech", "tags": [], "confidence": 0.9}

    monkeypatch.setattr(book_classify, "ask_book", owner_meanwhile)
    with session_scope() as db:
        dump_book_types.run(db, Ctx(), {dump_book_types.SINCE: "2000-01-01T00:00:00"})
    with session_scope() as db:
        assert _item(db, pdf_id).book_type == "Mind"
        assert _item(db, epub_id).book_type is None  # the AI's answer is dropped for the whole book
