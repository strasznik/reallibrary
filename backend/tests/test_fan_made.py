"""Fan-made collections (``services/fan_made.py``) and the issues read from page names (``services/page_contents.py``).
Invented names."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import DuplicateGroup, DuplicateMember, OrganizeItem
from app.services import collected, contents_text, duplicates, fan_made, isbn, library, mixed_runs, organizer, replace, run_split
from app.services import series_match as M
from app.services.filename_parser import series_key
from app.services.library import assign_series
from app.services.page_contents import from_names
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _pages(*issues: tuple[str, int], ext: str = "jpg") -> list[str]:
    """("Example Hero 001", 22): 22 pages of that issue."""
    return [f"{name}-{page:03d}.{ext}" for name, count in issues for page in range(1, count + 1)]


def _labels(names, own="Example Hero Omnibus"):
    return [r.label() for r in from_names(names, own)]


def test_page_names_tell_the_issues():
    run = [(f"Example Hero {n:03d}", 22) for n in range(1, 7)]
    assert _labels(_pages(*run)) == ["Example Hero #1–6"]
    assert _labels(_pages(*run, ("Example Hero Annual 001", 38), ("Other Guard 012", 24))) == \
        ["Example Hero #1–6", "Example Hero Annual #1", "Other Guard #12"]
    # a folder per issue, with the scan's own words behind the number
    names = [f"book/{k:02d} Example Hero {n:03d} (2014) (digital) (Zq-Group)/{p:02d}.jpg"
             for k, n in enumerate((7, 8, 9), 1) for p in range(20)]
    assert _labels(names) == ["Example Hero #7–9"]
    # the file's place in front, underscores, double pages
    names = [f"{k:03d}_Example_Hero_(2015-)_{n:03d}-{p:03d}.jpg" for k, (n, p) in
             enumerate((n, p) for n in (3, 4) for p in range(25))]
    assert _labels(names) == ["Example Hero #3–4"]
    assert _labels(_pages(("Example Hero 001", 20), ("Example Hero 002", 20)) + ["Example Hero 002-021-022.jpg"]) == \
        ["Example Hero #1–2"]


@pytest.mark.parametrize("names", [
    _pages(("Example Hero Omnibus v01", 300)),  # a printed book
    [f"{n:03d}.jpg" for n in range(300)],
    [f"Example Hero Omnibus - c{n:03d}-{p:03d}.jpg" for n in range(1, 9) for p in range(22)],  # its chapters
    [f"Example Hero/Part {n} ({p:02d}).jpg" for n in range(1, 9) for p in range(22)],
    [f"EH{n:02d} - {p:02d}.jpg" for n in range(1, 9) for p in range(22)],  # somebody's own order
    _pages(("Example Hero 001", 30), ("Example Hero 002", 5)),  # too short
    _pages(("Example Hero 001", 22), ("Example Hero 002", 22)) + [f"{n:03d}.jpg" for n in range(200)],
    _pages(("Example Hero Annual 2014", 40), ("Example Hero Annual 2015", 40)),  # years
])
def test_other_page_names_tell_nothing(names):
    assert from_names(names, "Example Hero Omnibus v01") == []


def test_the_makers_own_numbers_are_no_issue_numbers():
    # "004.5" files an issue of another title between #4 and #5
    names = _pages(*[(f"Example Hero {n}", 22) for n in ("004", "004.5", "005")])
    assert _labels(names) == ["Example Hero #4–5"]
    assert _labels(_pages(("Example Hero 024", 22), ("Example Hero 024.1", 22))) == ["Example Hero #24", "Example Hero #24.1"]
    # a second volume counted from #1 again
    names = _pages(*[(f"Example Hero {n:03d}", 22) for n in range(1, 9)])
    assert _labels(names, "Example Hero Omnibus Vol. 2 (Fan-Made)") == []
    assert _labels(names, "Example Hero Omnibus Vol. 1 (Fan-Made)") == ["Example Hero #1–8"]


@pytest.mark.parametrize("text, expected", [
    ("Example Hero Omnibus v01 (Fan-Made).cbz", True), ("Example Hero by Ann Writer (fan made) (2018).cbz", True),
    ("Example Hero_FanMade.cbr", True), ("Example Hero (Unofficial Collection).cbz", True),
    ("Example Hero - Fan Edit.cbz", True), ("Example Hero Omnibus v01.cbz", False),
    ("Example Fan Collector 01.cbz", False), ("The Unofficial Example Guide.cbz", False),
    ("Stefan Made 01.cbz", False), ("", False), (None, False)])
def test_fan_made_is_a_word_of_the_name(text, expected):
    assert fan_made.named(text) is expected


def _comic(file_name, cid=1, **kw):
    values = {"title": None, "edition_line": None, "original_name": None, "format": "omnibus", "locked_fields_json": "[]",
              "isbn": None, "isbn_source": None, "isbn_alternates": None, "isbn_lookup": None, "isbn_meta_json": None,
              "cover_hash": None, "page_count": 300,
              "number_value": 1.0, "number_last": None, "language": "en", "special": False, "book_id": None,
              "missing": False, "trashed": False, "year": 2018, "volume": None, "meta_source": "filename"} | kw
    return SimpleNamespace(id=cid, file_name=file_name, **values)


def test_a_fan_made_book_is_no_copy_of_a_printed_one():
    printed, fan = _comic("Example Hero Omnibus v01.cbz"), _comic("Example Hero Omnibus v01 (Fan-Made).cbz", 2)
    assert fan_made.fan_made(fan) and not fan_made.fan_made(printed)
    assert fan_made.fan_made(_comic("Example Hero Omnibus v01.cbz", original_name="Example Hero (fan-made).cbz"))
    assert not fan_made.fan_made(_comic("Example Hero 001 (fan-made cover).cbz", format="issue"))
    assert not duplicates.same_book(printed, fan)
    assert duplicates.same_book(fan, _comic("Example Hero Omnibus Vol. 1 (fan made) v2.cbz", 3))
    # ... and its number no sign of a second run in the series
    assert mixed_runs._book_repeats([printed, fan]) == []


def test_the_isbn_on_its_pages_is_of_another_book():
    fan, printed = _comic("Example Hero Omnibus (Fan-Made).cbz"), _comic("Example Hero Omnibus.cbz")
    assert not isbn.apply(fan, [("9780306406157", "indicia")]) and fan.isbn is None
    assert isbn.apply(printed, [("9780306406157", "indicia")]) and printed.isbn == "9780306406157"


def test_its_year_is_no_year_of_print():
    """A book printed in 2012 cannot reprint issues of 2014; a file somebody labelled 2012 can."""
    ranges = '[{"title": "Example Hero", "start": "1", "end": "12", "year": null}]'

    def rec(name):
        return M.rec_from_comic(_comic(name, series_name="Example Hero", year=2012, collected_json=ranges))

    assert rec("Example Hero Omnibus v01.cbz").year == 2012
    fan = rec("Example Hero Omnibus v01 (Fan-Made).cbz")
    assert fan.year is None and fan.fan
    issues = [M.Rec(id=100 + n, name="Example Hero", fmt="issue", number=float(n), year=2014) for n in range(1, 13)]
    book = M.Rec(id=50, name="Example Hero", fmt="omnibus", number=1.0, year=2016, title="The Long Night",
                 ranges=({"title": "Example Hero", "start": "1", "end": "12", "year": 2014},))
    view = M.SeriesView(id=7, name="Example Hero", run=2014, exact=True, members=[*issues, book])
    fan.title = "The Complete Collection"
    got = M.decide(fan, [view])
    assert (got.action, got.series_id) == ("join", 7)  # the printed volume 1 beside it does not stop it


NAMES = _pages(*[(f"Example Hero {n:03d}", 22) for n in range(1, 7)])
OTHER_LIST = "COLLECTING OTHER GUARD (2009) #1-6 AND ANNUAL #1"


class _Book:
    solid = False

    def __init__(self, *_a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self, name):
        return name.encode()


@pytest.fixture
def ocr(monkeypatch):
    """The text every page of the file has; the pages looked at."""
    state = {"text": "", "looked": []}
    monkeypatch.setattr(collected, "open_container", _Book)
    monkeypatch.setattr(collected, "tesseract_available", lambda: True)
    monkeypatch.setattr(collected, "_ocr_image", lambda data, _l: state["looked"].append(data) or state["text"])
    monkeypatch.setattr(collected, "_read_closely", lambda *_a: pytest.fail("the names are enough"))
    return state


def _find(own):
    ranges, sentence, source = collected.find_in_file("x.cbz", NAMES, len(NAMES), "eng", True, None, own)
    return [r.label() for r in ranges], sentence, source


def test_a_fan_made_book_is_read_from_its_page_names(ocr):
    ocr["text"] = OTHER_LIST  # the indicia of a book its pages were taken from
    assert _find("Example Hero Omnibus (Fan-Made).cbz") == (["Example Hero #1–6"], "Example Hero #1–6", "pages")
    assert ocr["looked"] == []  # no page is opened


def test_a_printed_list_goes_before_page_names(ocr):
    assert _find("Example Hero Omnibus.cbz")[2] == "pages"  # nothing printed: the names, without a closer look
    assert ocr["looked"]
    ocr["text"] = "COLLECTING EXAMPLE HERO (2014) #1-6 AND ANNUAL #1"
    labels, _sentence, source = _find("Example Hero Omnibus.cbz")
    assert source == "ocr" and len(labels) == 2


def test_the_update_task_reads_page_names_without_the_file(monkeypatch):
    monkeypatch.setattr(contents_text, "find_in_file", lambda *_a, **_k: pytest.fail("no file is opened"))
    book = _comic("Example Hero Omnibus (Fan-Made).cbz", path="/tmp/x.cbz", series_name="Example Hero",
                  collected_source="ocr", collected_raw=OTHER_LIST)
    got = contents_text.read_again(book, None, NAMES, {"ocr_langs": "eng", "ocr_enabled": True})
    assert got.source == "pages" and [r.label() for r in got.reading.ranges] == ["Example Hero #1–6"]


def _book(db, path, year):
    comic = import_file(db, make_cbz(path))
    comic.format, comic.number, comic.number_value, comic.year, comic.language = "omnibus", "1", 1.0, year, "en"
    comic.series_id = None
    assign_series(db, comic, comic.library)
    db.flush()
    return comic


def test_a_fan_made_volume_1_stays_beside_the_published_one(libs):  # noqa: F811
    folder = libs / "Comics" / "Fanbound"
    with session_scope() as db:
        printed = _book(db, folder / "Fanbound Hero Omnibus v01 (2012).cbz", 2012)
        fan = _book(db, folder / "Fanbound Hero Omnibus v01 (2018) (Fan-Made).cbz", 2018)
        assert fan.series_id == printed.series_id  # another year of a published volume 1 would start a run
        again = _book(db, folder / "Fanbound Hero Omnibus v01 (2020).cbz", 2020)
        assert again.series_id != printed.series_id
        printed.cover_hash = fan.cover_hash = "0" * 16
        assert not run_split.plan(db, printed.series)["mixed"]
        db.commit()
        duplicates.detect(db)
        members = [{m.comic_id for m in g.members} for g in db.scalars(select(DuplicateGroup).join(DuplicateMember)
                                                                       .where(DuplicateMember.comic_id == fan.id))]
        assert members == []


def test_a_fan_made_dump_file_replaces_no_published_book(libs):  # noqa: F811
    with session_scope() as db:
        printed = _book(db, libs / "Comics" / "Fandump" / "Fandump Hero Omnibus v01 (2012).cbz", 2012)

        def dump(name):
            comic = import_file(db, make_cbz(libs / "Dump" / name))
            comic.format, comic.number_value, comic.year, comic.language = "omnibus", 1.0, 2012, "en"
            comic.series_name = printed.series_name
            db.flush()
            return comic

        fan, scan = dump("Fandump Hero Omnibus v01 (2012) (Fan-Made).cbz"), dump("Fandump Hero Omnibus v01 (2012) (scan).cbz")
        assert replace.replacement_check(db, fan) == (None, [])
        assert replace.replacement_check(db, scan)[0].id == printed.id
        # two volume 1 of two years: no two runs on the Dump page either
        fan.year = 2018
        organizer.propose(db, fan)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == fan.id))
        item.format, item.number, item.year = "omnibus", "1", 2018
        stand_in = organizer._stand_in(db, item, fan)
        assert fan.id not in organizer._volume_dump_runs(db, [(item, fan, stand_in)])
        assert library._pick_run(db, stand_in, printed.library, series_key(item.series)).id == printed.series_id
