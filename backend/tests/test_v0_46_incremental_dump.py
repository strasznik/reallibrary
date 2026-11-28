"""0.46: after a burst of accepts only the Dump files the accepted comics may change are proposed again
(``organizer.reproposal_ids``), not the whole Dump (a full pass takes minutes of the main lane per burst while almost none of the
proposals change). Property: after the incremental refresh a full pass changes no proposal."""

import random
import shutil

from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

FIELDS = ("library_id", "publisher", "series", "number", "year", "format", "title", "dest_path", "message",
          "edited_json", "status")


def _state(db) -> dict[int, tuple]:
    dump = organizer.dump_library(db)
    rows = db.execute(select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id)
                      .where(Comic.library_id == dump.id, Comic.missing.is_(False))).all()
    return {c.id: tuple(getattr(it, f) for f in FIELDS) for it, c in rows}


def _scenario(db, libs, seed: int):  # noqa: F811
    """A Dump of a few series (some with a library series already, some edited by the owner, one file a byte
    copy of another), returns (Dump comics, the ones to accept)."""
    rnd = random.Random(seed)
    names = [f"Incr{seed}{x}" for x in "abcde"]
    comics = []
    for name in names:
        if rnd.random() < 0.4:  # the series is in the library already
            lib = db.scalar(select(Library).where(Library.name == "Comics"))
            c = import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001.cbz"))
            c.series_name, c.publisher_name = name, rnd.choice(["Pub A", "Pub B"])
            from app.services.library import assign_series

            assign_series(db, c, lib)
        for n in range(rnd.randint(2, 4)):
            c = import_file(db, make_cbz(libs / "Dump" / f"{name} {n + 2:03d}.cbz"))
            c.series_name, c.number, c.number_value = name, str(n + 2), float(n + 2)
            c.publisher_name = rnd.choice([None, None, "Pub A"])
            organizer.ensure_full_hash(c)
            comics.append(c)
    db.flush()
    for c in comics:
        organizer.propose(db, c)
    db.flush()
    accept = rnd.sample(comics, 3)
    # the owner's edit on a file accepted now: its siblings followed it as their lead
    organizer.update_item(db, organizer.propose(db, accept[0]), {"publisher": "Owner Pub"})
    # a byte copy of an accepted file waits in the Dump: after the accept it is "already in the library"
    src = accept[1].path
    copy = libs / "Dump" / f"Copy of {seed} {accept[1].file_name}"
    shutil.copyfile(src, copy)
    twin = import_file(db, copy)
    organizer.ensure_full_hash(twin)
    organizer.propose(db, twin)
    db.flush()
    return comics + [twin], accept


def test_incremental_refresh_equals_a_full_pass(libs):  # noqa: F811
    for seed in range(4):
        with session_scope() as db:
            _all, accept = _scenario(db, libs, seed)
            item_ids = [organizer.propose(db, c).id for c in accept]
            accepted = [c.id for c in accept]
            for c in _all:
                organizer.propose(db, c)  # every proposal as a full pass leaves it before the accept
            db.commit()
        with session_scope() as db:
            jobs._mark_queued(db, item_ids)
        for item_id in item_ids:
            with session_scope() as db:
                organizer.apply_item(db, db.get(OrganizeItem, item_id), allow_duplicate=True)
        with session_scope() as db:
            ids = organizer.reproposal_ids(db, accepted)
            dump = organizer.dump_library(db)
            every = set(db.scalars(select(Comic.id).where(Comic.library_id == dump.id, Comic.missing.is_(False))))
            assert set(ids) <= every and not set(ids) & set(accepted)
            for cid in ids:  # what the incremental dump_analyze does
                organizer.propose(db, db.get(Comic, cid))
            db.commit()
            incremental = _state(db)
            for cid in sorted(every):  # a full pass afterwards
                organizer.propose(db, db.get(Comic, cid))
            db.flush()
            mine = {c.id for c in _all} - set(accepted)  # other tests' files: not this scenario's keys
            after = _state(db)
            assert {i: after[i] for i in mine} == {i: incremental[i] for i in mine}, f"seed {seed}"
            twin = db.scalar(select(Comic).where(Comic.file_name.like(f"Copy of {seed} %")))
            assert twin.id in ids and "already in the library" in incremental[twin.id][FIELDS.index("message")]
            db.commit()


def test_the_follow_up_of_accepts_queues_only_the_neighbours(libs, monkeypatch):  # noqa: F811
    from sqlalchemy import update

    from app.models import Job

    with session_scope() as db:  # a waiting analysis left by another test would cover the neighbours
        db.execute(update(Job).where(Job.type == "dump_analyze", Job.status == "queued").values(status="done"))
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 1)
    with session_scope() as db:
        _all, accept = _scenario(db, libs, 99)
        db.commit()
        jobs._follow_up(db, accepted=[c.id for c in accept])
    analyses = [p for t, p in queued if t == "dump_analyze"]
    assert len(analyses) == 1 and analyses[0]["comic_ids"]  # never a full pass (no ids)
    queued.clear()
    with session_scope() as db:
        jobs._follow_up(db)  # a scan's follow-up: the full pass as before
    assert ("dump_analyze", None) in queued


def test_a_full_pass_is_due_once_a_day(libs):  # noqa: F811
    from datetime import datetime, timedelta

    with session_scope() as db:
        settings_store.set_setting(db, jobs.DUMP_FULL_AT, (datetime.now() - timedelta(hours=25)).isoformat())
        assert jobs._full_analysis_due(db)
    jobs.HANDLERS["dump_analyze"](_Ctx(), {})  # a full pass records its time
    with session_scope() as db:
        assert not jobs._full_analysis_due(db)


class _Ctx:
    job_id = 0
    failed: list = []

    def update(self, **_kw):
        pass

    def fail_item(self, *_a):
        pass
