"""A title written with "and", "&" or "the" is one series, and one special never makes numbered issues one-shots."""

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, OrganizeItem, Series
from app.services import one_shot_formats, organizer, series_report
from app.services.library import lock
from app.services.series_names import joined_key, library_spelling
from tests.test_series_report import _book, _groups
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib, _library_issues


def _proposed(db, libs, name: str, number: int, year: int) -> OrganizeItem:  # noqa: F811
    comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {number:03d} ({year}).cbz"))
    item = organizer.propose(db, comic)
    db.flush()
    return item


def test_joining_words_do_not_make_another_title():
    assert joined_key("Tshero & Tsother - The Redeemer") == joined_key("Tshero And Tsother: Redeemer")
    assert joined_key("Tshero") != joined_key("Tshero Family") and joined_key("The And") == "and"


def test_a_dump_file_takes_the_librarys_spelling(libs):  # noqa: F811
    with session_scope() as db:
        held = _library_issues(db, "Tsalpha & Tsbeta", [("1", 2002, "issue")])[0]
        lib = _comics_lib(db)
        assert library_spelling(db, lib.id, "Tsalpha and the Tsbeta") == "Tsalpha & Tsbeta"
        assert library_spelling(db, lib.id, "Tsalpha & Tsbeta") is None  # its own spelling already
        item = _proposed(db, libs, "Tsalpha and the Tsbeta", 2, 2002)
        assert item.series == "Tsalpha & Tsbeta"
        organizer.apply_item(db, item, allow_duplicate=True)
        assert db.get(Comic, item.comic_id).series_id == held.series_id
        # two such titles in the library: nothing is guessed
        _library_issues(db, "Tsalpha Tsbeta", [("1", 1990, "issue")])
        assert library_spelling(db, lib.id, "Tsalpha and the Tsbeta") is None


def test_the_report_offers_two_spellings_as_one_series(libs):  # noqa: F811
    with session_scope() as db:
        a = _book(db, "Tsgamma & Tsdelta - The Redeemer", "v01", "1", 2002, head="", first=1, last=3, run_year=None)
        b = _book(db, "Tsgamma and Tsdelta - Redeemer", "v02", "2", 2002, head="", first=1, last=3, run_year=None)
        assert a.series_id != b.series_id
        group = next(g for g in _groups(db, "Tsgamma") if g["action"] == "merge")
        assert group["confidence"] == "medium" and group["evidence"][0][0] == series_report.ONE_RUN
        series_report.apply(db, group["id"])
        db.flush()
        assert a.series_id == b.series_id


def test_a_special_does_not_make_the_run_one_shots(libs):  # noqa: F811
    with session_scope() as db:
        special = _library_issues(db, "Tsepsilon", [("1", 1982, "one_shot")])[0]
        special.number, special.number_value = None, None
        db.flush()
        item = _proposed(db, libs, "Tsepsilon", 2, 1989)
        assert item.format == "issue"


def test_numbered_issues_stored_as_one_shots_are_issues_again(libs):  # noqa: F811
    with session_scope() as db:
        run = _library_issues(db, "Tszeta", [(str(n), 1994, "one_shot") for n in (1, 2, 3)])
        for comic in run:
            comic.series_id = run[0].series_id
            comic.file_name = f"Tszeta {comic.number} (1994).cbz"  # (the helper writes the format into the name)
        lock(run[2], "format")  # the user's own word
        single = _library_issues(db, "Tseta", [("1", 1994, "one_shot")])[0]
        db.flush()
        fixed = one_shot_formats.fix(db)
        assert {run[0].id, run[1].id} <= set(fixed) and not {run[2].id, single.id} & set(fixed)
        assert [c.format for c in run] == ["issue", "issue", "one_shot"] and single.format == "one_shot"
        assert db.scalar(select(Series.id).where(Series.id == run[0].series_id))
