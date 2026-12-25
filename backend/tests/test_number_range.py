"""Files that hold a range of numbers ("c001-010", "v01-03"; services/number_range.py) and long chapters: what the
scan stores, what a rescan, a new database and the user's edit keep, and which rules see the whole range (missing
numbers, coverage, new volumes) or both ends (versions, duplicates, replacing). Invented names only."""

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import delete, func, select

from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Library, OrganizeItem, Series
from app.services import duplicates, mixed_runs, number_range, organizer, quality, replace, sidecar
from app.services.coverage import series_coverage
from app.services.filename_parser import parse_filename
from app.services.formats import detect_format, evident_class
from app.services.missing import missing_numbers
from app.services.releases import owned_numbers
from tests.test_file_safety_0_26 import H, _admin
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


def make(path: Path, pages: int, info: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            buf = io.BytesIO()
            Image.new("RGB", (16, 24), (i % 250, 20, 20)).save(buf, "JPEG", comment=f"{path} {i}".encode())
            zf.writestr(f"{i:04d}.jpg", buf.getvalue())
        if info:
            zf.writestr("ComicInfo.xml", f'<?xml version="1.0"?><ComicInfo>{info}</ComicInfo>')
    return path


@pytest.fixture(autouse=True)
def _clean():
    """What a test made leaves the shared database again."""
    with session_scope() as db:
        last = db.scalar(select(func.max(Comic.id))) or 0
    yield
    with session_scope() as db:
        mine = list(db.scalars(select(Comic.id).where(Comic.id > last)))
        groups = set(db.scalars(select(DuplicateMember.group_id).where(DuplicateMember.comic_id.in_(mine))))
        db.execute(delete(DuplicateMember).where(DuplicateMember.group_id.in_(groups)))
        db.execute(delete(DuplicateGroup).where(DuplicateGroup.id.in_(groups)))
        db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id.in_(mine)))
        series = set(db.scalars(select(Comic.series_id).where(Comic.id.in_(mine), Comic.series_id.is_not(None))))
        for comic in db.scalars(select(Comic).where(Comic.id.in_(mine))):
            db.delete(comic)
        db.flush()
        db.execute(delete(Series).where(Series.id.in_(series)))


def manga_library(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "manga"))
    if lib is None:
        lib = Library(name="Manga", path=str(root / "Manga"), kind="manga", sort_order=1)
        db.add(lib)
        db.flush()
    return lib


def scan(db, root: Path, name: str, pages: int = 6, info: str = "") -> Comic:
    lib = manga_library(db, root)
    series = parse_filename(name).series or "Unnamed"
    return import_file(db, make(Path(lib.path) / series / name, pages, info))


def c(number, fmt="issue", last=None, **kw):
    kw.setdefault("cv_volume_id", None)
    return SimpleNamespace(number=str(number), number_value=float(number), number_last=last and str(last), format=fmt,
                           year=None, volume=None, language=None, collected_json="[]", collected_status="na",
                           special=False, book_id=None, missing=False, file_name=f"{number}.cbz", title=None,
                           locked_fields_json="[]", library=SimpleNamespace(kind="manga"), **kw)


# --- the numbers of a range -------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, ends", [
    ("1-10", ("1", "10")), ("001 – 010", ("1", "10")), ("10.5-12", ("10.5", "12")), ("1-1", None), ("12-1", None),
    ("1-10a", None), ("5", None), ("", None), (None, None), ("1-20000", None), ("2023-24", None), ("-1-5", None)])
def test_a_typed_range(text, ends):
    assert number_range.parse(text) == ends


def test_the_numbers_a_file_holds():
    assert number_range.whole_numbers(c(1, last=4)) == [1, 2, 3, 4]
    assert number_range.whole_numbers(c(10.5, last=13)) == [11, 12, 13]
    assert number_range.whole_numbers(c(0, last=2)) == [1, 2]
    assert number_range.whole_numbers(c(10.5)) == [] and number_range.whole_numbers(c(7)) == [7]
    assert number_range.values(c(10.5, last=12)) == [10.5, 11, 12]
    assert number_range.values(c(10.5)) == [10.5]
    assert number_range.last_value(c(5, last=5)) is None and number_range.last_value(c(5)) is None


def test_another_number_takes_the_range_away():
    comic = Comic(number="1", number_last="10")
    comic.number = "1"
    assert comic.number_last == "10"
    comic.number = "5"
    assert comic.number_last is None


# --- the format -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, pages, manga, fmt", [
    ("Silver Fox Diary Ch. 001.cbz", 95, True, "issue"),  # a long first chapter
    ("Tower Climber Ep. 14.cbz", 130, True, "issue"),  # a webtoon cut into slices
    ("Tower Climber Ch. 014.cbz", 130, False, "issue"),
    ("Silver Fox Diary c001-010.cbz", 500, True, "issue"),
    ("Silver Fox Diary v01-03.cbz", 570, True, "manga"),  # three volumes in one file, no omnibus
    ("Silver Fox Diary v01-03.cbz", 570, False, "omnibus"),  # a comics library as before
    ("Silver Fox Diary v01.cbz", 190, True, "manga"),
    ("Silver Fox Diary v01.cbz", 600, True, "omnibus"),  # one number, so thick: an edition that binds several
    ("Silver Fox Diary 097.cbz", 30, True, "issue"),
    ("Silver Fox Diary Omnibus v01-03.cbz", 1500, True, "omnibus"),
    ("Silver Fox Diary Deluxe Edition v01.cbz", 500, True, "omnibus"),
    ("Silver Fox Diary Deluxe Edition v01.cbz", 240, True, "manga"),
    ("Northern Lights Deluxe Edition v01.cbz", 500, False, "tpb"),  # a comic: from 675 pages, as before
    ("Northern Lights Deluxe Edition v01.cbz", 700, False, "omnibus")])
def test_the_format_of_long_files(name, pages, manga, fmt):
    parsed = parse_filename(name)
    assert detect_format(page_count=pages, filename_hint=parsed.format_hint, comicinfo_format=None,
                         number=parsed.number, number_kind=parsed.number_kind, manga=manga,
                         pack=bool(parsed.last)) == fmt


def test_a_chapter_is_evidently_a_single_issue():
    assert evident_class("issue", page_count=130, number_kind="chapter", filename_hint=None) == "single"
    assert evident_class("issue", page_count=130, number_kind="issue", filename_hint=None) is None
    assert evident_class("tpb", page_count=130, number_kind="chapter", filename_hint=None) == "collected"


# --- what a scan stores and keeps -------------------------------------------------------------------------------

def test_scan_rescan_and_a_new_database(libs):  # noqa: F811
    with session_scope() as db:
        chapters = scan(db, libs, "Rngscan Fox c001-010.cbz", 120)
        assert (chapters.number, chapters.number_last, chapters.number_kind, chapters.format) \
            == ("1", "10", "chapter", "issue")
        assert sidecar.read(chapters.path)["number_last"] == "10"
        single = scan(db, libs, "Rngscan Fox Tome 05.cbz", 100)  # a word only the newer name forms know
        assert (single.number, single.number_last, single.number_kind, single.format) == ("5", None, "vol", "manga")
        assert "number_last" not in sidecar.read(single.path)
        ids, paths = [chapters.id, single.id], [chapters.path, single.path]
    from app.services import scanner

    with session_scope() as db:  # the file changed on disk: read again with the older name forms
        for cid in ids:
            comic = db.get(Comic, cid)
            scanner.process_file(db, comic.library, Path(comic.path), Path(comic.path).stat(), force=True)
        assert [(x.number, x.number_last, x.number_kind) for x in (db.get(Comic, i) for i in ids)] \
            == [("1", "10", "chapter"), ("5", None, "vol")]
        for cid in ids:
            db.delete(db.get(Comic, cid))
    with session_scope() as db:  # the database is lost: name and sidecar say it all again
        again = [import_file(db, Path(p)) for p in paths]
        assert [(x.number, x.number_last, x.number_kind) for x in again] == [("1", "10", "chapter"), ("5", None, "vol")]


def test_the_users_number_wins(libs):  # noqa: F811
    with session_scope() as db:
        comic_id = scan(db, libs, "Rngedit Fox c001-010.cbz", 30).id
        volume_id = scan(db, libs, "Rngedit Fox v02.cbz", 100).id
        path = db.get(Comic, comic_id).path
    client = _admin()
    try:
        def edit(cid, number):
            res = client.patch(f"/api/comics/{cid}", json={"number": number}, headers=H)
            assert res.status_code == 200, res.text
            return tuple(res.json()[k] for k in ("number", "number_last", "number_kind"))

        assert edit(comic_id, "1") == ("1", None, "chapter")  # only the first chapter after all
        assert edit(comic_id, "3-7") == ("3", "7", "chapter")
        assert edit(comic_id, "12") == ("12", None, "chapter")
        assert edit(volume_id, "4") == ("4", None, "vol")
        assert edit(volume_id, "") == (None, None, "none")
        assert edit(comic_id, "1") == ("1", None, "chapter")
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:  # a new database: the locked number of the sidecar, not the name's range
        db.delete(db.get(Comic, comic_id))
        db.flush()
        again = import_file(db, Path(path))
        assert (again.number, again.number_last) == ("1", None)


def test_a_range_goes_from_the_dump_to_the_library(libs):  # noqa: F811
    with session_scope() as db:
        manga = manga_library(db, libs)
        items = []
        for name, pages in (("Rngdump Fox v01-03.cbz", 480), ("Rngdump Fox c020-029.cbz", 200),
                            ("Rngdump Fox Deluxe Edition v01.cbz", 500), ("Rngdump Fox v04.cbz", 190)):
            comic = import_file(db, make(libs / "Dump" / name, pages))
            item = organizer.propose(db, comic)
            organizer.update_item(db, item, {"library_id": manga.id}, propagate=False)
            organizer.propose(db, comic)
            items.append(item)
        assert [i.format for i in items] == ["manga", "issue", "omnibus", "manga"]
        for item in items:
            organizer.apply_item(db, item)
        filed = [i.comic for i in items]
        assert [(x.number, x.number_last, x.format) for x in filed] == [
            ("1", "3", "manga"), ("20", "29", "issue"), ("1", None, "omnibus"), ("4", None, "manga")]
        assert len({x.series_id for x in filed}) == 1
        assert missing_numbers(db.get(Series, filed[0].series_id), filed) == []


def test_the_name_written_by_a_rename_is_read_back():
    for number, last, fmt, name in (("7", None, "issue", "Ch. 007"), ("1", "10", "issue", "Ch. 001-010"),
                                    ("10.5", None, "issue", "Ch. 010.5"), ("7", None, "manga", "Vol. 07"),
                                    ("1", "3", "manga", "Vol. 01-03"), ("2", None, "omnibus", "Vol. 02")):
        assert organizer.format_number(number, fmt, "manga", 3, last) == name
        parsed = parse_filename(f"Silver Fox Diary {name} (2012).cbz")
        assert (parsed.series, parsed.number, parsed.last) == ("Silver Fox Diary", number, last)
        assert parsed.number_kind == ("chapter" if fmt == "issue" else "vol")
    assert organizer.format_number("7", "issue", "comic", 3) == "#007"
    assert organizer.format_number("7", "tpb", "comic", 3) == "Vol. 07"


# --- the rules that ask which numbers there are ------------------------------------------------------------------

def test_missing_coverage_and_new_volumes_know_the_range():
    series = SimpleNamespace(name="Silver Fox Diary", library=SimpleNamespace(kind="manga"), cv_volume_id=None,
                             cv_issue_count=None)
    chapters = [c(1, last=10, id=1), c(11, last=20, id=2), c(23, id=3)]
    assert [m["number"] for m in missing_numbers(series, chapters)] == ["21", "22"]
    found = series_coverage("Silver Fox Diary", chapters)
    assert [n["n"] for n in found["numbers"] if n["status"] == "missing"] == ["21", "22"]
    assert found["stats"]["issue"] == 21 and found["numbers"][4]["issue_ids"] == [1]
    assert [m["number"] for m in missing_numbers(series, [c(1, "manga", last=3, id=1), c(5, "manga", id=2)])] == ["4"]
    assert owned_numbers([c(1, "manga", last=3)], manga=True) == {1, 2, 3}


# --- the rules that ask whether two files are one book ----------------------------------------------------------------

def test_a_range_is_no_version_or_copy_of_its_first_number(libs):  # noqa: F811
    with session_scope() as db:
        first = scan(db, libs, "Rngdupe Fox c001.cbz", 12)
        ten = scan(db, libs, "Rngdupe Fox c001-010.cbz", 40)
        ten_again = scan(db, libs, "Rngdupe Fox c001-010 (Group).cbz", 40)
        five = scan(db, libs, "Rngdupe Fox c001-005.cbz", 14)
        assert len({x.series_id for x in (first, ten, ten_again, five)}) == 1
        for x in (first, ten, ten_again, five):
            x.cover_hash = "5a5a5a5a5a5a5a5a"  # they all start with the same page
            x.year = x.cv_issue_id = None
        assert quality.version_key(first) != quality.version_key(ten) != quality.version_key(five)
        assert quality.version_key(ten) == quality.version_key(ten_again)
        assert mixed_runs._book_repeats([first, ten, five]) == []
        db.flush()
        duplicates.detect(db)
        mine = {first.id, ten.id, ten_again.id, five.id}
        found = [{m.comic_id for m in g.members} for g in db.scalars(select(DuplicateGroup))
                 if {m.comic_id for m in g.members} & mine]
        assert found == [{ten.id, ten_again.id}]


def test_a_range_never_replaces_a_library_file(libs):  # noqa: F811
    with session_scope() as db:
        library = {name: scan(db, libs, f"Rngrepl Fox {name}.cbz", 100) for name in ("v01", "v04-06")}
        for x in library.values():
            x.cover_hash, x.year = "5a5a5a5a5a5a5a5a", None
        db.flush()

        def candidate(name):
            comic = import_file(db, make(libs / "Dump" / f"Rngrepl Fox {name}.cbz", 130))
            comic.format, comic.cover_hash, comic.language = "manga", "5a5a5a5a5a5a5a5a", library["v01"].language
            db.flush()
            found = replace.replacement_check(db, comic)
            assert replace.replacement_check(db, comic, replace.replacement_index(db)) == found
            return found[0]

        assert candidate("v01-03") is None and candidate("v04") is None
        assert candidate("v01 (Group)") is library["v01"]
        assert candidate("v04-06 (Group)") is library["v04-06"]


def test_the_list_of_a_series_carries_the_range(libs):  # noqa: F811
    from app.api.common import comic_summary, next_to_read
    from app.api.opds import _comic_title

    with session_scope() as db:
        ten = scan(db, libs, "Rnglist Fox c001-010.cbz", 40)
        assert comic_summary(ten)["number_last"] == "10"
        assert _comic_title(ten) == "Rnglist Fox Ch. 1-10"
        assert next_to_read([ten], {}) is ten
        item = organizer.propose(db, ten)
        from app.api.manage import _item_dict

        assert _item_dict(item, ten)["number_last"] == "10"
        item.number = "2"
        assert _item_dict(item, ten)["number_last"] is None
        assert json.loads(ten.locked_fields_json or "[]") == []


def test_the_card_and_the_page_of_a_series_offer_the_same_next_file(libs):  # noqa: F811
    """Volume 1 is read in English; volumes 1 to 3 in one Polish file are another book, not its translation."""
    from app.api.library import _list_series, get_series
    from app.models import ReadProgress, User

    with session_scope() as db:
        one, three = (scan(db, libs, f"Rngcard Fox {name}.cbz", 40) for name in ("v01", "v01-03"))
        one.language, three.language, three.format = "en", "pl", one.format
        three.series_id = one.series_id
        user = User(username="rngcard-reader", password_hash="x")
        db.add(user)
        db.flush()
        db.add(ReadProgress(user_id=user.id, comic_id=one.id, page=39, completed=True))
        db.flush()
        card = next(s for s in _list_series(db, user, library_id=one.library_id) if s["id"] == one.series_id)
        assert card["next_comic_id"] == get_series(one.series_id, db, user)["next_comic_id"] == three.id
        db.rollback()


def test_gaps_are_stretches():
    assert number_range.gaps({1, 2, 6}) == [(3, 5)]
    assert number_range.gaps({4, 6}, 1) == [(1, 3), (5, 5)]
    assert number_range.gaps([], 1) == [] and number_range.gaps({3}, 3) == []
    assert number_range.gaps({1, 20230115}) == [(2, 20230114)]
