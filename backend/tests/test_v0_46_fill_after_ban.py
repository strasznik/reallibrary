"""0.46: the comics the AI filled alone while ComicVine was unavailable (``cv_pending``
as 0.46 came in, ``web_recheck``) get one AI + web search question for their EMPTY fields (job ``fill_after_ban``)
instead of the ComicVine pass. Only empty, unlocked fields are written; the marks are cleared after the answer; the
job uses its own share of the web-search budget and waits for the next day when it is used up; ComicVine is never
asked. No AI or ComicVine is called: step 1 is ``ai._send`` and step 2 ``httpx.post`` (the 0.43 ``web`` fixture),
any other HTTP request is counted and refused. Made-up names only."""

import json
import time

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update

from app import jobs, main, migrations, settings_store
from app.api import admin
from app.db import get_engine, session_scope
from app.models import AiUsage, Comic, Job, Setting, User, utcnow
from app.services import ai, fill_after_ban, health, web_search
from tests.test_ai_comicvine import Ctx
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_43_web_search import web  # noqa: F401 (fixture)

SERIES = {"series": "Banfill Saga", "number": "3"}


@pytest.fixture
def after_ban(monkeypatch, web):  # noqa: F811
    """The web provider of the 0.43 fixture (Azure, web search on and tested; daily budget 50 = a share of 10 for
    this job), ComicVine settings switched on (the job must ignore them), every other HTTP request counted and
    refused, the AI's step-1 calls counted; only this test's comics are marked."""
    other: list = []
    sends: list = []
    real_send = ai._send

    def counted_send(*a, **kw):
        sends.append(1)
        return real_send(*a, **kw)

    def refuse(*a, **kw):
        other.append(a[:2])
        raise httpx.ConnectError("no network in tests")

    monkeypatch.setattr(ai, "_send", counted_send)
    with session_scope() as db:  # other tests leave AI jobs queued in the shared database: only this test's count
        baseline = db.scalar(select(func.max(Job.id))) or 0

    def other_ai_waiting(db) -> bool:
        return db.scalar(select(Job.id).where(Job.type.in_(fill_after_ban.YIELD_TO), Job.status == "queued",
                                              Job.id > baseline).limit(1)) is not None

    monkeypatch.setattr(fill_after_ban, "other_ai_waiting", other_ai_waiting)
    monkeypatch.setattr(httpx, "get", refuse)
    monkeypatch.setattr(httpx.Client, "send", refuse)
    with session_scope() as db:
        db.execute(update(Comic).values(web_recheck=False))
        db.execute(delete(Job).where(Job.type.in_((fill_after_ban.JOB, "dump_frame_ai"))))
        db.execute(delete(Job).where(Job.type == "ai_fill", Job.id > baseline))
        settings_store.set_setting(db, "comicvine_api_key", "banfill-key-000001")
        settings_store.set_setting(db, "comicvine_auto", True)
        settings_store.set_setting(db, fill_after_ban.DUE, None)
    web.update(other=other, sends=sends, made=[])
    yield web
    with session_scope() as db:
        db.execute(update(Comic).values(web_recheck=False, cv_pending=False).where(Comic.id.in_(web["made"])))
        db.execute(delete(Job).where(Job.type.in_((fill_after_ban.JOB, "dump_frame_ai"))))
        db.execute(delete(Job).where(Job.type == "ai_fill", Job.id > baseline))
        settings_store.set_setting(db, "comicvine_api_key", "")
        settings_store.set_setting(db, fill_after_ban.DUE, None)


def _marked(libs, state, name: str, **fields) -> int:  # noqa: F811
    """A comic as the ban left it: filled by the AI alone (status "ai"), marked cv_pending and web_recheck."""
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Banfill Saga" / name))
        c.series_name, c.number, c.number_value, c.format = "Banfill Saga", "3", 3.0, "issue"
        c.meta_status, c.meta_source, c.cv_pending, c.web_recheck = "ai", "ai:old", True, True
        c.title, c.year, c.publisher_name, c.summary = None, 2001, "Old Press", "Kept text."
        c.creators_json = json.dumps({"writer": ["Wanda Writer"]})
        for k, v in fields.items():
            setattr(c, k, v)
        db.commit()
        state["made"].append(c.id)
        return c.id


def _run() -> str:
    return jobs.HANDLERS[fill_after_ban.JOB](Ctx(), {})


def test_only_empty_fields_are_written_and_the_web_sources_kept(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) empty.cbz", summary=None)
    # step 1 knows other values for filled fields (never taken) and an artist; it leaves the title and the summary
    # empty: the summary asks for the web step, which then fills the title too
    after_ban["first"] = SERIES | {"title": None, "year": 1999, "publisher": "Other Press", "summary": None,
                                   "writer": ["Someone Else"], "artist": ["Arty Artist"], "confidence": 0.8}
    after_ban["second"] = SERIES | {"title": "The Web Title", "year": 1998, "publisher": "Web Press",
                                    "summary": "Web text.", "writer": [], "artist": ["Web Artist"],
                                    "confidence": 0.9}
    msg = _run()
    assert "1 filled" in msg and "1 with web sources" in msg
    assert len(after_ban["posts"]) == 1  # the summary was empty: one web step
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.title, c.summary) == ("The Web Title", "Web text.")
        assert (c.year, c.publisher_name) == (2001, "Old Press")
        creators = json.loads(c.creators_json)
        assert creators["writer"] == ["Wanda Writer"] and creators["artist"] == ["Arty Artist"]
        assert c.cv_pending is False and c.web_recheck is False
        assert c.series_name == "Banfill Saga" and c.number == "3"
        stored = json.loads(c.web_sources_json)
        assert stored["fields"] == ["title", "summary"] and stored["sources"][0]["url"].startswith("https://")


def test_an_empty_title_alone_does_not_search(libs, after_ban):  # noqa: F811
    """The title is not a trigger of the web step (it would cost hundreds of searches for little); the AI's own
    title is still written."""
    assert "title" not in fill_after_ban.TRIGGER and "title" in fill_after_ban.FIELDS
    given = _marked(libs, after_ban, "Banfill Saga 003 (2001) titled.cbz")
    after_ban["first"] = SERIES | {"title": "The AI Title", "confidence": 0.8}
    after_ban["second"] = SERIES | {"title": "The Web Title", "confidence": 0.9}
    _run()
    assert after_ban["posts"] == []
    with session_scope() as db:
        c = db.get(Comic, given)
        assert c.title == "The AI Title" and c.web_sources_json is None
        assert c.cv_pending is False and c.web_recheck is False
    left = _marked(libs, after_ban, "Banfill Saga 003 (2001) untitled.cbz")
    after_ban["first"] = SERIES | {"title": None, "confidence": 0.8}
    assert "1 unsure or nothing new" in _run()
    assert after_ban["posts"] == []  # no search for the title alone
    with session_scope() as db:
        c = db.get(Comic, left)
        assert c.title is None and c.web_recheck is False  # answered: not asked again


def test_the_web_step_is_aimed_at_the_empty_fields_only(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) aimed.cbz", title="Has A Title",
                  creators_json=json.dumps({"writer": ["Wanda Writer"], "artist": ["Arty Artist"]}), summary=None)
    with session_scope() as db:
        assert fill_after_ban.targets(db.get(Comic, cid)) == ["summary"]
    # the first answer misses the title and the year (filled on the comic): no search for them
    after_ban["first"] = SERIES | {"title": None, "year": None, "publisher": None, "summary": "AI text.",
                                   "writer": [], "artist": [], "confidence": 0.8}
    _run()
    assert after_ban["posts"] == []
    with session_scope() as db:
        assert db.get(Comic, cid).summary == "AI text."


def test_locked_and_owner_edited_fields_are_untouched(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) locked.cbz", year=None, creators_json="{}",
                  locked_fields_json=json.dumps(["title", "creators"]))
    with session_scope() as db:
        assert fill_after_ban.targets(db.get(Comic, cid)) == ["year"]
    after_ban["first"] = SERIES | {"title": "AI Title", "year": None, "publisher": None, "summary": None,
                                   "writer": ["AI Writer"], "artist": ["AI Artist"], "confidence": 0.8}
    after_ban["second"] = SERIES | {"title": "Web Title", "year": 2004, "publisher": None, "summary": None,
                                    "writer": ["Web Writer"], "artist": [], "confidence": 0.9}
    _run()
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.year == 2004
        assert c.title is None and json.loads(c.creators_json) == {}  # locked by the user: never written
        assert c.publisher_name == "Old Press" and c.summary == "Kept text."
        assert json.loads(c.web_sources_json)["fields"] == ["year"]
        assert c.cv_pending is False and c.web_recheck is False


def test_an_unsure_answer_clears_the_marks_and_keeps_the_status(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) unsure.cbz")
    after_ban["first"] = SERIES | {"title": "Guess", "confidence": 0.1}
    after_ban["second"] = SERIES | {"title": "Web Guess", "confidence": 0.2}
    msg = _run()
    assert "1 unsure or nothing new" in msg
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.title is None and (c.meta_status, c.meta_source) == ("ai", "ai:old")
        assert c.cv_pending is False and c.web_recheck is False  # answered: not asked again
    assert _run().endswith("(of 0)")  # nothing left to ask


def test_a_comic_with_no_empty_field_is_not_asked(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) full.cbz", title="Full",
                  creators_json=json.dumps({"writer": ["Wanda Writer"], "artist": ["Arty Artist"]}))
    msg = _run()
    assert "1 with no empty field" in msg and after_ban["sends"] == [] and after_ban["posts"] == []
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_pending is False and c.web_recheck is False


def test_no_comicvine_request_is_made(libs, after_ban):  # noqa: F811
    _marked(libs, after_ban, "Banfill Saga 003 (2001) nocv.cbz", year=None, publisher_name=None)
    after_ban["first"] = SERIES | {"title": None, "year": None, "publisher": None, "summary": None,
                                   "confidence": 0.8}
    after_ban["second"] = SERIES | {"title": "T", "year": 2001, "publisher": "Web Press", "confidence": 0.9}
    _run()
    assert after_ban["other"] == []  # ComicVine (httpx.get / a client) never asked, though its settings are on
    assert [p["url"].rsplit("/", 1)[1] for p in after_ban["posts"]] == ["responses"]


def test_the_job_uses_its_own_budget_share(libs, after_ban):  # noqa: F811
    assert web_search.JOB_SHARES[fill_after_ban.JOB] == 0.1  # 0.46: 0.2 -> 0.1
    _marked(libs, after_ban, "Banfill Saga 003 (2001) share.cbz", summary=None)
    after_ban["first"] = SERIES | {"summary": None, "confidence": 0.8}
    after_ban["second"] = SERIES | {"summary": "Shared.", "confidence": 0.9}
    _run()
    with session_scope() as db:
        rows = list(db.scalars(select(AiUsage)))
        assert rows and {r.job for r in rows} == {fill_after_ban.JOB}
        assert sum(r.web_searches or 0 for r in rows) == 1
        assert web_search.budget_left(db, fill_after_ban.JOB)  # 1 of 5 (50 x 0.1)
        db.add(AiUsage(at=utcnow(), provider_id="azure", provider_kind="openai", ok=True, web_searches=4,
                       job=fill_after_ban.JOB))
        db.commit()
        assert not web_search.budget_left(db, fill_after_ban.JOB)
        assert web_search.budget_left(db, "dump_publishers")  # the rest of the day's budget is not its


def _use_share(n: int = 10) -> None:
    with session_scope() as db:
        db.add(AiUsage(at=utcnow(), provider_id="azure", provider_kind="openai", ok=True, web_searches=n,
                       job=fill_after_ban.JOB))


def test_it_stops_and_comes_back_the_next_day_when_its_share_is_used(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) budget.cbz")
    _use_share()
    msg = _run()
    assert msg.startswith("Waiting: Today's web searches for this job are used up")
    assert after_ban["sends"] == []  # never asked without the web
    with session_scope() as db:
        assert db.get(Comic, cid).web_recheck is True
        due = fill_after_ban.due_at(db)
        assert due == fill_after_ban.next_day() and due > time.time()
    assert fill_after_ban.queue_if_due(now=due - 60) is None  # not before its time
    assert fill_after_ban.queue_if_due(now=due + 60) is None  # nor while the share is still used (same day)
    with session_scope() as db:
        db.execute(delete(AiUsage))  # the next day: nothing used yet
    job_id = fill_after_ban.queue_if_due(now=due + 60)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.type == fill_after_ban.JOB and job.status == "queued"
        assert fill_after_ban.due_at(db) is None
    assert fill_after_ban.queue_if_due(now=due + 120) is None  # queued once


def test_an_answer_whose_web_step_the_budget_skipped_is_held_back(libs, after_ban, monkeypatch):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) race.cbz", summary=None)
    after_ban["first"] = SERIES | {"summary": None, "confidence": 0.8, "artist": ["Late Artist"]}
    # the job's own check still sees room, the web step a moment later does not (the last search went elsewhere)
    monkeypatch.setattr(web_search, "reserve", lambda job=None, want=web_search.PER_CALL: 0)  # 0.46: atomic
    msg = _run()
    assert msg.startswith("Waiting:") and after_ban["posts"] == []
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.web_recheck is True and c.cv_pending is True and json.loads(c.creators_json).get("artist") is None
        assert fill_after_ban.due_at(db) == fill_after_ban.next_day()


def test_without_a_provider_that_can_search_it_waits(libs, after_ban):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) noweb.cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [web_search_off()])
    assert _run().startswith("Waiting: No switched-on AI provider can search the web")
    assert after_ban["sends"] == []
    with session_scope() as db:
        assert db.get(Comic, cid).web_recheck is True
        assert fill_after_ban.why_not(db) == fill_after_ban.NO_WEB
    assert fill_after_ban.queue_if_due() is None  # waits until a provider can search


def web_search_off() -> dict:
    from tests.test_v0_43_web_search import AZURE

    return AZURE | {"web_search": False}


@pytest.mark.parametrize("other", ["dump_frame_ai", "ai_fill"])
def test_it_steps_aside_for_the_owners_ai_request(libs, after_ban, other):  # noqa: F811
    _marked(libs, after_ban, f"Banfill Saga 003 (2001) yield {other}.cbz")
    jobs.enqueue(other, {"frame": "x"} if other == "dump_frame_ai" else {}, dedupe=False)  # a row of this test
    msg = _run()
    assert msg.startswith(fill_after_ban.YIELDED) and after_ban["sends"] == []
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == fill_after_ban.JOB, Job.status == "queued"))


def test_the_job_is_registered_on_the_ai_lane():
    t = fill_after_ban.JOB
    assert jobs.lane_of(t) == "ai" and t in jobs.AUTO_RESUME and t in jobs.JOB_LABELS
    assert t not in jobs.FILE_CHANGING and jobs.tier_for(t) == jobs.TIER_BACKGROUND


def test_the_migration_marks_the_ban_comics_and_queues_the_job_once(libs, after_ban, monkeypatch):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) migrate.cbz", web_recheck=False)
    with session_scope() as db:
        db.execute(delete(Setting).where(Setting.key == migrations.FILL_AFTER_BAN_MIGRATION))
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != "fill_after_ban"])
    migrations.run(get_engine())
    with session_scope() as db:
        assert db.get(Comic, cid).web_recheck is True
        db.get(Comic, cid).web_recheck = False  # the marker keeps a second run from marking again
    migrations.run(get_engine())
    with session_scope() as db:
        assert db.get(Comic, cid).web_recheck is False
        db.get(Comic, cid).web_recheck = True
    # 0.46: no provider can search: no job row at all (it would end "done" at once), the wait
    # goes to the scheduler, which queues the job as soon as one can
    monkeypatch.setattr("app.services.ai_fill.providers_for", lambda db: [])
    main._fill_after_ban_once()
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == fill_after_ban.JOB)) is None
        assert fill_after_ban.due_at(db) is not None
        assert "fill_after_ban" in settings_store.get_setting(db, "_startup_passes_done")
    assert fill_after_ban.queue_if_due() is None  # still none that can search
    monkeypatch.undo()
    main._fill_after_ban_once()  # once: nothing more from the start
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == fill_after_ban.JOB)) is None
    assert fill_after_ban.queue_if_due() is not None
    main._fill_after_ban_once()
    with session_scope() as db:
        assert len(list(db.scalars(select(Job.id).where(Job.type == fill_after_ban.JOB)))) == 1
        assert fill_after_ban.due_at(db) is None
    # a fresh start that can ask: queued at once
    with session_scope() as db:
        db.execute(delete(Job).where(Job.type == fill_after_ban.JOB))
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != "fill_after_ban"])
    main._fill_after_ban_once()
    with session_scope() as db:
        assert len(list(db.scalars(select(Job.id).where(Job.type == fill_after_ban.JOB)))) == 1


def test_the_diagnostics_row_and_its_button(libs, after_ban):  # noqa: F811
    _marked(libs, after_ban, "Banfill Saga 003 (2001) diag.cbz")
    with session_scope() as db:
        row = next(c for c in health.run_checks(db) if c["key"] == "fill_after_ban")
        assert row["title"] == "Comics filled AI-alone while ComicVine was unavailable, waiting for a web check"
        assert row["count"] == 1 and row["detail"] == "1" and row["job"] is None and row["reason"] is None
        user = db.scalar(select(User))
        job_id = admin.queue_fill_after_ban(db, user)["job_id"]
        assert admin.queue_fill_after_ban(db, user)["job_id"] == job_id  # one job, not two
        job = db.get(Job, job_id)
        assert job.type == fill_after_ban.JOB and job.status == "queued"
        assert next(c for c in health.run_checks(db) if c["key"] == "fill_after_ban")["job"] == "queued"
    _use_share()
    with session_scope() as db, pytest.raises(HTTPException) as exc:
        admin.queue_fill_after_ban(db, db.scalar(select(User)))
    assert exc.value.status_code == 409 and "used up" in exc.value.detail
    with session_scope() as db:
        db.execute(update(Comic).values(web_recheck=False).where(Comic.id.in_(after_ban["made"])))
    with session_scope() as db:
        assert not [c for c in health.run_checks(db) if c["key"] == "fill_after_ban"]  # nothing waits: no row


def test_only_the_documented_fields_are_written_never_a_month_or_isbn():
    """0.46: ``fill_after_ban.apply`` writes FIELDS only; ai_fill.apply alone would take a month."""
    from app.models import Comic as C

    comic = C(file_name="x.cbz", path="/nowhere/x.cbz", creators_json="{}", meta_status="ai", meta_source="ai:old")
    data = {"title": "T", "year": 2001, "month": 7, "publisher": None, "summary": None, "writer": [], "artist": [],
            "isbn": "9780000000002", "confidence": 0.9}
    filled = fill_after_ban.apply(None, comic, data, "p")
    assert filled == ["title", "year"] and comic.month is None and not comic.isbn
