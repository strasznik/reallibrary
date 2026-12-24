"""Which way the pages of a file turn (services/reading_direction.py): what the file says, webtoon strips, the user's
own choice above all. Invented names only."""

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from app import jobs, migrations
from app.db import get_engine, session_scope
from app.models import Comic, Library
from app.services import organizer, scanner
from app.services.comicinfo import ComicInfo, parse_comicinfo
from app.services.library import detect_dump_manga, lock, save_sidecar
from app.services.reading_direction import is_strip, of_file
from tests.test_file_safety_0_26 import H, _admin
from tests.test_number_range import _clean, manga_library  # noqa: F401 (autouse fixture)
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

PAGE, STRIP, FOLD = (16, 24), (10, 80), (60, 24)


def make(path: Path, sizes, info: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i, size in enumerate(sizes):
            buf = io.BytesIO()
            Image.new("RGB", size, (i % 250, 90, 20)).save(buf, "JPEG", comment=f"{path} {i}".encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        if info:
            zf.writestr("ComicInfo.xml", f'<?xml version="1.0"?><ComicInfo>{info}</ComicInfo>')
    return path


def scan(db, root, name, sizes=(PAGE,) * 8, info=""):
    return import_file(db, make(Path(manga_library(db, root).path) / "Rdir" / name, sizes, info))


def test_what_comicinfo_says():
    def read(value):
        info = parse_comicinfo(f"<ComicInfo><Series>X</Series><Manga>{value}</Manga></ComicInfo>".encode())
        return info.manga, info.rtl

    assert read("YesAndRightToLeft") == (True, True) and read("Yes") == (True, False)
    assert read("No") == (False, False) and read("Unknown") == (None, False) and read("") == (None, False)


@pytest.mark.parametrize("info, stem, series, size, direction", [
    (ComicInfo(manga=True, rtl=True), "Tower Climber 014 [Webtoon]", "Tower Climber", STRIP, "rtl"),
    (ComicInfo(manga=False), "Silver Fox v01", "Silver Fox", PAGE, "ltr"),
    (ComicInfo(manga=True), "Silver Fox v01", "Silver Fox", PAGE, None),
    (ComicInfo(tags={"genre": ["Action", "Webtoon"]}), "Tower Climber 014", "Tower Climber", None, "ltr"),
    (ComicInfo(publisher="WEBTOON Example"), "Tower Climber 014", "Tower Climber", None, "ltr"),
    (ComicInfo(tags={"genre": ["Action"]}), "Tower Climber 014", "Tower Climber", None, None),
    (None, "Tower Climber 014 [Webtoon]", "Tower Climber", None, "ltr"),
    (None, "My Webtoon Diary 03", "My Webtoon Diary", None, None),  # the word is the title
    (None, "Tower Climber 014", "Tower Climber", STRIP, "ltr"),
    (None, "Tower Climber 014", "Tower Climber", PAGE, None),
    (None, "Tower Climber 014", "Tower Climber", None, None)])
def test_what_a_file_says(info, stem, series, size, direction):
    assert of_file(info, stem, series, *(size or (None, None))) == direction


def test_a_strip_is_no_printed_page():
    assert is_strip(800, 8000) and is_strip(690, 2100)
    assert not is_strip(800, 1200) and not is_strip(800, 2400) and not is_strip(1600, 1200) and not is_strip(None, 9)


def test_the_scan_of_a_manga_library(libs):  # noqa: F811
    with session_scope() as db:
        volume = scan(db, libs, "Rdira Fox v01.cbz")
        western = scan(db, libs, "Rdira Fox v02.cbz", info="<Series>Rdira Fox</Series><Manga>No</Manga>")
        webtoon = scan(db, libs, "Rdirb Climber Ch. 014.cbz", (PAGE, *(STRIP,) * 9))  # a cover, then strips
        one_tall = scan(db, libs, "Rdira Fox v03.cbz", (*(PAGE,) * 4, STRIP, *(PAGE,) * 4))
        folds = scan(db, libs, "Rdira Fox v04.cbz", (*(PAGE,) * 4, FOLD, *(PAGE,) * 4))
        assert [x.reading_direction for x in (volume, western, webtoon, one_tall, folds)] \
            == ["rtl", "ltr", "ltr", "rtl", "rtl"]
        assert [x.file_direction for x in (volume, western, webtoon, one_tall, folds)] == [None, "ltr", "ltr", None, None]
        ids = [x.id for x in (volume, western, webtoon)]
    migrations.run(get_engine())  # the start-up pass that turns manga right to left leaves what the file says
    with session_scope() as db:
        assert [db.get(Comic, i).reading_direction for i in ids] == ["rtl", "ltr", "ltr"]


def test_the_users_direction_wins(libs):  # noqa: F811
    with session_scope() as db:
        comic = scan(db, libs, "Rdirc Climber Ch. 001.cbz", (STRIP,) * 8)
        comic.reading_direction = "rtl"
        lock(comic, "reading_direction")
        save_sidecar(db, comic)
        path = Path(comic.path)
        scanner.process_file(db, comic.library, path, path.stat(), force=True)
        assert (comic.reading_direction, comic.file_direction) == ("rtl", "ltr")
        # and on a new database, from the sidecar
        db.delete(comic)
        db.flush()
        assert import_file(db, path).reading_direction == "rtl"


def test_the_page_sizes_job_finds_strips_in_the_dump(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())  # ids other tests left in the lane: not waiting here
    with session_scope() as db:
        comic = import_file(db, make(libs / "Dump" / "Rdird Climber Ch. 002.cbz", (STRIP,) * 8))
        chosen = import_file(db, make(libs / "Dump" / "Rdird Climber Ch. 003.cbz", (STRIP,) * 8))
        comic.reading_direction = chosen.reading_direction = "rtl"  # they looked like manga
        lock(chosen, "reading_direction")
        ids = comic.id, chosen.id
    jobs._run(jobs.enqueue("page_sizes"))
    with session_scope() as db:
        manga = manga_library(db, libs)
        comic, chosen = (db.get(Comic, i) for i in ids)
        assert (comic.reading_direction, comic.file_direction) == ("ltr", "ltr")
        assert (chosen.reading_direction, chosen.file_direction) == ("rtl", "ltr")
        assert not detect_dump_manga(db, comic, comic.library) and comic.reading_direction == "ltr"
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"library_id": manga.id}, propagate=False)
        organizer.apply_item(db, item)
        assert comic.library_id == manga.id and comic.reading_direction == "ltr"


def test_another_kind_of_library_keeps_what_the_file_says(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Rdir switch", path=str(libs / "Rdirswitch"), kind="comic", sort_order=8)
        db.add(lib)
        db.flush()
        folder = Path(lib.path) / "Rdire Fox"
        plain = import_file(db, make(folder / "Rdire Fox 001.cbz", (PAGE,) * 6))
        western = import_file(db, make(folder / "Rdire Fox 002.cbz", (PAGE,) * 6, "<Manga>No</Manga>"))
        assert plain.reading_direction == western.reading_direction == "ltr"
        lib_id, ids = lib.id, [plain.id, western.id]
    client = _admin()
    try:
        res = client.patch(f"/api/admin/libraries/{lib_id}", json={"kind": "manga"}, headers=H)
        assert res.status_code == 200, res.text
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        assert [db.get(Comic, i).reading_direction for i in ids] == ["rtl", "ltr"]
        for comic_id in ids:
            db.delete(db.get(Comic, comic_id))
        db.flush()
        db.delete(db.get(Library, lib_id))
