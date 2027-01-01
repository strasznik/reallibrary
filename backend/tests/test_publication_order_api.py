"""The order by first publication over the API (api/plans.py, "published") and its AI job (services/story_dates_ai.py):
opening it writes nothing, corrections stay when comics come, a locked order refuses them, a user limited to some
libraries sees those alone. The AI is a fake; made-up titles."""

import json
import threading

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select

from app import jobs, library_access, settings_store
from app.api import plans as api
from app.db import session_scope
from app.models import Comic, Job, Library, LibraryGrant, ReadingPlan, Series, StoryDate, Tag, User
from app.services import ai, order_corrections, story_dates, story_dates_ai
from tests.test_story_dates import Shelf
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

NAME, ADMIN = "Paper Comet", "comet-admin"


@pytest.fixture()
def made(libs):  # noqa: F811
    """Two libraries: a dated run with an undated book, and one book of the same name in a library of its own."""
    with session_scope() as db:
        db.add(User(username=ADMIN, password_hash="x", is_admin=True))
        shelf, other = Shelf(db, "Comet shelf"), Shelf(db, "Comet vault")
        run = shelf.series(NAME, start=1998, source="comicvine")
        issues = shelf.run(run, 1, 4, 1998)
        out = {"issues": [c.id for c in issues.values()], "run": run.id, "lib": shelf.lib.id, "vault": other.lib.id,
               "book": shelf.comic(run, 1, 2020, fmt="tpb", title="The Tail").id,
               "secret": other.comic(other.series(f"{NAME}: Vault Story"), 1, 2001, 5, by=["Hidden Hand"]).id}
        db.commit()
    yield out
    with session_scope() as db:
        db.execute(delete(ReadingPlan).where(ReadingPlan.mode == "published"))
        db.execute(delete(Comic).where(Comic.library_id.in_((out["lib"], out["vault"]))))
        db.execute(delete(Series).where(Series.library_id.in_((out["lib"], out["vault"]))))
        db.execute(delete(Library).where(Library.id.in_((out["lib"], out["vault"]))))
        db.execute(delete(Job).where(Job.type == story_dates_ai.JOB))
        db.execute(delete(User).where(User.username == ADMIN))


def admin(db) -> User:
    return db.scalar(select(User).where(User.username == ADMIN))


def page(guests=False) -> dict:
    with session_scope() as db:
        return api.published_order(NAME, "comic", guests, db, admin(db))


def order(p) -> list[int]:
    return [i["id"] for b in p["blocks"] for i in b["items"]]


def call(fn, body):
    with session_scope() as db:
        return fn(body, db, admin(db))


def refused(fn, body) -> int:
    with pytest.raises(HTTPException) as caught:
        call(fn, body)
    return caught.value.status_code


def test_opening_it_writes_nothing(made):
    with session_scope() as db:
        before = [db.scalar(select(func.count()).select_from(t)) for t in (ReadingPlan, StoryDate, Job)]
    p = page()
    assert order(p) == [*made["issues"], made["secret"]] and [i["id"] for i in p["undated"]] == [made["book"]]
    assert p["plan"] is None and p["next_id"] == made["issues"][0] and p["ask_ai"] == 1
    with session_scope() as db:
        assert [db.scalar(select(func.count()).select_from(t)) for t in (ReadingPlan, StoryDate, Job)] == before


def test_the_users_changes(made):
    first, second, third, fourth = made["issues"]
    plan_id = call(api.set_story_date, api.StoryDateIn(name=NAME, comic_id=made["book"], year=1997, writer=" Ann  Writer "))["plan_id"]
    call(api.place_comic, api.PlaceIn(name="paper comet", comic_id=fourth, anchor=first, side="before"))
    assert call(api.set_members, api.MembersIn(name=NAME, comic_ids=[third, made["secret"]], to="out")) == {"plan_id": plan_id}
    p = page()
    assert order(p) == [made["book"], fourth, first, second] and p["plan"]["id"] == plan_id and p["plan"]["changed"]
    assert {i["id"] for i in p["out"]} == {third, made["secret"]} and p["blocks"][0]["writers"] == ["Ann Writer"]
    with session_scope() as db:  # a new comic comes between, the changes stay
        shelf = Shelf(db, "Comet more")
        new = shelf.comic(db.get(Series, made["run"]), 5, 1998, 1)
        new.library_id, new.number, new.number_value = made["lib"], "1.5", 1.5
        db.flush()
        new_id = new.id
        db.delete(shelf.lib)
    p = page()
    assert order(p) == [made["book"], fourth, first, new_id, second] and p["plan"]["new"] == 1
    listed = next(x for x in _plans() if x["id"] == plan_id)
    assert (listed["mode"], listed["scope_name"], listed["comic_count"], listed["new_matching"]) == ("published", NAME, 5, 1)
    assert call(lambda b, db, u: api.recalculate(plan_id, b, db, u), api.RecalcIn()) == {
        "diff": {"added": 1, "removed": 0, "moved": 0}}
    assert page()["plan"]["new"] == 0
    # everything taken back
    call(api.place_comic, api.PlaceIn(name=NAME, comic_id=fourth))
    call(api.set_members, api.MembersIn(name=NAME, comic_ids=[third, made["secret"]], to="auto"))
    call(api.set_story_date, api.StoryDateIn(name=NAME, comic_id=made["book"]))
    p = page()
    assert order(p) == [first, new_id, second, third, fourth, made["secret"]] and not p["plan"]["changed"]
    assert [i["id"] for i in p["undated"]] == [made["book"]]


def _plans() -> list[dict]:
    with session_scope() as db:
        return api.list_plans(None, None, db, admin(db), scope="character")


def test_the_list_of_plans_reads_the_names_once(made):
    """However many orders are kept: every one goes through the same names of series and tags."""
    from sqlalchemy import event

    from app.db import get_engine

    other = f"{NAME}: Vault Story"
    call(api.save_published, api.PublishedIn(name=NAME))
    call(api.save_published, api.PublishedIn(name=other))
    with session_scope() as db:
        db.add(ReadingPlan(universe=NAME, kind="comic", title="Drawn", scope_kind="character", scope_name=NAME,
                           plan_json="{}", source="ai", seen_ids_json="[]"))
    read = []

    def seen(_conn, _cursor, statement, *_):
        read.extend(t for t in ("FROM series", "FROM tags") if t in statement and ".name" in statement.split("FROM")[0])

    event.listen(get_engine(), "before_cursor_execute", seen)
    try:
        plans = _plans()
    finally:
        event.remove(get_engine(), "before_cursor_execute", seen)
        with session_scope() as db:
            db.execute(delete(ReadingPlan).where(ReadingPlan.title == "Drawn"))
    assert sorted(read) == ["FROM series", "FROM tags"]
    assert {p["title"]: (p["comic_count"], p["new_matching"]) for p in plans if p["title"] in (NAME, other, "Drawn")} \
        == {NAME: (6, 0), other: (1, 0), "Drawn": (0, 6)}


def test_a_locked_order_refuses_changes_and_does_not_move(made, monkeypatch):
    plan_id = call(api.save_published, api.PublishedIn(name=NAME))["plan_id"]
    assert call(api.save_published, api.PublishedIn(name=NAME))["plan_id"] == plan_id
    with session_scope() as db:
        assert api.lock_plan(plan_id, api.LockIn(locked=True), db, admin(db))["locked"]
    before = order(page())
    one = made["issues"][0]
    for fn, body in ((api.set_story_date, api.StoryDateIn(name=NAME, comic_id=one, year=2000)),
                     (api.place_comic, api.PlaceIn(name=NAME, comic_id=one, anchor=made["issues"][2])),
                     (api.set_members, api.MembersIn(name=NAME, comic_ids=[one], to="out")),
                     (api.date_with_ai, api.DateWithAiIn(name=NAME)),
                     (lambda b, db, u: api.recalculate(plan_id, b, db, u), api.RecalcIn()),
                     (lambda b, db, u: api.delete_plan(plan_id, db, u), None)):
        assert refused(fn, body) == 409
    with session_scope() as db:
        db.get(Comic, one).year = 2015
        db.add(StoryDate(comic_id=made["book"], source="user", year=1990))
        queued = []
        monkeypatch.setattr(jobs, "enqueue", lambda t, params=None, **kw: queued.append(params["plan_id"]))
        api.recalculate_all(api.RecalcAllIn(), db, admin(db))
        assert plan_id not in queued
    assert order(page()) == before and page()["plan"]["locked"]
    with session_scope() as db:
        assert not api.lock_plan(plan_id, api.LockIn(locked=False), db, admin(db))["locked"]
    after = order(page())
    assert after[0] == made["book"] and after[-1] == one
    with session_scope() as db:
        api.recalculate_all(api.RecalcAllIn(), db, admin(db))
        assert plan_id not in queued  # no AI job for an order the library makes
        assert api.get_plan(plan_id, db, admin(db))["mode"] == "published"
        assert api.delete_plan(plan_id, db, admin(db)) == {"ok": True}


@pytest.mark.parametrize("typed", ["PaperComet", "paper-comet"])
def test_another_spelling_opens_the_same_saved_order(made, typed):
    last = made["issues"][-1]
    plan_id = call(api.set_members, api.MembersIn(name=typed, comic_ids=[last], to="out"))["plan_id"]
    with session_scope() as db:
        api.lock_plan(plan_id, api.LockIn(locked=True), db, admin(db))
        p = api.published_order(typed, "comic", False, db, admin(db))
    assert p["name"] == NAME and p["plan"]["id"] == plan_id and p["plan"]["locked"] and p["plan"]["changed"]
    assert last not in order(p) and [i["id"] for i in p["out"]] == [last]
    assert refused(api.set_members, api.MembersIn(name=typed, comic_ids=[last], to="auto")) == 409
    assert refused(api.date_with_ai, api.DateWithAiIn(name=typed)) == 409
    with session_scope() as db:
        api.lock_plan(plan_id, api.LockIn(locked=False), db, admin(db))
    call(api.set_members, api.MembersIn(name=typed, comic_ids=[made["book"]], to="out"))
    assert refused(api.date_with_ai, api.DateWithAiIn(name=typed)) == 400  # the undated one is not in this order


def _while_reading(monkeypatch, first, second) -> tuple[list, list]:
    """Runs ``first``; when it has read the order's changes and not written yet, ``second`` starts in another thread and
    gets a second to get in between. What they answered."""
    read, answers, seconds, threads = order_corrections.read, [], [], []

    def other():
        try:
            seconds.append(call(*second))
        except HTTPException as exc:
            seconds.append(exc.status_code)

    def paused(plan):
        data = read(plan)
        if not threads:
            threads.append(threading.Thread(target=other))
            threads[0].start()
            threads[0].join(1)
        return data

    monkeypatch.setattr(order_corrections, "read", paused)
    answers.append(call(*first))
    threads[0].join(30)
    return answers, seconds


def test_two_changes_at_one_moment_are_both_kept(made, monkeypatch):
    call(api.save_published, api.PublishedIn(name=NAME))
    _, second, third, _ = made["issues"]
    _while_reading(monkeypatch, (api.set_members, api.MembersIn(name=NAME, comic_ids=[second], to="out")),
                   (api.set_members, api.MembersIn(name=NAME, comic_ids=[third], to="out")))
    assert {i["id"] for i in page()["out"]} == {second, third}


def test_a_change_made_while_the_order_is_locked_is_refused(made, monkeypatch):
    plan_id = call(api.save_published, api.PublishedIn(name=NAME))["plan_id"]
    second = made["issues"][1]
    _, answered = _while_reading(
        monkeypatch, (lambda body, db, u: api.lock_plan(plan_id, body, db, u), api.LockIn(locked=True)),
        (api.set_members, api.MembersIn(name=NAME, comic_ids=[second], to="out")))
    p = page()
    assert answered == [409] and p["plan"]["locked"] and not p["plan"]["changed"] and second in order(p)


def test_what_is_not_a_change(made):
    book = made["book"]
    with session_scope() as db:
        stranger = Shelf(db, "Comet strangers")
        far = stranger.comic(stranger.series("Copper Moth"), 1, 1999)
        ids = far.id, stranger.lib.id
    assert refused(api.save_published, api.PublishedIn(name="Nobody Known")) == 404
    assert refused(api.save_published, api.PublishedIn(name="  ")) == 400
    assert refused(api.save_published, api.PublishedIn(name=NAME, kind="book")) == 400
    assert refused(api.set_members, api.MembersIn(name=NAME, comic_ids=[ids[0]], to="in")) == 404
    assert refused(api.place_comic, api.PlaceIn(name=NAME, comic_id=book, anchor=book)) == 400
    assert refused(api.place_comic, api.PlaceIn(name=NAME, comic_id=book, anchor=ids[0])) == 404
    for wrong in ({"month": 3}, {"year": 1999, "month_to": 2}, {"year": 1999, "year_to": 1998},
                  {"year": 1999, "month": 5, "year_to": 1999, "month_to": 4}):
        assert refused(api.set_story_date, api.StoryDateIn(name=NAME, comic_id=book, **wrong)) == 400
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(ReadingPlan).where(ReadingPlan.mode == "published")) == 0
        db.execute(delete(Comic).where(Comic.id == ids[0]))
        db.execute(delete(Series).where(Series.library_id == ids[1]))
        db.execute(delete(Library).where(Library.id == ids[1]))


def test_a_user_limited_to_a_library_sees_only_it(made):
    call(api.set_story_date, api.StoryDateIn(name=NAME, comic_id=made["secret"], year=1950))
    call(api.set_members, api.MembersIn(name=NAME, comic_ids=[made["issues"][1]], to="out"))
    with session_scope() as db:
        secret = db.get(Comic, made["secret"])
        secret.tags.append(Tag(name="Vault Keeper", kind="character"))
        reader = User(username="comet-reader", password_hash="x", limited_libraries=True)
        db.add(reader)
        db.flush()
        db.add(LibraryGrant(user_id=reader.id, library_id=made["lib"]))
        db.flush()
        library_access.bind_user(db, reader)
        p = api.published_order(NAME, "comic", True, db, reader)
        assert order(p) == made["issues"] and p["count"] == 5 and p["guests"] == 0
        assert p["plan"] is None and p["out"] == [] and p["ask_ai"] == 0
        for hidden in ("Hidden Hand", "Vault Story", "1950"):
            assert hidden not in json.dumps(p)
        assert api.published_offer(NAME, db, reader)["kinds"] == [{"kind": "comic", "count": 5}]
        assert api.published_offer("Vault Keeper", db, reader)["kinds"] == []
        assert api.list_plans(None, None, db, reader, scope="character") == []
        db.rollback()


# --- the AI ---------------------------------------------------------------------------------------------------------

class Ctx:
    def update(self, **kw):
        pass


@pytest.fixture()
def asked(monkeypatch):
    """The questions put to a fake AI; ``asked.answer`` makes the answer from the books of one."""
    class Asked(list):
        answer = staticmethod(lambda books: [])

    seen = Asked()

    def fake(settings, prompt, cover, system=None, schema=None):
        assert cover is None and schema is story_dates_ai.SCHEMA
        books = json.loads(prompt.split("\n\n", 1)[1])["books"]
        seen.append(books)
        found = seen.answer(books)
        if isinstance(found, Exception):
            raise found
        return {"books": found}

    monkeypatch.setattr(ai, "_ask", fake)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, pid, lang=None: [{"_provider_id": pid or "p1"}])
    return seen


def said(book, **values) -> dict:
    return {"id": book, "year": None, "month": None, "year_to": None, "month_to": None, "writer": None} | values


def work(**params) -> str:
    return jobs.HANDLERS[story_dates_ai.JOB](Ctx(), {"name": NAME, "kind": "comic", **params})


def test_the_ai_dates_what_has_no_date_once(made, asked, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, params=None, **kw: queued.append((t, params, kw)) or 7)
    assert call(api.date_with_ai, api.DateWithAiIn(name=NAME, provider="p2")) == {"comics": 1, "job_id": 7}
    assert queued[0][0] == story_dates_ai.JOB and queued[0][1]["provider"] == "p2" and queued[0][2]["by_owner"]
    book = made["book"]
    asked.answer = lambda books: [said(book, year=1999, month=2, year_to=2000, writer="Ann Writer"),
                                  said(made["issues"][0], year=1950)]  # not asked about
    assert work(**queued[0][1]) == f"First publication of {NAME}: the AI dated 1 of 1 comics, 0 unknown"
    assert [b["id"] for b in asked[0]] == [book] and asked[0][0]["title"] == "The Tail"
    assert asked[0][0]["edition_year"] == 2020 and asked[0][0]["run_started"] == 1998
    p = page()
    item = next(i for b in p["blocks"] for i in b["items"] if i["id"] == book)
    assert (item["source"], item["first"], item["last"], item["writers"]) == ("ai", (1999, 2), (2000, None), ["Ann Writer"])
    assert p["ask_ai"] == 0 and p["undated"] == [] and p["blocks"][0]["items"][0]["first"] == (1998, 1)
    assert work() == "Nothing left to ask the AI about" and len(asked) == 1
    assert refused(api.date_with_ai, api.DateWithAiIn(name=NAME)) == 400
    with session_scope() as db:  # another title: it may be asked again, and keeps its date until then
        db.get(Comic, book).title = "The Long Tail"
    p = page()
    assert p["ask_ai"] == 1 and p["undated"] == []
    asked.answer = lambda books: [said(book)]
    assert work().endswith("dated 0 of 1 comics, 1 unknown") and page()["ask_ai"] == 0
    assert [i["id"] for i in page()["undated"]] == [book]


def test_an_answer_that_cannot_be(made, asked):
    row = type("Row", (), {"year": 2005, "original_name": None, "file_name": "a.cbz", "publisher_name": None,
                           "title": None, "series_name": NAME, "format": "tpb"})
    check = story_dates_ai.checked
    for wrong in (1850, 2006, 1990, "1999", True, 1999.5):
        assert check({"year": wrong, "month": 3, "writer": 5}, row, 1998)["year"] is None
    assert check({"year": 1999, "month": 13, "year_to": 1997, "writer": "  "}, row, 1998) == {
        "year": 1999, "month": None, "year_to": None, "month_to": None, "writer": None}
    assert check({"year": 1999, "month": 6, "year_to": 1999, "month_to": 2}, row, None)["year_to"] is None
    asked.answer = lambda books: "nonsense"
    assert work().endswith("dated 0 of 1 comics, 0 unknown; 1 without an answer")
    assert page()["ask_ai"] == 1  # it said nothing about the book: it may be asked again


def test_many_books_in_one_question_and_what_was_answered_stays(made, asked, monkeypatch):
    monkeypatch.setattr(story_dates_ai, "BATCH", 2)
    with session_scope() as db:
        shelf = Shelf(db, lib=db.get(Library, made["lib"]), n=900)
        books = [shelf.comic(db.get(Series, made["run"]), n, 2020, fmt="tpb").id for n in range(2, 6)]
        db.commit()
    asked.answer = lambda found: ai.AIError("no") if len(asked) == 2 else [said(b["id"], year=2001) for b in found]
    assert work().endswith("dated 3 of 5 comics, 0 unknown; 2 without an answer")
    assert [len(q) for q in asked] == [2, 2, 1]
    with session_scope() as db:
        rows = {s.comic_id: s for s in db.scalars(select(StoryDate).where(StoryDate.comic_id.in_([*books, made["book"]])))}
        assert len(rows) == 3 and all(r.source == "ai" and r.provider == "p1" for r in rows.values())
    asked.answer = lambda found: ai.ProviderUnavailable("down")
    with pytest.raises(RuntimeError, match="down"):
        work()
    assert page()["ask_ai"] == 2


def test_the_users_date_comes_before_the_ais(made, asked):
    asked.answer = lambda books: [said(made["book"], year=2003, writer="Machine")]
    work()
    call(api.set_story_date, api.StoryDateIn(name=NAME, comic_id=made["book"], year=1997))
    item = page()["blocks"][0]["items"][0]
    assert (item["id"], item["source"], item["first"], item["writers"]) == (made["book"], "user", (1997, None), ["Machine"])
    call(api.set_story_date, api.StoryDateIn(name=NAME, comic_id=made["book"]))
    assert next(i for b in page()["blocks"] for i in b["items"] if i["id"] == made["book"])["source"] == story_dates.AI


def test_where_the_job_runs():
    assert story_dates_ai.JOB in jobs.AI_LANE and story_dates_ai.JOB in jobs.OWNER_AI_TYPES
    assert story_dates_ai.JOB in jobs.AUTO_RESUME and story_dates_ai.JOB in jobs.JOB_LABELS
