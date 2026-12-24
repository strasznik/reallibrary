"""``services/contents_text.py``: the page texts kept for a better reader, and the update task that reads again."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.api.admin import run_upgrade
from app.db import session_scope
from app.models import Comic, ContentsText, Job, Library, Series
from app.services import collected_text, contents_text, upgrades
from app.services.collected_text import read

PRINTED = "COLLECTING EXAMPLE HERO (2011) #1-6 AND ANNUAL #1"
MISREAD = [{"title": "Written", "start": "4", "end": None, "year": None, "label": "Written #4"}]


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **_kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


@pytest.fixture
def shelf(monkeypatch):
    """Books of one library and what ``find_in_file`` says of each file; the files it was asked for."""
    state = {"pages": {}, "asked": []}

    def find(path, names, count, langs, use_ocr, seen=None, own=""):
        state["asked"].append(Path(path).name)
        state.setdefault("langs", []).append(langs)
        text = state["pages"].get(Path(path).name, "")
        if isinstance(text, Exception):
            raise text
        seen.append(text)
        got = read(text, own)
        return (got.ranges, got.sentence, "ocr") if got.ranges else ([], None, None)

    monkeypatch.setattr(contents_text, "find_in_file", find)
    monkeypatch.setattr("app.services.pages.page_names", lambda _comic: ["1.jpg"])
    monkeypatch.setattr("app.services.library.save_sidecar",
                        lambda _db, comic: state.setdefault("saved", []).append(comic.id))
    with session_scope() as db:
        lib = Library(name="Contents", path="/tmp/contents-lib", kind="comic")
        db.add(lib)
        db.flush()
        series = Series(name="Example Hero", key="examplehero", library_id=lib.id)
        db.add(series)
        db.flush()
        state["lib"], state["series"] = lib.id, series.id

    def add(name, **values):
        with session_scope() as db:
            c = Comic(library_id=state["lib"], series_id=state["series"], path=f"/tmp/contents-lib/{name}", file_name=name,
                      file_ext=".cbz", format="tpb", title=name[:-4], page_count=100, collected_status="failed", **values)
            db.add(c)
            db.flush()
            return c.id

    state["add"] = add
    yield state
    with session_scope() as db:
        db.query(ContentsText).delete()
        db.query(Comic).filter(Comic.library_id == state["lib"]).delete()
        db.query(Series).filter(Series.library_id == state["lib"]).delete()
        db.query(Library).filter(Library.id == state["lib"]).delete()


def waiting():
    """The unread books of this file's library (the test database holds others)."""
    with session_scope() as db:
        mine = set(db.scalars(select(Comic.id).where(Comic.path.like("/tmp/contents-lib/%"))))
        return [i for i in contents_text.unread(db) if i in mine]


def run(ids=None):
    ctx = Ctx()
    return jobs.HANDLERS["contents_reread"](ctx, {"comic_ids": ids or waiting()}), ctx


def comic(cid):
    with session_scope() as db:
        c = db.get(Comic, cid)
        return c.collected_status, [(r["title"], r["start"], r["end"]) for r in json.loads(c.collected_json or "[]")]


def old_list(raw, ranges=MISREAD, source="ocr"):
    return {"collected_raw": raw, "collected_source": source, "collected_json": json.dumps(ranges)}


def found(shelf, cid):
    with session_scope() as db:
        db.get(Comic, cid).collected_status = "found"
    return cid


def test_a_kept_passage_is_enough(shelf):
    cid = found(shelf, shelf["add"]("Example Hero v01.cbz", **old_list(PRINTED)))
    text, _ctx = run()
    assert text == "Read 1 collected editions: 0 new lists, 1 corrected, 0 removed"
    assert comic(cid) == ("found", [("Example Hero", "1", "6"), ("Example Hero Annual", "1", None)])
    assert shelf["asked"] == [] and shelf["saved"] == [cid]
    assert waiting() == []
    with session_scope() as db:
        row = db.get(ContentsText, cid)
        assert not row.whole and contents_text.kept(row) == [PRINTED]


def test_a_book_without_a_list_is_read_once(shelf):
    shelf["pages"] = {"Example Hero v02.cbz": PRINTED}
    first, second = shelf["add"]("Example Hero v02.cbz"), shelf["add"]("Example Hero v03.cbz")
    with session_scope() as db:
        assert {t["key"]: t["count"] for t in upgrades.report(db)}["contents"] >= 2
    text, _ctx = run()
    assert text.endswith("1 new lists, 0 corrected, 0 removed")
    assert comic(first)[1][0] == ("Example Hero", "1", "6") and comic(second) == ("failed", [])
    assert sorted(shelf["asked"]) == ["Example Hero v02.cbz", "Example Hero v03.cbz"]
    assert waiting() == []  # tried once: no longer counted


def test_a_better_reader_needs_no_file(shelf, monkeypatch):
    shelf["pages"] = {"Example Hero v04.cbz": "nothing here"}
    cid = shelf["add"]("Example Hero v04.cbz")
    run()
    shelf["asked"].clear()
    monkeypatch.setattr(collected_text, "VERSION", collected_text.VERSION + 1)
    assert waiting() == [cid]
    run()
    assert shelf["asked"] == []
    with session_scope() as db:
        assert db.get(ContentsText, cid).reader == collected_text.VERSION


def test_what_was_no_list_goes_and_a_doubtful_one_is_compared_with_the_file(shelf):
    gone = found(shelf, shelf["add"]("Example Hero v05.cbz", **old_list("Collected Editions ANN WRITER VP - Sales 4")))
    doubtful = found(shelf, shelf["add"]("Example Hero v06.cbz", **old_list("Collecting Villain #4")))
    kept = found(shelf, shelf["add"]("Example Hero v07.cbz", **old_list("Collecting Villain #4", [
        {"title": "Villain", "start": "4", "end": None, "year": None, "label": "Villain #4"}])))
    shelf["pages"] = {"Example Hero v06.cbz": PRINTED}
    text, _ctx = run()
    assert text.endswith("0 new lists, 1 corrected, 1 removed")
    assert comic(gone) == ("failed", []) and comic(doubtful)[1][0] == ("Example Hero", "1", "6")
    assert comic(kept) == ("found", [("Villain", "4", None)])


def test_the_end_of_a_cut_passage_is_looked_up_in_the_file(shelf):
    """A version kept 400 characters of a passage: read from it alone, a long list would lose its last titles."""
    titles = [f"Example Hero Part{i:02d} (2011) #1-{i}" for i in range(2, 22)]
    whole = f"Collecting {', '.join(titles)}. Copyright 2012"
    cid = found(shelf, shelf["add"]("Example Hero v12.cbz", **old_list(whole[:400])))
    shelf["pages"] = {"Example Hero v12.cbz": whole}
    run()
    assert shelf["asked"] == ["Example Hero v12.cbz"] and len(comic(cid)[1]) == len(titles)
    shelf["asked"].clear()  # the pages are kept whole now: a later reader needs neither the file nor the passage
    with session_scope() as db:
        assert db.get(ContentsText, cid).whole and len(db.get(Comic, cid).collected_raw) == collected_text.SENTENCE


def test_a_cut_passage_stays_when_the_file_says_less(shelf):
    titles = [f"Example Hero Part{i:02d} (2011) #1-{i}" for i in range(2, 22)]
    cid = found(shelf, shelf["add"]("Example Hero v13.cbz", **old_list(f"Collecting {', '.join(titles)}"[:400])))
    shelf["pages"] = {"Example Hero v13.cbz": "Collecting Villain #4"}
    run()
    assert len(comic(cid)[1]) > 5


def test_kept_pages_of_the_file_outweigh_the_passage_an_older_reader_chose(shelf, monkeypatch):
    shelf["pages"] = {"Example House v01.cbz": "Collects Example: The Waters #1-4\n\nOriginally published as EXAMPLE HOUSE #1-3."}
    cid = shelf["add"]("Example House v01.cbz")
    run()
    with session_scope() as db:
        c = db.get(Comic, cid)
        c.collected_raw, c.collected_json = "Collecting Example House Waters (2011) #7-9, #11-12", json.dumps(MISREAD)
    monkeypatch.setattr(collected_text, "VERSION", collected_text.VERSION + 1)
    run()
    assert comic(cid)[1] == [("Example House", "1", "3")]


def test_a_users_list_and_other_sources_stay(shelf):
    locked = found(shelf, shelf["add"]("Example Hero v08.cbz", locked_fields_json='["collected"]', **old_list(PRINTED)))
    asked = found(shelf, shelf["add"]("Example Hero v09.cbz", **old_list(PRINTED, source="ai")))
    assert waiting() == []
    run([locked])
    assert comic(locked)[1] == comic(asked)[1] == [("Written", "4", None)] and shelf["asked"] == []


def test_an_unreadable_file_does_not_stop_the_others(shelf, monkeypatch):
    monkeypatch.setattr(jobs, "file_there", lambda *_a: True)  # these books are rows without a file
    shelf["pages"] = {"Example Hero v10.cbz": OSError("broken"), "Example Hero v11.cbz": PRINTED}
    bad, good = shelf["add"]("Example Hero v10.cbz"), shelf["add"]("Example Hero v11.cbz")
    _text, ctx = run()
    assert [i for i, _e in ctx.failed] == [bad] and comic(good)[0] == "found"


def test_texts_go_with_the_comic(shelf):
    cid = shelf["add"]("Example Hero v12.cbz")
    run()
    with session_scope() as db:
        db.delete(db.get(Comic, cid))
        assert db.get(ContentsText, cid) is None


def test_it_runs_behind_everything_else(shelf, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, kw)) or 1)
    with session_scope() as db:
        assert run_upgrade("contents", db=db, user=None) == {"job_id": 1}
    assert queued == [("contents_reread", {"by_owner": False})]


def test_books_with_a_text_go_before_the_files(shelf):
    """The lists that need no file are right within minutes; a passage that is not enough waits with the files."""
    shelf["pages"] = {"Example Hero v20.cbz": PRINTED, "Example Hero v21.cbz": PRINTED}
    order = []
    ctx = Ctx()
    ctx.update = lambda message=None, **_kw: order.append(message) if message else None
    shelf["add"]("Example Hero v20.cbz")
    unsure = found(shelf, shelf["add"]("Example Hero v21.cbz", **old_list("Written #4")))
    sure = found(shelf, shelf["add"]("Example Hero v22.cbz", **old_list(PRINTED)))
    text = jobs.HANDLERS["contents_reread"](ctx, {"comic_ids": waiting()})
    assert text == "Read 3 collected editions: 1 new lists, 2 corrected, 0 removed"
    assert order == ["Example Hero v21.cbz", "Example Hero v22.cbz", "Example Hero v20.cbz", "Example Hero v21.cbz"]
    assert shelf["asked"] == ["Example Hero v20.cbz", "Example Hero v21.cbz"]  # each file once
    assert comic(unsure) == comic(sure) and waiting() == []


def test_it_steps_aside_for_background_work_and_goes_on_after_it(shelf, monkeypatch):
    lane = jobs.PriorityLane()
    monkeypatch.setattr(jobs, "_queue", lane)
    ids = [shelf["add"](f"Example Hero v3{i}.cbz") for i in range(3)]
    find, scans = contents_text.find_in_file, []

    def busy(*args, **kw):
        if not scans:  # the nightly scan comes while the first file is read
            scans.append(jobs.enqueue("scan", {"contents_test": 1}))
        return find(*args, **kw)

    monkeypatch.setattr(contents_text, "find_in_file", busy)
    job = jobs.enqueue("contents_reread", {"comic_ids": ids})
    assert lane.get(timeout=0) == job
    jobs._run(job)
    with session_scope() as db:
        row = db.get(Job, job)
        left = json.loads(row.params_json)[jobs.REST_IDS]
        assert (row.status, row.message, row.priority) == ("queued", jobs.PAUSED, jobs.TIER_LONG)
        assert left == ids[1:]
    assert lane.get(timeout=0) == scans[0] and lane.get(timeout=0) == job  # the scan first, then the rest
    jobs._run(job)
    with session_scope() as db:
        row = db.get(Job, job)
        assert row.status == "done" and row.message.startswith("Read 3 collected editions")
        db.get(Job, scans[0]).status = "done"
    assert shelf["asked"] == [f"Example Hero v3{i}.cbz" for i in range(3)]


def test_the_languages_of_the_book_are_used(shelf, monkeypatch):
    from app import settings_store

    real = settings_store.all_settings
    monkeypatch.setattr(settings_store, "all_settings", lambda db: {**real(db), "ocr_langs": "eng+pol"})
    shelf["add"]("Example Hero v40.cbz", language="en")
    shelf["add"]("Example Hero v41.cbz", language="pl")
    run()
    assert shelf["langs"] == ["eng", "eng+pol"]
