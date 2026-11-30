"""1.3: one number in years far apart is two books (annuals, reprint runs): never quality versions of one another
(services/quality.by_years), in the library and in the Dump (the proposal's year). Made-up names only."""

from app.models import Comic
from app.services import quality


def _c(cid: int, year: int | None, *, pages: int = 30, size: int = 10, fmt: str = "issue") -> Comic:
    return Comic(id=cid, file_name=f"Qx Annual {cid}.cbz", page_count=pages, file_size=size, language="en",
                 format=fmt, number_value=1.0, title=None, year=year, special=False, page_width=0, page_height=0,
                 cover_width=0, cover_height=0, book_id=None, file_role="")


def test_one_number_years_apart_is_no_version():
    a, b, c = _c(1, 1995), _c(2, 1996, pages=60), _c(3, 1998, pages=90)
    # 1995 and 1996 are one book (a cover date may run a year ahead); 1998 is another annual
    marks = quality.mark_versions([a, b, c])
    assert set(marks) == {1, 2} and marks[2]["best"] and marks[1]["lower_quality"]
    assert quality.by_years([a, c]) == [[a], [c]]
    # an undated copy joins the only group; beside two groups it is a version of none
    d = _c(4, None)
    assert quality.by_years([a, d]) == [[a, d]]
    assert quality.by_years([a, c, d]) == [[a], [c]]


def test_the_dump_compares_the_proposals_years():
    a, b = _c(1, None), _c(2, None, pages=60)
    years = {1: 1995, 2: 2001}
    assert quality.mark_versions([a, b], year=lambda m: years[m.id]) == {}
    assert quality.mark_versions([a, b])  # without years: one book


# --- annuals: every year is a series of its own -----------------------------------------------------------------------

from sqlalchemy import select  # noqa: E402

from app.db import session_scope  # noqa: E402
from app.models import Library, Series  # noqa: E402
from app.services.library import annual_year, is_annual  # noqa: E402
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: E402,F401 (fixture)


def test_is_annual_is_a_whole_word():
    assert is_annual("Qx Hero Annual") and is_annual("Qx Hero Annuals") and is_annual("Annual of Qx")
    assert not is_annual("Qx Annualized") and not is_annual(None)


def test_each_year_of_annuals_is_its_own_series(libs):  # noqa: F811
    folder = libs / "Comics" / "Qx3 Hero Annual"
    with session_scope() as db:
        a95 = import_file(db, make_cbz(folder / "Qx3 Hero Annual 001 (1995).cbz"))
        a96 = import_file(db, make_cbz(folder / "Qx3 Hero Annual 001 (1996).cbz"))
        a97 = import_file(db, make_cbz(folder / "Qx3 Hero Annual 1997.cbz"))  # numbered by its year
        again = import_file(db, make_cbz(folder / "Qx3 Hero Annual 001 (1995) (c2c).cbz"))
        assert (a95.series_name, a95.number_value, a95.year) == ("Qx3 Hero Annual", 1.0, 1995)
        assert annual_year(a97, a97.library) == 1997
        assert len({a95.series_id, a96.series_id, a97.series_id}) == 3
        assert again.series_id == a95.series_id  # the same year: the same annual (a copy)
        years = {db.get(Series, c.series_id).year for c in (a95, a96, a97)}
        assert years == {1995, 1996, 1997}
        db.rollback()


def test_a_dump_frame_of_annuals_splits_by_year(libs):  # noqa: F811
    from app.services import organizer

    with session_scope() as db:
        files = [import_file(db, make_cbz(libs / "Dump" / "Qx4" / f"Qx4 Hero Annual 001 ({y}).cbz"))
                 for y in (1995, 1996)]
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        members = []
        for c in files:
            item = organizer.propose(db, c)
            item.library_id = lib.id
            members.append((item, c))
        runs = organizer._dump_runs(db, members)
        assert runs[files[0].id] != runs[files[1].id]
        db.rollback()


# --- collected editions: the card's reprint range, issues they hold are not missing ---------------------------------

def test_issues_an_owned_omnibus_reprints_are_not_missing():
    import json as _json

    from app.models import Series as S
    from app.services.coverage import reprints
    from app.services.missing import missing_numbers

    series = S(id=1, name="Qx5 Hero", key="qx5hero")
    issues = [Comic(id=10 + n, format="issue", number=str(n), number_value=float(n), language="en", series_id=1,
                    missing=False, cv_volume_id=None) for n in (1, 2, 9)]
    omnibus = Comic(id=50, format="omnibus", number="7", number_value=7.0, language="en", series_id=1, missing=False,
                    collected_json=_json.dumps([{"title": "Qx5 Hero", "start": "3", "end": "6", "label": "x"}]),
                    cv_volume_id=None)
    out = missing_numbers(series, issues + [omnibus])
    covered = [m for m in out if m["source"] == "collected"]
    assert covered == [{**covered[0], "first": 3, "last": 6, "label": "#3–6", "in_format": "omnibus", "in_number": "7"}]
    gaps = sorted(m["number_value"] for m in out if m["format"] == "issue" and m["source"] == "gap")
    assert gaps == [7.0, 8.0]  # 3-6 are in the omnibus
    assert reprints(omnibus, "Qx5 Hero") == "#3–6"
    assert reprints(issues[0], "Qx5 Hero") is None
    # an omnibus in another language holds none of this run's issues
    omnibus.language = "pl"
    assert not [m for m in missing_numbers(series, issues + [omnibus]) if m["source"] == "collected"]
