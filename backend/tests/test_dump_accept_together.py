"""Files of one new series accepted together: what the first of them changed in the library (its new series) is no
change made behind the user's back, the earliest issue starts the series, and a file that could not be accepted keeps
the reason on its card until the user does something about it."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, OrganizeItem, Series
from app.services import organizer, run_match, safe_move
from tests.test_fast_accept import _clean_queues  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _proposed(libs: Path, *names: str) -> list[int]:  # noqa: F811
    """Dump files with a proposal: their item ids, in the order of the names."""
    with session_scope() as db:
        comics = [import_file(db, make_cbz(libs / "Dump" / f"{name}.cbz")) for name in names]
        for _ in range(2):  # (the second pass sees every file of the series)
            items = [organizer.propose(db, c) for c in comics]
        db.flush()
        return [it.id for it in items]


def _accept(item_ids: list[int]) -> str:
    job_id = jobs.enqueue("dump_apply", {"item_ids": sorted(item_ids)}, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        return db.get(Job, job_id).message


def _states(item_ids: list[int]) -> list[tuple[str, str | None]]:
    with session_scope() as db:
        return [(it.status, it.message) for it in (db.get(OrganizeItem, i) for i in item_ids)]


def _series(db, item_id: int) -> Series:
    return db.get(Series, db.get(Comic, db.get(OrganizeItem, item_id).comic_id).series_id)


def test_a_new_monthly_that_began_in_autumn_is_accepted_whole(libs):  # noqa: F811
    # the newest file first: the order of the list says nothing about the order of the series
    names = [f"Autumn Lantern {n:03} ({2012 if n < 3 else 2013})" for n in range(7, 0, -1)]
    ids = _proposed(libs, *names)
    with session_scope() as db:
        shown = {run_match.stored_target(db.get(OrganizeItem, i)) for i in ids}
        assert shown == {("year", 2012), ("year", 2013)}  # each file on its own names the year it came out
    assert _accept(ids) == "Moved 7"
    with session_scope() as db:
        series = {_series(db, i).id for i in ids}
        assert len(series) == 1
        only = db.get(Series, series.pop())
        assert (only.year, only.run_start) == (2012, 2012)  # started by #1, not by the first file of the list


def test_a_library_changed_by_something_else_is_still_shown_first(libs):  # noqa: F811
    first, second = _proposed(libs, "Harbor Signal 001 (2012)", "Harbor Signal 002 (2013)")
    assert _accept([first]) == "Moved 1"
    with session_scope() as db:  # the card of #2 as the user saw it before that (no job asked again meanwhile)
        item = db.get(OrganizeItem, second)
        item.match_json = '{"decision": {"action": "new", "run": 2013, "strength": "medium"}, "target": ["year", 2013]}'
    assert _accept([second]) == "Moved 0, errors: 1"
    assert _states([second]) == [("error", run_match.CHANGED)]
    with session_scope() as db:  # another file of the series is proposed: this one too, and its reason stays
        organizer.propose(db, db.get(OrganizeItem, second).comic)
    assert _states([second]) == [("error", run_match.CHANGED)]
    assert _accept([second]) == "Moved 1"  # seen: the user accepts what it says now
    with session_scope() as db:
        assert _series(db, first).id == _series(db, second).id


def test_the_reason_of_a_failed_accept_stays_until_the_user_acts(libs, monkeypatch):  # noqa: F811
    one, two = _proposed(libs, "Copper Orchard 001 (2015)", "Copper Orchard 002 (2015)")

    def refused(*_a, **_kw):
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as m:
        m.setattr(safe_move, "move_file", refused)
        assert _accept([one, two]) == "Moved 0, errors: 2"
    reason = "[Errno 13] Permission denied"
    assert _states([one, two]) == [("error", reason)] * 2
    with session_scope() as db:
        for i in (one, two):  # the daily pass, or a new file of the series
            organizer.propose(db, db.get(OrganizeItem, i).comic)
    assert _states([one, two]) == [("error", reason)] * 2
    with session_scope() as db:  # the user's title is this file's own: the other one keeps its reason
        organizer.update_item(db, db.get(OrganizeItem, one), {"title": "Windfall"})
    assert _states([one, two]) == [("proposed", None), ("error", reason)]
    with session_scope() as db:  # a change of the whole group is a change of every file in it
        organizer.update_item(db, db.get(OrganizeItem, one), {"publisher": "Orchard House"})
    assert _states([one, two]) == [("proposed", None)] * 2


def test_a_reason_that_no_longer_holds_goes(libs):  # noqa: F811
    kept = make_cbz(libs / "Comics" / "Twin Bridges" / "Twin Bridges 001 (2016).cbz")
    [item_id] = _proposed(libs, "Twin Bridges 001 (2016)")
    with session_scope() as db:  # the same bytes in the library
        item = db.get(OrganizeItem, item_id)
        Path(item.comic.path).write_bytes(kept.read_bytes())
        comic = import_file(db, Path(item.comic.path))
        twin = import_file(db, kept)
        organizer.propose(db, comic)
        twin_id = twin.id
    assert _accept([item_id]) == "Moved 0, errors: 1"
    status, message = _states([item_id])[0]
    assert status == "error" and message.startswith(organizer.MATCH_HEADS["identical"])
    with session_scope() as db:
        organizer.propose(db, db.get(OrganizeItem, item_id).comic)
    assert _states([item_id]) == [(status, message)]
    with session_scope() as db:
        db.get(Comic, twin_id).missing = True
        organizer.propose(db, db.get(OrganizeItem, item_id).comic)
    assert _states([item_id]) == [("proposed", None)]


@pytest.mark.parametrize("names", [
    ("Winter Compass v01 (2014)", "Winter Compass v02 (2015)", "Winter Compass v03 (2016)"),
    ("Winter Ledger 011 (2014)", "Winter Ledger 012 (2015)", "Winter Ledger 013 (2015)"),
])
def test_volumes_and_a_run_met_in_its_middle(libs, names):  # noqa: F811
    ids = _proposed(libs, *reversed(names))
    assert _accept(ids) == "Moved 3"
    with session_scope() as db:
        assert len({_series(db, i).id for i in ids}) == 1


def test_files_without_runs_keep_their_order(libs):  # noqa: F811
    with session_scope() as db:
        plain = OrganizeItem(comic_id=None, year=2020, number="7")
        assert run_match.filing_order(plain) == (0, 0, 0)
        assert db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id.is_(None))) is None
