"""Audio and video files in the Dump outside Dump/Audiobooks, Dump/Videos and Dump/Podcasts are counted by the scan that
walks the folder anyway, for one line on the Dump page (services/dump_strays.py). Invented names."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Library, Setting
from app.services import dump_strays, scanner
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def dump(tmp_path, libs):  # noqa: F811
    """A Dump library of its own for one test: the shared one holds other tests' rows."""
    root = tmp_path / "Dump"
    root.mkdir()
    with session_scope() as db:
        library = Library(name="Zq strays", path=str(root), kind="comic", is_dump=True, sort_order=99)
        db.add(library)
        db.flush()
        library_id = library.id
    yield root
    with session_scope() as db:
        db.delete(db.get(Library, library_id))
        if (row := db.get(Setting, dump_strays.COUNT)) is not None:
            db.delete(row)


def _library(db, root) -> Library:
    return db.scalar(select(Library).where(Library.path == str(root)))


def _count(root) -> dict:
    """The walk of a Dump scan, without the scan of what it finds."""
    with session_scope() as db:
        library = _library(db, root)
        strays = dump_strays.Strays(library)
        found = [p.name for p, _st in scanner.library_files(library, root, None, strays.see)]
        assert not any(name.endswith((".mp3", ".mkv")) for name in found)
        return strays.count


def _put(root, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


def test_audio_and_video_outside_their_folders(dump):
    _put(dump, "Zq Tidewatch/01.mp3", "Zq Tidewatch/02.MP3", "zq lantern.m4b", "Zq Course/Lesson 1.mkv")
    # in their folders, an extra of a series, hidden, a program's source, other types
    _put(dump, "Audiobooks/Zq Harbour/01.mp3", "videos/Zq Course/1.mp4", "Podcasts/Zq Talk/1.mp3",
         "Zq Rangers/Attachments/theme.mp3", "._01.mp3", "Zq code/main.ts", "Zq Tidewatch/cover.jpg", "notes.txt")
    assert _count(dump) == {"audio": 3, "video": 1}


def test_a_scan_of_the_dump_keeps_the_count_and_the_page_reads_it(dump):
    _put(dump, "Zq Tidewatch/01.mp3", "Zq Tidewatch/02.mp3")
    with session_scope() as db:
        library = _library(db, dump)
        scanner._scan_files(db, library, dump, {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}, progress=None,
                            force=False, resume_after=None, checkpoint=None)
        said = dump_strays.summary(db)
        assert (said["audio"], said["video"]) == (2, 0) and said["folders"][:2] == ["Audiobooks", "Videos"]
    for path in (dump / "Zq Tidewatch").iterdir():
        path.unlink()  # moved away: the next scan says so
    with session_scope() as db:
        library = _library(db, dump)
        strays = dump_strays.Strays(library)
        list(scanner.library_files(library, dump, None, strays.see))
        strays.save(db)
        assert dump_strays.summary(db)["audio"] == 0


def test_a_walk_without_a_listener_is_the_old_one(dump):
    _put(dump, "Zq Rangers 001.cbz", "Zq Tidewatch/01.mp3")
    assert [p.name for p, _st in scanner.walk_comics(dump)] == ["Zq Rangers 001.cbz"]
