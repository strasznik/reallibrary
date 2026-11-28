"""0.33: the ``dump_analyze`` job starts at once on a large Dump and does the new files first.

A large Dump (most files with a proposal, some new ones from unpacked ZIPs, a full scan): refreshing the proposals
that change nothing first, in id order, would make the new files wait behind minutes of reads, and a Dump frame of a
big series must not ask the library for its runs once per file of the group for every file (a number of queries
that grows with the square of the group)."""

import time
from contextlib import contextmanager

from sqlalchemy import delete, insert, select

from app import jobs
from app.db import session_scope
from app.services.filename_parser import series_key
from app.models import Comic, Library, OrganizeItem
from app.services import organizer
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

N_COMICS, N_PROPOSED = 5000, 4800


@contextmanager
def _big_dump(prefix: str, n: int, proposed: int, per_series: int = 50):
    """``n`` Dump rows (no files) in series of ``per_series``; the first ``proposed`` have a proposal."""
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        comics_lib = db.scalar(select(Library).where(Library.is_dump.is_(False)))
        rows = []
        for i in range(n):
            series = f"{prefix} Series {i // per_series}"
            rows.append({"path": f"{dump.path}/{prefix}/{series} {i:05}.cbz", "library_id": dump.id,
                         "file_name": f"{series} {i:05}.cbz", "file_ext": ".cbz", "file_size": 1000 + i,
                         "quick_hash": f"{prefix}-q{i}", "full_hash": f"{prefix}-f{i}", "series_name": series,
                         "number": str(i % per_series + 1), "number_value": float(i % per_series + 1),
                         "format": "issue", "page_count": 20, "year": 2001})
        db.execute(insert(Comic), rows)
        ids = list(db.scalars(select(Comic.id).where(Comic.path.like(f"{dump.path}/{prefix}/%")).order_by(Comic.id)))
        db.execute(insert(OrganizeItem), [
            {"comic_id": cid, "library_id": comics_lib.id, "series": rows[i]["series_name"],
             "series_key": series_key(rows[i]["series_name"]), "number": rows[i]["number"], "year": 2001,
             "format": "issue", "status": "proposed"}
            for i, cid in enumerate(ids[:proposed])])
        db.commit()
    try:
        yield ids
    finally:
        with session_scope() as db:
            db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))
            db.execute(delete(Comic).where(Comic.id.in_(ids)))


class _FirstComic(Exception):
    pass


class _Ctx(jobs.JobContext):
    """Stops the job when it has loaded its first comic: everything before that is the part that ran before 0.33
    showed any progress."""

    def __init__(self):
        super().__init__(0)
        self.started = time.monotonic()
        self.total_after = self.first_after = None
        self.first = None

    def update(self, progress=None, total=None, message=None):
        super().update(progress, total, message)
        if total is not None and self.total_after is None:
            self.total_after = time.monotonic() - self.started
        if message:
            self.first, self.first_after = message, time.monotonic() - self.started
            raise _FirstComic


def test_a_large_dump_starts_at_once_with_the_new_files_first(libs):  # noqa: F811
    with _big_dump("Bigdump", N_COMICS, N_PROPOSED) as ids:
        new = set(ids[N_PROPOSED:])
        ctx = _Ctx()
        try:
            jobs.HANDLERS["dump_analyze"](ctx, {})  # the real job: every Dump file
        except _FirstComic:
            pass
        assert ctx.state["total"] >= N_COMICS
        assert ctx.total_after < 1.0, ctx.total_after
        assert ctx.first_after < 1.0, ctx.first_after
        with session_scope() as db:
            first = db.scalar(select(Comic).where(Comic.file_name == ctx.first))
            assert first.id in new or db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == first.id)) is None


def test_the_analysis_order_puts_files_without_a_proposal_first(libs):  # noqa: F811
    with _big_dump("Orderdump", 30, 20, per_series=10) as ids, session_scope() as db:
        order = organizer.dump_analysis_order(db)
        mine = [i for i in order if i in set(ids)]
        assert mine == ids[20:] + ids[:20]
        assert organizer.dump_analysis_order(db, [ids[0], ids[25]]) == [ids[25], ids[0]]


def test_a_dump_frame_asks_for_the_library_runs_once_per_name(libs, monkeypatch):  # noqa: F811
    with _big_dump("Framedump", 60, 60, per_series=60) as ids, session_scope() as db:
        calls = []
        real = organizer._library_runs
        monkeypatch.setattr(organizer, "_library_runs", lambda db, lib, key: calls.append(key) or real(db, lib, key))
        rows = [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid)), db.get(Comic, cid)) for cid in ids]
        groups = organizer.dump_group_keys(db, rows)
        assert len(set(groups.values())) == 1  # one series, one year: one frame
        assert len(calls) == 1
