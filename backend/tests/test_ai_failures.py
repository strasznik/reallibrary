"""An item the AI refuses, or answers with nothing usable, is not asked about at every run (services/ai_failures.py):
twice, then automatic work leaves it alone for a month, or until its data or the switched-on providers change; three
unusable answers in a row speak of the model, so those wait a day. Every question sent counts towards a job's daily
limit. What the user starts by hand always asks. No AI is called. Made-up names only."""

import json
import time
from datetime import timedelta

import pytest
from sqlalchemy import delete, select, update

from app import jobs, settings_store
from app.db import session_scope
from app.models import AiFailure, Author, Comic, utcnow
from app.services import (ai, ai_failures, ai_fill, author_bio, book_authors, dump_kind_check, dump_publishers,
                          fill_after_ban, run_check, series_describe as sd)
from app.services.ai import AIError, Declined, ProviderChain, ProviderUnavailable
from tests.test_dump_kind_evidence import (_dump, _forget_rows, _novel, _propose,  # noqa: F401 (fixture)
                                           _run as run_kind_check, _setup_sources)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_43_dump_publishers import MOCK, _frame
from tests.test_v0_43_web_search import web  # noqa: F401 (fixture)
from tests.test_v0_46_fill_after_ban import _marked, after_ban  # noqa: F401 (fixture)
from tests.test_v0_47_content_filter import ANSWER, AZURE, _completion, _pending, _providers, _resp, posts  # noqa: F401
from tests.test_v0_50_run_check import _frame as _run_frame, ai as run_ai  # noqa: F401 (fixture)
from tests.test_v0_53_series_describe import series  # noqa: F401 (fixture)
from tests.test_v0_56_authors_cycles import _book

JUNK = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "I would rather not."}}]}
P1 = [{"_provider_id": "p1", "_provider_label": "p1", "ai_provider": "local", "ai_model": "m"}]


class Ctx:
    job_id = 0

    def __init__(self, tier: int | None = None):
        self.failed = []
        if tier is not None:
            self.tier = tier

    def update(self, **_kw): ...

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    with session_scope() as db:
        db.execute(delete(AiFailure))
    monkeypatch.setattr(ai_failures, "_last_recheck", 0.0)
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    yield
    with session_scope() as db:
        db.execute(delete(AiFailure))
        db.execute(update(Comic).where(Comic.meta_status == "pending").values(meta_status="matched"))


def _row(job: str, item) -> AiFailure | None:
    with session_scope() as db:
        return db.get(AiFailure, (job, str(item)))


# --- the memory itself ------------------------------------------------------------------------------------------

def _tries(db, job="author_bio"):
    return ai_failures.Tries(db, job, ProviderChain(P1))


def _fail(db, tries, item, exc) -> bool:
    tries.chain.failed(exc)
    sent = tries.failed(db, item, exc)
    tries.chain.end_detour()
    return sent


def test_twice_then_left_alone_for_a_month_and_an_answer_forgets():
    with session_scope() as db:
        tries = _tries(db, "made_up")
        assert _fail(db, tries, 7, Declined()) is True
        assert ai_failures.ready(db, "made_up", [7, 8, 9]) == [8, 9, 7]  # asked again, after the others
        _fail(db, tries, 7, Declined())
        assert ai_failures.ready(db, "made_up", [7, 8, 9]) == [8, 9]
        assert ai_failures.ready(db, "another_job", [7]) == [7]
        assert list(db.scalars(ai_failures.resting_ids("made_up"))) == [7]
        row = db.get(AiFailure, ("made_up", "7"))
        assert timedelta(days=29) < row.until - utcnow() <= timedelta(days=30) and row.error == ai.DECLINED_MESSAGE
        row.until = utcnow() - timedelta(minutes=1)  # the month is over
        db.commit()
        assert ai_failures.ready(db, "made_up", [7, 8]) == [8, 7]
        _tries(db, "made_up").answered(db, 7)
        assert db.get(AiFailure, ("made_up", "7")) is None


def test_a_provider_out_of_reach_is_nobodys_failure():
    with session_scope() as db:
        tries = _tries(db, "made_up")
        for _ in range(3):
            assert _fail(db, tries, 7, ProviderUnavailable("down")) is False
    assert _row("made_up", 7) is None


def test_three_unusable_answers_in_a_row_speak_of_the_model():
    with session_scope() as db:
        tries = _tries(db, "made_up")
        for item in (1, 2, 3, 1, 2):
            _fail(db, tries, item, AIError("The model returned invalid JSON"))
        rows = {r.item: r for r in db.scalars(select(AiFailure).where(AiFailure.job == "made_up"))}
        assert rows["3"].until is None
        assert all(rows[i].until - utcnow() < timedelta(days=1, minutes=1) for i in ("1", "2"))


def test_changed_data_another_provider_or_a_gone_item_ends_the_wait(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: list(P1))
    with session_scope() as db:
        made = [import_file(db, make_cbz(libs / "Comics" / "Failed" / f"Failed Made-up 00{i}.cbz")).id for i in (1, 2)]
        db.commit()
        for cid in (*made, 99_000_001):
            for _ in range(2):
                _fail(db, _tries(db, "ai_fill"), cid, Declined())
        assert ai_failures.ready(db, "ai_fill", made) == []
    assert ai_failures.recheck(now=10_000) == 1  # the comic that is gone
    with session_scope() as db:
        db.get(Comic, made[0]).title = "A title the user typed"
    assert ai_failures.recheck(now=10_100) == 0  # once an hour
    assert ai_failures.recheck(now=20_000) == 1
    assert _row("ai_fill", made[0]) is None and _row("ai_fill", made[1]) is not None
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: P1 + [P1[0] | {"_provider_id": "p2"}])
    assert ai_failures.recheck(now=30_000) == 1
    # a failure long ago does not add up with today's
    with session_scope() as db:
        _fail(db, _tries(db, "ai_fill"), made[0], Declined())
        db.get(AiFailure, ("ai_fill", str(made[0]))).at = utcnow() - timedelta(days=40)
        db.commit()
        _fail(db, _tries(db, "ai_fill"), made[0], Declined())
        assert db.get(AiFailure, ("ai_fill", str(made[0]))).until is None


# --- the jobs ---------------------------------------------------------------------------------------------------

def test_the_ai_fill_asks_twice_and_gets_on_with_the_others(libs, posts):  # noqa: F811
    """Three comics the model answers with no JSON stood first at every run and stopped it."""
    _providers(AZURE)
    posts["answer"] = lambda who, cover, text: _resp(200, JUNK if "Junk Made-up" in text else _completion(ANSWER))
    ids = _pending(libs, [f"Junk Made-up 00{i} (1995)" for i in (1, 2, 3)]
                   + [f"Good Made-up 00{i} (1995)" for i in (1, 2)])
    for _ in range(5):
        jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        assert [db.get(Comic, i).meta_source for i in ids[3:]] == ["ai:azure"] * 2
    asked = [text for _, _, text in posts["posts"] if "Junk Made-up" in text]
    assert len(asked) == 6  # each one twice
    # the user's own run (Jobs -> Retry) asks about every comic
    jobs.HANDLERS["ai_fill"](Ctx(tier=2), {})
    assert len([t for _, _, t in posts["posts"] if "Junk Made-up" in t]) == 9


def test_a_fill_with_only_left_alone_comics_is_not_queued(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE)
    posts["answer"] = lambda who, cover, text: _resp(200, JUNK)
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.meta_status.in_(("pending", "unmatched", "ai_wait")))
                   .values(meta_status="matched"))
        settings_store.set_setting(db, "auto_ai_fill", True)
    _pending(libs, ["Lonely Made-up 001 (1995)"])
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t))
    for expected in (["ai_fill"], ["ai_fill"], []):
        queued.clear()
        with session_scope() as db:
            jobs._follow_up(db, changed=False)
        assert [q for q in queued if q == "ai_fill"] == expected
        jobs.HANDLERS["ai_fill"](Ctx(), {})


def test_author_notes_count_every_question_and_leave_the_refused_alone(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: list(P1))
    asked = []

    def ask(settings, info, web):
        asked.append(info["author"])
        raise Declined()

    monkeypatch.setattr(author_bio, "ask", ask)
    with session_scope() as db:
        others = list(db.scalars(select(Author).where(Author.bio_source.is_(None))))
        for a in others:
            a.bio_source = "none"
        _book(db, libs, "Zzrefused", "Zz Refused Bio", ["Refused Zzauthor"])
        db.commit()
        book_authors.sync_all(db)
        author = book_authors.of_name(db, "Refused Zzauthor")
        assert author is not None and author_bio.waiting_count(db) == 1
        settings_store.set_setting(db, author_bio.USED, None)
        settings_store.set_setting(db, author_bio.DAILY, 20)
        db.commit()
        for _ in range(4):
            author_bio.run(db, Ctx())
        assert asked == ["Refused Zzauthor"] * 2 and author_bio.used_today(db) == 2
        assert author_bio.waiting_count(db) == 0
        author_bio.run(db, Ctx(), {"author_ids": [author.id], "owner": True})  # "Write with AI"
        assert len(asked) == 3 and author_bio.used_today(db) == 2
        author_bio.run(db, Ctx(tier=2))  # "Retry failed items" of a background run
        assert len(asked) == 4
        for a in (*others, author):
            a.bio_source = None if a is not author else "none"


def test_a_series_the_ai_cannot_describe_is_not_asked_every_minute(series, monkeypatch):  # noqa: F811
    asked = []

    def describe(settings, context, what):
        asked.append(context["series"])
        if context["series"] == "Zz053 Plain":
            raise AIError("The model returned invalid JSON")
        return "A made-up description."

    monkeypatch.setattr("app.services.comicvine.cached_series_summary", lambda db, vol: None)
    monkeypatch.setattr("app.services.ai.describe", describe)
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: 7)
    runs, now = 0, time.time()
    clock = {"now": now}
    monkeypatch.setattr(sd.time, "time", lambda: clock["now"])
    for _minute in range(24 * 60):  # a day of the scheduler
        clock["now"] += 60
        if sd.queue_if_due() is not None:
            runs += 1
            with session_scope() as db:
                sd.run(db, Ctx())
    assert asked.count("Zz053 Plain") == 2 and asked.count("Zz053 Linked") == 1 and runs == 2
    with session_scope() as db:
        assert sd.status(db)["on"] is True
        sd.run(db, Ctx(tier=2))  # "Retry failed items"
        assert asked.count("Zz053 Plain") == 3
        assert sd.start(db) == 7  # the user's Start asks again
        sd.run(db, Ctx())
    assert asked.count("Zz053 Plain") == 4


def test_a_stopped_run_of_descriptions_counts_its_questions_and_waits(series, monkeypatch):  # noqa: F811
    monkeypatch.setattr("app.services.comicvine.cached_series_summary", lambda db, vol: None)
    monkeypatch.setattr("app.services.ai.describe",
                        lambda *a: (_ for _ in ()).throw(AIError("The model returned invalid JSON")))
    monkeypatch.setattr(ProviderChain, "STREAK", 1)  # the first unusable answer stops the run
    with session_scope() as db:
        assert sd.run(db, Ctx()).startswith("Stopped after 1 AI errors")
        assert sd.used_today(db) == 1
        assert settings_store.get_setting(db, sd.DUE) > time.time() + 3000


def test_one_refused_name_does_not_cost_the_other_frames_their_publisher(libs, monkeypatch):  # noqa: F811
    asked = []

    def send(settings, prompt, cover, system=None, schema=None):
        entries = json.loads(prompt.split("\n\n", 1)[1])["series"]
        asked.append([e["series"] for e in entries])
        if any(e["series"] == "Pubrefused Saga" for e in entries):
            raise Declined()
        return {"frames": [{"id": e["id"], "publisher": "Mock Comics"} for e in entries]}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
        settings_store.set_setting(db, "auto_ai_publishers", True)
    try:
        _frame(libs, "Pubrefused Saga")
        _frame(libs, "Pubtogether Saga")
        with session_scope() as db:
            for _ in range(4):
                dump_publishers.run(db, Ctx())
        ours = {"Pubrefused Saga", "Pubtogether Saga"}
        mine = [m for m in (ours & set(names) for names in asked) if m]
        assert mine[0] == ours  # one question for all, then each alone
        assert sorted(map(sorted, mine[1:])) == [["Pubrefused Saga"], ["Pubtogether Saga"]]
        with session_scope() as db:
            assert not dump_publishers.needs_work(db)
            before = len(asked)
            dump_publishers.run(db, Ctx(tier=2))  # "Retry failed items"
            assert ["Pubrefused Saga"] in asked[before:]
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [])


def test_the_kind_check_counts_refused_questions_and_holds_nothing_up(libs, monkeypatch):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Refused Harbour.pdf"))
    with session_scope() as db:
        _setup_sources(db, mode="always", cv=False)
        comic, _item = _propose(db, path)
        cid = comic.id
        settings_store.set_setting(db, dump_kind_check.USED, None)
        assert dump_kind_check.awaiting(db, comic)

    class Refusing(list):
        def pop(self, _i=0):
            raise Declined()

    for _ in range(2):
        run_kind_check(monkeypatch, None, Refusing([1]), ids=[cid])
    with session_scope() as db:
        assert settings_store.get_setting(db, dump_kind_check.USED)["n"] == 2
        assert cid not in dump_kind_check.candidates(db)
        assert not dump_kind_check.awaiting(db, db.get(Comic, cid))  # its pages may be read for a comic now


def test_a_refused_frame_is_checked_twice_then_left_alone(libs, run_ai, monkeypatch):  # noqa: F811
    real = run_check.ask

    def ask(settings, context):
        real(settings, context)
        raise Declined()

    monkeypatch.setattr(run_check, "ask", ask)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: list(P1))
    with session_scope() as db:
        _run_frame(db, libs, "Refusal Grimx")
        db.commit()
        for _ in range(4):
            run_check.run_frames(db, Ctx())
        assert run_ai["asked"].count("Refusal Grimx") == 2
        run_check.run_frames(db, Ctx(tier=2))  # "Retry failed items"
        assert run_ai["asked"].count("Refusal Grimx") == 3


def test_the_web_check_comes_back_for_what_it_could_not_fill(libs, after_ban, monkeypatch):  # noqa: F811
    cid = _marked(libs, after_ban, "Banfill Saga 003 (2001) refused.cbz", summary=None)
    monkeypatch.setattr(ai, "_send", lambda *a, **k: (_ for _ in ()).throw(Declined()))
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t) or 7)
    now = time.time()
    with session_scope() as db:
        assert "1 failed" in fill_after_ban.run(db, Ctx())
        assert settings_store.get_setting(db, fill_after_ban.DUE) > now + 3000
    assert fill_after_ban.queue_if_due(now + 60) is None and fill_after_ban.queue_if_due(now + 4000) == 7
    with session_scope() as db:
        fill_after_ban.run(db, Ctx())
        assert db.get(Comic, cid).web_recheck is True
    assert fill_after_ban.queue_if_due(now + 90_000) is None  # left alone, not forgotten
    with session_scope() as db:
        db.get(AiFailure, (fill_after_ban.JOB, str(cid))).until = utcnow()
    assert fill_after_ban.queue_if_due(now + 90_000) == 7
