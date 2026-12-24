"""Long background jobs that ask ComicVine or the AI, or read unreadable files again, step aside between two items for a
more urgent job, for "Pause background work" and for a stop of the app: every item is done once, the result counts all
of them. They kept the lane until their last item before. Made-up names only."""

import gc
import json

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import object_session

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job, Proposal, Series
from app.services import ai, comicvine, library, proposals, releases
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


class Lane:
    """Runs a job in two goes: something more urgent waits as soon as the job has done its first item."""

    def __init__(self, ids: list[int], series: str):
        self.ids, self.series, self.asked, self.urgent = ids, series, [], False

    def note(self, item) -> None:
        self.asked.append(item)
        self.urgent = True

    def run(self, kind: str, params: dict) -> str:
        with session_scope() as db:
            db.execute(delete(Job).where(Job.type == kind))
        job_id = jobs.enqueue(kind, params, dedupe=False)
        jobs._run(job_id)
        with session_scope() as db:
            row = db.get(Job, job_id)
            assert row.status == "queued" and len(self.asked) == 1, (row.status, row.message, self.asked)
            assert len(json.loads(row.params_json)[jobs.REST_IDS]) >= 2
        self.note, self.urgent = self.asked.append, False
        jobs._run(job_id)
        with session_scope() as db:
            row = db.get(Job, job_id)
            assert row.status == "done", row.message
            return row.message


@pytest.fixture
def lane(shelf, monkeypatch):  # noqa: F811
    keys = ("comicvine_api_key", "comicvine_auto", "_upgrade_checked_creators")
    with session_scope() as db:
        kept = {k: settings_store.get_setting(db, k) for k in keys}
        settings_store.set_setting(db, "comicvine_api_key", "step-aside-key-1")
        settings_store.set_setting(db, "comicvine_auto", True)
        settings_store.set_setting(db, "_upgrade_checked_creators", [])  # ids of an earlier test's comics
    s = shelf("Step aside", files=3)
    with session_scope() as db:
        rows = list(db.scalars(select(Comic).where(Comic.library_id == s.id).order_by(Comic.path)))
        for i, comic in enumerate(rows):
            comic.series_name, comic.number, comic.format, comic.meta_status = "Lamplight", str(i + 1), "issue", "pending"
            comic.creators_json, comic.summary, comic.cv_issue_id = "{}", None, 7000 + i
        made = Lane([c.id for c in rows], "Lamplight")
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda _ctx: made.urgent)
    yield made
    with session_scope() as db:
        db.execute(delete(Proposal).where(Proposal.comic_id.in_(made.ids)))
        for k, v in kept.items():
            settings_store.set_setting(db, k, v)


def test_the_comicvine_match(lane, monkeypatch):
    """The comic asked before the pause is asked again at the end: its siblings found their ComicVine series after it."""
    def match(_cv, *, number, prefer_volume=None, **_kw):
        lane.note((number, prefer_volume))
        if len(lane.asked) == 1:
            return None  # nothing found for the first comic, and its siblings point nowhere yet
        return comicvine.CvMetadata(cv_issue_id=7100 + int(number), cv_volume_id=71, series="Lamplight", number=number)

    monkeypatch.setattr(comicvine, "auto_match", match)
    assert lane.run("metadata", {"comic_ids": lane.ids}) == "Matched 3 of 3"
    first = lane.asked[0][0]
    assert sorted(n for n, _ in lane.asked[:3]) == ["1", "2", "3"]
    assert lane.asked[3:] == [(first, 71)]
    with session_scope() as db:
        assert {db.get(Comic, i).meta_status for i in lane.ids} == {"matched"}


def test_the_comicvine_match_holds_one_comic_at_a_time(lane, monkeypatch):
    """A new library has every comic waiting: whole rows of all of them, page lists included, took 2 GB at 100,000."""
    held = []

    def match(_cv, **_kw):
        held.append(sum(isinstance(o, Comic) and object_session(o) is not None for o in gc.get_objects()))

    monkeypatch.setattr(comicvine, "auto_match", match)
    gc.collect()
    jobs._run(jobs.enqueue("metadata", {"comic_ids": lane.ids}, dedupe=False, by_owner=True))
    assert held == [1, 1, 1]


def _file_jobs(lane, monkeypatch, seen) -> None:  # noqa: ANN001
    """The jobs that read or rewrite the comic files themselves: ``seen(comic id)`` instead of the slow work."""
    from app.services import collected, comicinfo_writer, pages, previews

    def by_name(path) -> int:  # noqa: ANN001
        with session_scope() as db:
            return db.scalar(select(Comic.id).where(Comic.path == str(path)))

    def convert(_db, comic):
        seen(comic.id)
        comic.file_ext = ".cbz"

    monkeypatch.setattr(collected, "find_in_file", lambda path, *_a, **_kw: seen(by_name(path)) or ([], None, None))
    monkeypatch.setattr(previews, "build", lambda comic: seen(comic.id) or [])
    monkeypatch.setattr(pages, "read_sample", lambda comic, *_a, **_kw: seen(comic.id) or [])
    monkeypatch.setattr(comicinfo_writer, "convert_to_cbz", convert)
    monkeypatch.setattr(comicinfo_writer, "write_into_cbz", lambda comic: seen(comic.id) or "written")


@pytest.fixture
def files(lane):
    """The lane's comics as each job of the files takes them."""
    def prepare(kind: str) -> dict:
        with session_scope() as db:
            for comic in db.scalars(select(Comic).where(Comic.id.in_(lane.ids))):
                comic.page_count, comic.language, comic.preview_json = 24, None, None
                comic.format = "tpb" if kind == "collected" else "issue"
                comic.file_ext = ".cbr" if kind == "convert_cbz" else ".cbz"
        return {"comic_ids": lane.ids}

    return prepare


FILE_JOBS = {"collected": "Detected 0 of 3", "page_previews": "Built previews for 0 comics",
             "detect_language": "Detected 0 of 3", "convert_cbz": "Converted 3",
             "write_comicinfo": "Written 3 (converted to CBZ: 0), unchanged 0, skipped 0, failed 0"}


@pytest.mark.parametrize("kind", FILE_JOBS)
def test_a_job_of_the_files_never_holds_them_all(lane, files, monkeypatch, kind):
    held = []
    _file_jobs(lane, monkeypatch, lambda _id: held.append(
        sum(isinstance(o, Comic) and object_session(o) is not None for o in gc.get_objects())))
    params = files(kind)
    gc.collect()
    jobs._run(jobs.enqueue(kind, params, dedupe=False, by_owner=True))
    assert len(held) == 3 and max(held) <= 2, held  # the one in work, at most with the one just written


@pytest.mark.parametrize("kind", FILE_JOBS)
def test_a_job_of_the_files_goes_on_where_it_was(lane, files, monkeypatch, kind):
    """A stop of the app in the middle of a long conversion ended it as "interrupted": the rest waited for a retry."""
    _file_jobs(lane, monkeypatch, lambda comic_id: lane.note(comic_id))
    assert lane.run(kind, files(kind)).startswith(FILE_JOBS[kind])
    assert sorted(lane.asked) == sorted(lane.ids)


def _creators(lane, **more) -> dict:  # noqa: ANN001
    return {"comic_ids": lane.ids, **more}


def test_creators_from_comicvine(lane, monkeypatch):
    class Cv:
        def __init__(self, *_a): ...

        def issue(self, issue_id):
            lane.note(issue_id)
            return {"id": issue_id, "person_credits": [{"name": "Ada Zorn", "role": "writer"}]}

    monkeypatch.setattr(comicvine, "ComicVine", Cv)
    assert lane.run("fill_creators", _creators(lane)).startswith("Found writers for 3 of 3")
    assert sorted(lane.asked) == [7000, 7001, 7002]


@pytest.fixture
def one_provider(monkeypatch):
    monkeypatch.setattr(settings_store, "provider_chain",
                        lambda *_a, **_kw: [{"_provider_id": "p1", "_language": "English", "_name": "P"}])


def test_creators_from_the_ai(lane, one_provider, monkeypatch):
    monkeypatch.setattr(ai, "refine_proposal", lambda _s, comic, *_a: lane.note(comic.id) or {"writer": ["Ada Zorn"]})
    assert lane.run("fill_creators", _creators(lane, source="ai")).startswith("The AI found writers for 3 of 3")
    assert sorted(lane.asked) == lane.ids


def test_descriptions(lane, one_provider, monkeypatch):
    monkeypatch.setattr(ai, "describe", lambda *_a, **_kw: lane.note(1) or "A long night at the lighthouse by the sea.")
    message = lane.run("fill_descriptions", _creators(lane, source="ai"))
    assert message.startswith("Found 3 descriptions from the AI, 0 had no text, 0 failed")
    with session_scope() as db:
        assert {p["comic_id"] for p in proposals.listing(db, "description")} >= set(lane.ids)


def test_new_volumes(lane, monkeypatch):
    with session_scope() as db:
        series = [Series(library_id=db.get(Comic, lane.ids[0]).library_id, name=f"Lamplight {i}", key=f"lamplight {i}")
                  for i in range(3)]
        db.add_all(series)
        db.flush()
        ids = [s.id for s in series]
    try:
        monkeypatch.setattr(releases, "due_series", lambda db, force=False: [db.get(Series, i) for i in ids])
        monkeypatch.setattr(releases, "check_series", lambda _db, _cv, s: lane.note(s.id) or True)
        assert lane.run("check_new_volumes", {"force": True}) == "Checked 3 manga series, 3 with new volumes"
        assert lane.asked == ids
    finally:
        with session_scope() as db:
            db.execute(delete(Series).where(Series.id.in_(ids)))


def test_unreadable_files(lane, monkeypatch):
    with session_scope() as db:
        for i in lane.ids:
            db.get(Comic, i).read_stamp = "1:1"
    monkeypatch.setattr(jobs, "_retry_one", lambda _ctx, _db, comic_id, *_a: lane.note(comic_id) or "still")
    assert lane.run("read_retry", {"comic_ids": lane.ids}) == "Readable now: 0, still unreadable: 3"
    assert lane.asked == lane.ids


def test_the_series_texts_wait_for_the_next_run(lane, monkeypatch):
    """The texts come at the end of the match, up to fifty requests: none is sent any more once the job should go."""
    monkeypatch.setattr(jobs, "_series_without_description", lambda _db: [81, 82, 83])
    monkeypatch.setattr(comicvine, "cached_series_summary", lambda _db, _vol: None)
    monkeypatch.setattr(comicvine, "series_summary", lambda _volume: "")
    monkeypatch.setattr(jobs._current, "ctx", jobs.JobContext(0, "metadata"), raising=False)

    class Cv:
        def volume(self, vol):
            lane.note(vol)

    with session_scope() as db:
        jobs._fill_series_descriptions(db, Cv())
    assert lane.asked == [81]


def _proposed(lane, texts: dict[int, str]) -> list[int]:
    with session_scope() as db:
        for comic_id, text in texts.items():
            proposals.add(db, "description", comic_id, {"text": text}, "comicvine")
        db.commit()
        return list(db.scalars(select(Proposal.id).where(Proposal.comic_id.in_(lane.ids)).order_by(Proposal.id)))


def test_reviewed_proposals(lane, monkeypatch):
    """A stop of the app cut the job off for good: the rest waited until somebody pressed Retry."""
    save = proposals.save_sidecar
    monkeypatch.setattr(proposals, "save_sidecar", lambda db, comic: lane.note(comic.id) or save(db, comic))
    ids = _proposed(lane, {i: f"The night at the pier, part {i}." for i in lane.ids})
    assert lane.run("apply_proposals", {"ids": ids}) == "Applied 3, skipped 0 (written by hand meanwhile)"
    assert lane.asked == lane.ids


def test_a_proposal_decided_while_the_job_runs_is_not_applied(lane, monkeypatch):
    """The admin rejects one of the waiting proposals and writes another comic's description by hand."""
    ids = _proposed(lane, {i: f"The night at the pier, part {i}." for i in lane.ids})
    rejected, by_hand = lane.ids[1:]
    update = jobs.JobContext.update

    def meanwhile(ctx, progress=None, total=None, message=None):
        update(ctx, progress, total, message)
        if progress == 0 and message:  # the first one is being written
            with session_scope() as db:
                proposals.reject(db, [ids[1]])
                comic = db.get(Comic, by_hand)
                comic.summary = "My own words."
                library.lock(comic, "summary")

    monkeypatch.setattr(jobs.JobContext, "update", meanwhile)
    job_id = jobs.enqueue("apply_proposals", {"ids": ids}, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        assert db.get(Job, job_id).message == "Applied 1, skipped 1 (written by hand meanwhile)"
        assert db.get(Comic, rejected).summary is None and db.get(Comic, by_hand).summary == "My own words."
        assert [db.get(Proposal, i).status for i in ids] == ["applied", "rejected", "rejected"]


@pytest.mark.parametrize("kind", ["fill_creators", "fill_descriptions"])
def test_an_outage_of_comicvine_is_not_asked_through(lane, monkeypatch, kind):
    """Every comic left was asked, half a minute of waiting each, and listed as failed."""
    class Cv:
        down = True

        def __init__(self, *_a): ...

        def issue(self, issue_id):
            lane.asked.append(issue_id)
            if self.down:
                raise comicvine.ComicVineUnavailable("Cannot connect to ComicVine: timed out")
            return {"id": issue_id, "person_credits": [{"name": "Ada Zorn", "role": "writer"}],
                    "description": "A long night at the lighthouse by the sea."}

    monkeypatch.setattr(comicvine, "ComicVine", Cv)
    params = _creators(lane) | ({"source": "comicvine"} if kind == "fill_descriptions" else {})
    with session_scope() as db:
        settings_store.set_setting(db, "_cv_deferred", [])
    job_id = jobs.enqueue(kind, params, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        assert db.get(Job, job_id).message.startswith("Stopped: Cannot connect to ComicVine: timed out")
        later = settings_store.get_setting(db, "_cv_deferred")
        assert [i["type"] for i in later] == [kind]
        settings_store.set_setting(db, "_cv_deferred", [])
    assert len(lane.asked) == 2
    monkeypatch.setattr(Cv, "down", False)  # it goes on by itself, the two comics asked in vain included
    jobs._run(jobs.enqueue(kind, later[0]["params"], dedupe=False))
    with session_scope() as db:
        assert set(db.scalars(select(Proposal.comic_id).where(Proposal.comic_id.in_(lane.ids)))) == set(lane.ids)


def test_a_comic_comicvine_never_answers_for_does_not_hold_the_others(lane, monkeypatch):
    """Its search takes too long there each time: the run ended at it, waited, and asked for it first again, for ever."""
    asked = []

    def match(_cv, *, number, **_kw):
        asked.append(number)
        if number == first:
            raise comicvine.ComicVineUnavailable("Cannot connect to ComicVine: timed out")
        return comicvine.CvMetadata(cv_issue_id=7200 + int(number), cv_volume_id=72, series="Lamplight", number=number)

    monkeypatch.setattr(comicvine, "auto_match", match)
    with session_scope() as db:
        order = list(db.scalars(select(Comic).where(Comic.id.in_(lane.ids)).order_by(Comic.added_at.desc())))
        first = order[0].number
        lost = order[0].id
        settings_store.set_setting(db, "_cv_deferred", [])
    job_id = jobs.enqueue("metadata", {"comic_ids": lane.ids}, dedupe=False, by_owner=True)
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.message.startswith("Matched 2 of 3") and len(asked) == 3, job.message
        assert [f["id"] for f in json.loads(job.result_json)["failed"]] == [lost]
        assert db.get(Comic, lost).meta_status == "pending"  # an unanswered request says nothing about the comic
        assert not settings_store.get_setting(db, "_cv_deferred")


def test_an_outage_still_ends_the_match_and_goes_on_later(lane, monkeypatch):
    asked = []

    def match(_cv, *, number, **_kw):
        asked.append(number)
        raise comicvine.ComicVineUnavailable("Cannot connect to ComicVine: no route")

    monkeypatch.setattr(comicvine, "auto_match", match)
    for ids, requests in ((lane.ids, 2), (lane.ids[:1], 1)):
        asked.clear()
        with session_scope() as db:
            settings_store.set_setting(db, "_cv_deferred", [])
        job_id = jobs.enqueue("metadata", {"comic_ids": ids}, dedupe=False, by_owner=True)
        jobs._run(job_id)
        with session_scope() as db:
            job, waiting = db.get(Job, job_id), settings_store.get_setting(db, "_cv_deferred")
            assert job.message.startswith("Stopped: Cannot connect to ComicVine") and len(asked) == requests
            assert sorted(waiting[0]["params"]["comic_ids"]) == sorted(ids)  # all of them, the first included
            assert not json.loads(job.result_json or "{}").get("failed")
            settings_store.set_setting(db, "_cv_deferred", [])
