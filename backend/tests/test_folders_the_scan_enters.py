"""A series, a book or a ZIP named like a folder the scan passes by ("My notes", "Variant covers"): the folder made for it
gets a name the scan goes into. Made-up names only."""

import zipfile
from pathlib import Path

import pytest

from app import settings_store
from app.db import session_scope
from app.models import Audiobook, Comic, Library, OrganizeItem, Podcast, VideoCourse
from app.services import audiobooks, magazines, organizer, podcasts, reorganize, scanner, unzip, videos
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_45_file_races import _shelf_comic

NAMES = ("My notes", "Moje", "Variant covers")


@pytest.fixture(autouse=True)
def template():
    with session_scope() as db:
        before = settings_store.get_setting(db, "folder_template")
        settings_store.set_setting(db, "folder_template", "{publisher}/{series}")
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "folder_template", before)


@pytest.mark.parametrize("name", NAMES)
def test_a_tidied_series_is_still_found_by_the_next_scan(libs, name):  # noqa: F811
    comic_id = _shelf_comic(libs, "Reef", f"Reef {NAMES.index(name)}.cbz", publisher_name="Tideprint")
    with session_scope() as db:
        c = db.get(Comic, comic_id)
        c.series.name = c.series_name = name
        db.commit()
        [move] = [m for m in reorganize.plan(db) if m["comic_id"] == comic_id]
        assert move["to"].split("/")[-2] == name + "_"
        reorganize.apply(db)
        assert Path(db.get(Comic, comic_id).path).parent.name == name + "_"
        assert Path(db.get(Comic, comic_id).path) in [p for p, _st in scanner.walk_comics(libs / "Comics")]
        assert not [m for m in reorganize.plan(db) if m["comic_id"] == comic_id]  # settled


def test_an_accept_goes_to_the_same_folder(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Moje 005.cbz"))
        item = organizer.propose(db, comic)
        item.publisher, item.series = "Tideprint", "Moje"
        assert organizer.build_destination(db, item, comic).parent.name == "Moje_"


def test_magazines_audiobooks_videos_and_podcasts(monkeypatch):
    comic = Comic(series_name="Moje", year=2020, file_ext=".pdf", file_name="x.pdf", path="/x.pdf")
    assert magazines.folder_parts(comic) == ["Moje_", "2020"]
    item = OrganizeItem(series="Moje", year=2020, number="5")
    assert magazines.destination(Library(path="/shelf"), item, comic) == Path("/shelf/Moje_/2020/Moje 005 (2020).pdf")
    assert organizer.safe_folder("My notes") == "My notes_" and organizer.safe_folder("My notes 2") == "My notes 2"
    shelf = Library(path="/shelf")
    monkeypatch.setattr(audiobooks, "audiobook_library", lambda _db: shelf)
    monkeypatch.setattr(videos, "video_library", lambda _db: shelf)
    monkeypatch.setattr(podcasts, "podcast_library", lambda _db: shelf)
    assert audiobooks.destination(None, Audiobook(author="Moje", title="My notes")) == Path("/shelf/Moje_/My notes_")
    assert videos.destination(None, VideoCourse(author="Moje", title="My notes")) == Path("/shelf/Moje_/My notes_")
    assert podcasts.destination(None, Podcast(title="Moje")) == Path("/shelf/Moje_")


def test_a_zip_with_such_a_name_or_folder_is_unpacked_where_the_scan_looks(tmp_path):
    path = tmp_path / "My notes.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Moje/Tide 001.cbz", b"x")
        zf.writestr("Other/Tide 002.cbz", b"y")
        zf.writestr("__MACOSX/Moje/Tide 001.cbz", b"z")
    target = unzip.publish(unzip.extract(path), path)
    assert target.name == "My notes_"
    found = sorted(p.relative_to(tmp_path).as_posix() for p, _st in scanner.walk_comics(tmp_path, {".cbz"}))
    assert found == ["My notes_/Moje_/Tide 001.cbz", "My notes_/Other/Tide 002.cbz"]
