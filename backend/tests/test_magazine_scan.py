"""What a scan files a magazine under (services/magazines.py ``apply_scan``, scanner): the year is the cover's, never the
day the PDF was made; the folders name the title and the year, never a publisher; a file read once keeps its reading in a
later scan of the same place. Invented files."""

import time
from pathlib import Path

from PIL import Image

from app.db import session_scope
from app.services import magazines, scanner, sidecar
from tests.test_magazines import _dump, _mag_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _made_in(path: Path, year: int, shade: int = 120) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("L", (300, 420), shade).save(path, "PDF", creationDate=time.struct_time((year, 6, 1, 0, 0, 0, 0, 1, 0)))
    return path


def _scan(db, lib, path: Path):
    comic = scanner.process_file(db, lib, path, path.stat(), force=True)
    db.flush()
    return comic


def test_the_day_a_pdf_was_made_is_no_cover_date(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        root = Path(mags.path) / "Zz Scan World"
        dated = _scan(db, mags, _made_in(root / "Zz Scan World March 2012.pdf", 2019, 121))
        bare = _scan(db, mags, _made_in(root / "Zz Scan World 45.pdf", 2019, 122))
        folder = _scan(db, mags, _made_in(root / "2013" / "Zz Scan World 46.pdf", 2019, 123))
        assert [(c.number, c.year, c.month) for c in (dated, bare, folder)] == [
            ("3", 2012, 3), ("45", None, None), ("46", 2013, None)]
        comic, item = _dump(db, _made_in(libs / "Dump" / "Magazines" / "Zz Scan World 47.pdf", 2019, 124))
        assert (item.series, item.number, item.year) == ("Zz Scan World", "47", None)


def test_the_folder_of_a_title_is_no_publisher(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        root = Path(mags.path) / "Zz Scan Monde"
        first = _scan(db, mags, _made_in(root / "2014" / "Zz Scan Monde 12.pdf", 2014, 131))
        other = _scan(db, mags, _made_in(Path(mags.path) / "Zz Hobby" / "Zz Scan Monde" / "Zz Scan Monde 13.pdf", 2014, 132))
        assert [(c.series_name, c.publisher_name) for c in (first, other)] == [("Zz Scan Monde", None)] * 2


def test_a_scan_of_the_same_place_keeps_what_the_file_was_filed_as(libs):  # noqa: F811
    """A better reader never moves an issue on its own: the corrections review offers it."""
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        path = _made_in(Path(mags.path) / "Zz Scan Welt" / "Zz Scan Welt 012.pdf", 2015, 141)
        comic = _scan(db, mags, path)
        comic.number, comic.year, comic.title = "99", 1999, "Zz Thema"  # what an older version read
        db.flush()
        sidecar.sidecar_path(path).unlink()  # only the row says it
        again = _scan(db, mags, path)
        assert (again.id, again.number, again.year, again.title) == (comic.id, "99", 1999, "Zz Thema")
        # renamed: the new name is read
        renamed = path.with_name("Zz Scan Welt 013 (2016-02).pdf")
        path.rename(renamed)
        comic.path, comic.file_name = str(renamed), renamed.name
        kept = magazines.stored_reading(comic, mags)
        assert kept is None
