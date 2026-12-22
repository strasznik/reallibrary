"""One title and one start year is one series: an applied AI split of single issues files a run into one series (not
one per issue), and the series report puts runs stored as several series back together."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import organizer, series_report
from app.services.library import assign_series, lock
from tests.test_run_match import _run
from tests.test_series_report import _book, _groups
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def _split_issues(db, libs, name: str, numbers, start: int, *, year: int | None = None) -> list[Comic]:  # noqa: F811
    """Dump issues of an applied AI split (the run starts in ``start``, "a series of its own"), accepted one by one."""
    lib = _comics_lib(db)
    out = []
    for n in numbers:
        comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {n:03d} ({year or start}) s{start}.cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.language, comic.volume = year or start, "en", None
        item = organizer.propose(db, comic)
        db.flush()
        organizer.update_item(db, item, {"run_year": start, organizer.RUN_OWN: True}, propagate=False)
        out.append((item, comic))
    db.flush()
    for item, comic in out:
        target = organizer.accept_target(db, item, comic)
        assert target == ("owner_own_year", start)
        comic.series_id = None
        assign_series(db, comic, lib, target=target)
        db.flush()
    return [c for _, c in out]


def test_the_issues_of_an_applied_split_are_one_series(libs):  # noqa: F811
    with session_scope() as db:
        comics = _split_issues(db, libs, "Onerunhero", range(1, 7), 1997)
        assert len({c.series_id for c in comics}) == 1
        series = db.get(Series, comics[0].series_id)
        assert (series.key, series.year, series.year_locked_by) == ("onerunhero@1997", 1997, "owner")
        # another start year is another run
        later = _split_issues(db, libs, "Onerunhero", (1, 2), 2008)
        assert len({c.series_id for c in later}) == 1 and later[0].series_id != series.id
        db.rollback()


def test_the_issues_of_an_applied_split_join_the_library_run_of_that_year(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Onerunold", 1997, numbers=range(1, 4))
        comics = _split_issues(db, libs, "Onerunold", (4, 5), 1997)
        assert {c.series_id for c in comics} == {run.id}
        db.rollback()


def test_an_issue_the_run_cannot_hold_stays_apart(libs):  # noqa: F811
    with session_scope() as db:
        first = _split_issues(db, libs, "Oneruntwice", (2, 3), 1997)
        other = _split_issues(db, libs, "Oneruntwice", (2,), 1997, year=2004)  # the same number, seven years later
        assert other[0].series_id != first[0].series_id
        db.rollback()


def _pieces(db, name: str, numbers, year: int, **fields) -> list[Series]:
    """A run stored as one series per issue, each with the start-year lock of an applied split."""
    lib = _comics_lib(db)
    out = []
    for i, n in enumerate(numbers, 1):
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} ({year}).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.language, comic.volume = year, "en", None
        s = Series(library_id=lib.id, key=f"{name.lower()}@{year}" + (f"-{i}" if i > 1 else ""), name=name, year=year,
                   year_locked=True, year_locked_by="owner")
        db.add(s)
        db.flush()
        comic.series_id = s.id
        out.append(s)
    for k, v in fields.items():
        setattr(out[-1], k, v)
    db.flush()
    return out


def test_the_report_puts_a_run_stored_as_many_series_together_and_undoes_it(libs):  # noqa: F811
    with session_scope() as db:
        pieces = _pieces(db, "Onerunpieces", range(1, 6), 1997)
        ids = {s.id for s in pieces}
        groups = _groups(db, "Onerunpieces")
        assert [(g["action"], g["confidence"], g["count"]) for g in groups] == [("merge", "high", 4)]
        assert groups[0]["evidence"][0][0] == series_report.ONE_RUN
        done = series_report.apply(db, groups[0]["id"], by="owner")
        db.flush()
        left = [i for i in ids if db.get(Series, i) is not None]
        assert len(left) == 1 and done["moved"] == 4
        assert len(list(db.scalars(select(Comic.id).where(Comic.series_id == left[0])))) == 5
        assert _groups(db, "Onerunpieces") == []
        series_report.undo(db, done["fix_id"])
        assert {s.id for s in db.scalars(select(Series).where(Series.name == "Onerunpieces"))} == ids
        db.rollback()


def test_the_report_keeps_apart_what_is_not_one_run(libs):  # noqa: F811
    with session_scope() as db:
        # the same number years apart
        a, b = _pieces(db, "Onerunclash", (1, 2), 1997)
        old = db.scalar(select(Comic).where(Comic.series_id == a.id))
        new = db.scalar(select(Comic).where(Comic.series_id == b.id))
        new.number, new.number_value, new.year = old.number, old.number_value, 2004
        # a pinned name, another ComicVine volume, a comic filed by hand
        pinned = _pieces(db, "Onerunpinned", (1, 2), 1997, name_locked=True, name_locked_by="owner")[-1]
        c, d = _pieces(db, "Onerunvolume", (1, 2), 1997)
        c.cv_volume_id, d.cv_volume_id = 880001, 880002
        e, f = _pieces(db, "Onerunhand", (1, 2), 1997)
        for s in (e, f):
            lock(db.scalar(select(Comic).where(Comic.series_id == s.id)), "series_name")
        db.flush()
        for name in ("Onerunclash", "Onerunvolume", "Onerunhand"):
            assert not [g for g in _groups(db, name) if g["action"] == "merge"], name
        # a pinned series may take the run's other pieces, but is never folded into one of them
        for g in _groups(db, "Onerunpinned"):
            assert pinned.id not in {s["series_id"] for s in g["sources"]}
        db.rollback()


def test_editions_of_the_pieces_go_with_the_run(libs):  # noqa: F811
    with session_scope() as db:
        pieces = _pieces(db, "Onerunbook", (1, 2, 3), 1997)
        book = _book(db, "Onerunbook", "v01", "1", 1998, head="Onerunbook", first=1, last=3, run_year=1997,
                     into=pieces[2])
        groups = [g for g in _groups(db, "Onerunbook") if g["action"] == "merge"]
        assert len(groups) == 1
        series_report.apply(db, groups[0]["id"], by="owner")
        db.flush()
        assert len({c.series_id for c in db.scalars(select(Comic).where(Comic.series_name == "Onerunbook"))}) == 1
        assert db.get(Comic, book.id).series_id in {s.id for s in pieces}
        db.rollback()


def test_an_edition_of_the_same_title_and_year_is_offered_as_check_first(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Onerunmini", 2007, numbers=range(1, 5))
        lib = db.get(Library, run.library_id)
        book = import_file(db, make_cbz(Path(lib.path) / "Onerunmini" / "Onerunmini TPB (2007).cbz"))
        book.series_name, book.format, book.number, book.number_value = "Onerunmini", "tpb", None, None
        book.year, book.language, book.volume = 2007, "en", None
        alone = Series(library_id=run.library_id, key="onerunmini@2007-9", name="Onerunmini", year=2007)
        db.add(alone)
        db.flush()
        book.series_id = alone.id
        db.flush()
        groups = [g for g in _groups(db, "Onerunmini") if g["action"] == "merge"]
        assert [(g["confidence"], g["target"]["series_id"], g["count"]) for g in groups] == [("medium", run.id, 1)]
        db.rollback()


def test_a_series_that_shows_a_year_its_files_deny_takes_nothing_in(libs):  # noqa: F811
    with session_scope() as db:
        a, b = _pieces(db, "Onerundenied", (2, 3), 2013)
        for c in db.scalars(select(Comic).where(Comic.series_id == a.id)):
            c.year = 2022  # #2 of 2022 is no issue of a 2013 run
        db.flush()
        assert not [g for g in _groups(db, "Onerundenied") if g["action"] == "merge"]
        # the file names the run's year itself: its date is a reprint's or a scan's
        for c in db.scalars(select(Comic).where(Comic.series_id == a.id)):
            c.volume = 2013
        db.flush()
        assert [g["count"] for g in _groups(db, "Onerundenied") if g["action"] == "merge"] == [1]
        db.rollback()


def test_a_minus_one_issue_does_not_date_the_run(libs):  # noqa: F811
    from app.services import run_match
    with session_scope() as db:
        run = _run(db, "Onerunflash", 1989, numbers=range(1, 6))
        extra = _pieces(db, "Onerunflash", (7,), 1997)[0]
        comic = db.scalar(select(Comic).where(Comic.series_id == extra.id))
        comic.number, comic.number_value, comic.series_id = "-1", -1.0, run.id
        run.run_start = run.run_source = run.cv_volume_id = None
        run.year_locked = False
        db.flush()
        recs = [run_match._row_rec(c) for c in db.scalars(select(Comic).where(Comic.series_id == run.id))]
        assert run_match.series_run(run, recs, {})[0] == 1989
        db.rollback()
