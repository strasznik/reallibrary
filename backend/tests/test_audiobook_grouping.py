"""Which files are one audiobook (services/audiobooks.py ``_walk``, services/audiobook_known.py): the names say more
than "CD1", but an audiobook the app already has a row for is never taken apart or joined by a newer rule. Its id, the
listeners' positions and the links survive a rescan, a moved or renamed folder and an added disc. Invented names."""

import os
import shutil
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db import session_scope
from app.models import Audiobook, AudioLink, AudioProgress, AudioTrack, Comic, Library, User
from app.services import audiobook_merge, audiobooks, scanner
from app.services.audiobook_known import Known
from tests.test_audiobooks import _audio_lib, _dump
from tests.test_scan_unreadable_folder import _unreadable
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402

_MB = 1_000_000


def _tree(root: Path, *files) -> Path:
    """Sparse files: "a/b.mp3" of 5 MB or ("a/b.mp3", MB), each with a size and date of its own."""
    for i, item in enumerate(files):
        rel, mb = item if isinstance(item, tuple) else (item, 5)
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            f.truncate(mb * _MB + i)
        os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))
    return root


def _found(root: Path, known: Known | None) -> dict[str, list[str]]:
    return {u.path.relative_to(root).as_posix(): [u.rel(p) for p, _ in audiobooks.ordered_tracks(u)]
            for u in audiobooks.discover(root, known)}


# --- new files: what the names say ---------------------------------------------------------------------------------

@pytest.mark.parametrize("files, books", [
    (["Winter Ferry/Winter Ferry CD1/01.mp3", "Winter Ferry/Winter Ferry CD2/01.mp3"], ["Winter Ferry"]),
    (["Nora Vale - Winter Ferry/Winter Ferry (Disc 1)/01.mp3", "Nora Vale - Winter Ferry/Winter Ferry (Disc 2)/01.mp3"],
     ["Nora Vale - Winter Ferry"]),
    (["Winter Ferry/Disc 1 of 2/01.mp3", "Winter Ferry/Disc 2 of 2/01.mp3"], ["Winter Ferry"]),
    (["Winter Ferry/cz. I/01.mp3", "Winter Ferry/cz. II/01.mp3"], ["Winter Ferry"]),
    (["Winter Ferry/Winter Ferry - Part 1.m4b", "Winter Ferry/Winter Ferry - Part 2.m4b"], ["Winter Ferry"]),
    (["Winter Ferry/01 - Opening Credits.m4b", "Winter Ferry/02 - Chapter 1.m4b", "Winter Ferry/03 - Epilogue.m4b"],
     ["Winter Ferry"]),
    # books of their own
    (["Nora Vale/Winter Ferry.m4b", "Nora Vale/Night Train.m4b"], ["Nora Vale/Night Train.m4b", "Nora Vale/Winter Ferry.m4b"]),
    ([("Nora Vale/Winter Ferry.mp3", 300), ("Nora Vale/Night Train.mp3", 280)],
     ["Nora Vale/Night Train.mp3", "Nora Vale/Winter Ferry.mp3"]),
    (["Harbour Tales/Tom 1/01.mp3", "Harbour Tales/Tom 2/01.mp3"], ["Harbour Tales/Tom 1", "Harbour Tales/Tom 2"]),
    (["Harbour Tales/Harbour Tales 1 - Winter Ferry.m4b", "Harbour Tales/Harbour Tales 2 - Night Train.m4b"],
     ["Harbour Tales/Harbour Tales 1 - Winter Ferry.m4b", "Harbour Tales/Harbour Tales 2 - Night Train.m4b"]),
    (["CD1.mp3", "CD2.mp3"], ["CD1.mp3", "CD2.mp3"]),  # loose files at the top: always a book each
])
def test_new_files_are_grouped_by_what_their_names_say(tmp_path, files, books):
    assert sorted(_found(_tree(tmp_path, *files), Known())) == books


def test_the_same_tracks_in_two_formats_play_once(tmp_path):
    root = _tree(tmp_path, *(f"Winter Ferry/{i:02d}.{ext}" for i in (1, 2, 3) for ext in ("mp3", "ogg")))
    assert _found(root, Known()) == {"Winter Ferry": ["01.mp3", "02.mp3", "03.mp3"]}
    unit = audiobooks.discover(root, Known())[0]
    assert len(audiobooks.own_files(unit)) == 6  # the rest still belong to the book: they move with it
    assert sorted(p.name for p, _ in unit.others) == ["01.ogg", "02.ogg", "03.ogg"]


def test_without_the_apps_rows_only_the_plain_rules_apply(tmp_path):
    root = _tree(tmp_path, "Winter Ferry/Winter Ferry CD1/01.mp3", "Winter Ferry/Winter Ferry CD2/01.mp3",
                 "Night Train/CD1/01.mp3", "Night Train/CD2/01.mp3")
    assert sorted(_found(root, None)) == ["Night Train", "Winter Ferry/Winter Ferry CD1", "Winter Ferry/Winter Ferry CD2"]


# --- rows that exist ----------------------------------------------------------------------------------------------

OLD_ROWS = {  # trees an earlier version read as the audiobooks named on the right
    "discs with the title": (["Book/Book CD1/01.mp3", "Book/Book CD1/02.mp3", "Book/Book CD2/01.mp3"], 2),
    "parts": (["Book/Book - Part 1.m4b", "Book/Book - Part 2.m4b"], 2),
    "chapters": (["Book/01 - Chapter 1.m4b", "Book/02 - Chapter 2.m4b", "Book/03 - Chapter 3.m4b"], 3),
    "whole books": ([("Nora Vale/Ferry.mp3", 90), ("Nora Vale/Train.mp3", 80)], 1),
    "two formats": (["Book/01.mp3", "Book/01.ogg", "Book/02.mp3", "Book/02.ogg"], 1),
}


@pytest.fixture
def shelf(libs, monkeypatch):  # noqa: F811
    """A library folder of the test's own with rows as an earlier version made them, a listener's position on the last
    track and a link to a book of each: ``shelf.old(files)``, then ``shelf.scan()``."""
    monkeypatch.setattr(audiobooks, "read_track", lambda path, **_kw: audiobooks.TrackInfo(duration=60.0))
    made: list[int] = []
    books: list[int] = []

    class Shelf:
        root: Path

        def __init__(self):
            with session_scope() as db:
                self.lib = _audio_lib(db, libs).id
                self.user = db.scalar(select(User.id).order_by(User.id))
            self.root = libs / "Audiobooks" / "Zz Shelf"

        def scan(self, *, plain: bool = False) -> dict:
            with pytest.MonkeyPatch.context() as patch, session_scope() as db:
                if plain:  # the rules of the version before
                    walk = audiobooks._walk
                    patch.setattr(audiobooks, "_walk", lambda folder, top, units, known=None, unlisted=None: walk(folder, top, units))
                stats = scanner.scan_library(db, db.get(Library, self.lib))
                db.commit()
                return stats

        def rows(self) -> dict[str, dict]:
            with session_scope() as db:
                out = {}
                for a in db.scalars(select(Audiobook).where(Audiobook.path.startswith(f"{self.root}/"))):
                    if a.missing or a.trashed:
                        continue
                    p = db.get(AudioProgress, (self.user, a.id))
                    out[Path(a.path).relative_to(self.root).as_posix()] = {
                        "id": a.id, "tracks": [t.rel_path for t in a.tracks],
                        "at": (a.tracks[p.track].rel_path, p.position) if p else None,
                        "links": db.scalar(select(func.count()).select_from(AudioLink).where(AudioLink.audiobook_id == a.id)),
                        "title": a.title}
                return out

        def old(self, *files) -> dict[str, dict]:
            _tree(self.root, *files)
            self.scan(plain=True)
            with session_scope() as db:
                book = db.scalar(select(Comic.id).limit(1))
                if book is None:
                    comic = Comic(path="/x/zz.epub", file_name="zz.epub", file_ext=".epub", library_id=self.lib, file_size=1, title="Zz")
                    db.add(comic)
                    db.flush()
                    book = comic.id
                    books.append(book)
                for a in db.scalars(select(Audiobook).where(Audiobook.path.startswith(f"{self.root}/"))):
                    made.append(a.id)
                    db.merge(AudioProgress(user_id=self.user, audiobook_id=a.id, track=len(a.tracks) - 1, position=30.0))
                    db.add(AudioLink(audiobook_id=a.id, book_id=book, status="linked", source="user"))
            rows = self.rows()
            assert all(r["at"] and r["links"] == 1 for r in rows.values())
            return rows

    s = Shelf()
    yield s
    shutil.rmtree(s.root, ignore_errors=True)
    with session_scope() as db:
        for a in db.scalars(select(Audiobook).where(Audiobook.id.in_(made) | Audiobook.path.contains("Zz Shelf"))):
            db.delete(a)
        db.flush()
        for comic in db.scalars(select(Comic).where(Comic.id.in_(books))):
            db.delete(comic)


def _same_books(before: dict, after: dict, *, moved=lambda path: path) -> None:
    """The same rows (ids, tracks, positions, links, titles) at their (new) places."""
    assert {moved(path): row for path, row in before.items()} == after


@pytest.mark.parametrize("name", OLD_ROWS)
def test_a_rescan_never_regroups_the_books_it_knows(shelf, name):
    files, count = OLD_ROWS[name]
    before = shelf.old(*files)
    assert len(before) == count
    stats = shelf.scan()
    assert stats["missing"] == 0
    _same_books(before, shelf.rows())
    with session_scope() as db:  # the same grouping when one of them is asked for (accept, trash, cover)
        for a in db.scalars(select(Audiobook).where(Audiobook.id.in_([r["id"] for r in before.values()]))):
            unit = audiobooks.unit_of(a)
            assert [unit.rel(p) for p, _ in audiobooks.ordered_tracks(unit)] == [t.rel_path for t in a.tracks]
            assert audiobooks.unit_stamp(unit) == a.stamp


@pytest.mark.parametrize("name", OLD_ROWS)
def test_a_renamed_parent_folder_keeps_the_books(shelf, name):
    before = shelf.old(*OLD_ROWS[name][0])
    top = next(iter(before)).split("/", 1)[0]
    (shelf.root / top).rename(shelf.root / "Renamed 2024")
    shelf.scan()
    _same_books(before, shelf.rows(), moved=lambda path: path.replace(top, "Renamed 2024", 1))
    shelf.scan()
    _same_books(before, shelf.rows(), moved=lambda path: path.replace(top, "Renamed 2024", 1))


@pytest.mark.parametrize("name", OLD_ROWS)
def test_a_moved_parent_folder_with_an_added_file_keeps_the_books(shelf, name):
    """Moved deeper into the library, and something new was put next to it in the same go."""
    before = shelf.old(*OLD_ROWS[name][0])
    top = next(iter(before)).split("/", 1)[0]
    (shelf.root / "Deeper" / "Down").mkdir(parents=True)
    (shelf.root / top).rename(shelf.root / "Deeper" / "Down" / top)
    _tree(shelf.root / "Deeper", ("Another/01.mp3", 7), ("Another/02.mp3", 8))
    shelf.scan()
    after = shelf.rows()
    assert after.pop("Deeper/Another")["at"] is None
    _same_books(before, after, moved=lambda path: f"Deeper/Down/{path}")


def test_a_book_joined_by_the_new_rule_keeps_its_discs(shelf):
    files = [f"Ferry/Ferry CD{d}/{t:02d}.mp3" for d in (1, 2) for t in (1, 2)]
    _tree(shelf.root, *files)
    shelf.scan()
    rows = shelf.rows()
    assert list(rows) == ["Ferry"] and rows["Ferry"]["tracks"] == [f.split("/", 1)[1] for f in files]
    with session_scope() as db:
        db.add(AudioProgress(user_id=shelf.user, audiobook_id=rows["Ferry"]["id"], track=2, position=12.0))
    before = shelf.rows()["Ferry"]
    assert before["at"] == ("Ferry CD2/01.mp3", 12.0)
    # another name of the folder: its discs no longer carry it, the row knows them
    (shelf.root / "Ferry").rename(shelf.root / "Something else")
    shelf.scan()
    assert shelf.rows() == {"Something else": before}
    # an added disc joins them, between nothing: the position stays on its track
    _tree(shelf.root / "Something else", ("Ferry CD3/01.mp3", 9), ("Ferry CD3/02.mp3", 9))
    shelf.scan()
    after = shelf.rows()
    assert list(after) == ["Something else"] and after["Something else"]["id"] == before["id"]
    assert after["Something else"]["tracks"][-2:] == ["Ferry CD3/01.mp3", "Ferry CD3/02.mp3"]
    assert after["Something else"]["at"] == ("Ferry CD2/01.mp3", 12.0) and after["Something else"]["title"] == before["title"]
    # a disc that belongs before the others (it was missing at first): the position follows its file
    _tree(shelf.root / "Something else", ("Ferry CD0/01.mp3", 4))
    shelf.scan()
    after = shelf.rows()["Something else"]
    assert after["tracks"][0] == "Ferry CD0/01.mp3" and after["at"] == ("Ferry CD2/01.mp3", 12.0)


def test_an_added_disc_of_books_kept_apart_stays_apart(shelf):
    before = shelf.old("Book/Book CD1/01.mp3", "Book/Book CD2/01.mp3")
    _tree(shelf.root, ("Book/Book CD3/01.mp3", 9))
    shelf.scan()
    after = shelf.rows()
    assert after.pop("Book/Book CD3")["tracks"] == ["01.mp3"]
    _same_books(before, after)


def test_a_second_file_next_to_a_book_of_one_file_keeps_its_row(shelf):
    before = shelf.old("Nora Vale/Winter Ferry.m4b")
    assert list(before) == ["Nora Vale"]  # a folder with one file is one book
    _tree(shelf.root, ("Nora Vale/Night Train.m4b", 9))
    shelf.scan()
    after = shelf.rows()
    assert sorted(after) == ["Nora Vale/Night Train.m4b", "Nora Vale/Winter Ferry.m4b"]
    assert after["Nora Vale/Winter Ferry.m4b"] == before["Nora Vale"]
    # the other one goes again: the row stays the file's
    (shelf.root / "Nora Vale" / "Night Train.m4b").unlink()
    shelf.scan()
    assert shelf.rows() == {"Nora Vale/Winter Ferry.m4b": before["Nora Vale"]}


def test_the_second_part_joins_the_book(shelf):
    before = shelf.old("Winter Ferry/Winter Ferry - Part 1.m4b")
    _tree(shelf.root, ("Winter Ferry/Winter Ferry - Part 2.m4b", 9))
    shelf.scan()
    after = shelf.rows()
    assert list(after) == ["Winter Ferry"] and after["Winter Ferry"]["id"] == before["Winter Ferry"]["id"]
    assert after["Winter Ferry"]["tracks"] == ["Winter Ferry - Part 1.m4b", "Winter Ferry - Part 2.m4b"]
    assert after["Winter Ferry"]["at"] == ("Winter Ferry - Part 1.m4b", 30.0)


def test_a_disk_that_comes_back_finds_its_books(shelf, tmp_path):
    before = shelf.old(*OLD_ROWS["discs with the title"][0], *OLD_ROWS["whole books"][0])
    away = tmp_path / "away"
    shutil.move(str(shelf.root), str(away))
    shelf.scan()
    assert shelf.rows() == {}
    shutil.move(str(away), str(shelf.root))
    shelf.scan()
    _same_books(before, shelf.rows())


def test_a_file_moved_into_another_book_takes_no_row_along(shelf):
    before = shelf.old("Loose/Winter Ferry.mp3", "Book/01.mp3", "Book/02.mp3", "Book/03.mp3")
    (shelf.root / "New").mkdir()
    for name in ("01.mp3", "02.mp3"):
        (shelf.root / "Book" / name).rename(shelf.root / "New" / name)
    (shelf.root / "Loose" / "Winter Ferry.mp3").rename(shelf.root / "New" / "03 Winter Ferry.mp3")
    shelf.scan()
    after = shelf.rows()
    assert after["Book"]["id"] == before["Book"]["id"] and after["Book"]["tracks"] == ["03.mp3"]
    assert after["New"]["id"] not in {r["id"] for r in before.values()}


def test_trashing_a_folder_leaves_the_books_kept_apart_below_it(shelf):
    """The parent has files of its own and an earlier version kept its discs apart: only its own files go."""
    before = shelf.old("Book/intro.mp3", "Book/outro.mp3", "Book/Book CD1/01.mp3", "Book/Book CD2/01.mp3")
    assert sorted(before) == ["Book", "Book/Book CD1", "Book/Book CD2"]
    with session_scope() as db:
        a = db.get(Audiobook, before["Book"]["id"])
        preview = audiobooks.trash_preview(a)
        assert sorted(preview["files"]) == ["intro.mp3", "outro.mp3"] and preview["kept"] == ["Book CD1", "Book CD2"]
        item = audiobooks.trash(db, a)
        assert (shelf.root / "Book" / "Book CD1" / "01.mp3").is_file()
        shelf.scan()
        assert sorted(shelf.rows()) == ["Book/Book CD1", "Book/Book CD2"]  # not joined while the parent is away
        audiobooks.restore(db, item)
    shelf.scan()
    _same_books(before, shelf.rows())


def test_trash_and_restore_of_a_joined_book_take_all_its_discs(shelf):
    _tree(shelf.root, "Ferry/Ferry CD1/01.mp3", "Ferry/Ferry CD2/01.mp3")
    shelf.scan()
    before = shelf.rows()
    with session_scope() as db:
        a = db.get(Audiobook, before["Ferry"]["id"])
        assert audiobooks.trash_preview(a)["whole_folder"]
        item = audiobooks.trash(db, a)
        assert not (shelf.root / "Ferry").exists()
        shelf.scan()
        assert shelf.rows() == {}
        audiobooks.restore(db, item)
    shelf.scan()
    assert shelf.rows() == before


def test_a_hidden_book_stays_hidden_with_its_discs(shelf):
    """An in-place library hides a removed book and leaves the files: its discs do not turn up as new books."""
    _tree(shelf.root, "Ferry/Ferry CD1/01.mp3", "Ferry/Ferry CD2/01.mp3")
    shelf.scan()
    with session_scope() as db:
        db.get(Audiobook, shelf.rows()["Ferry"]["id"]).trashed = True  # as hidden_media.hide leaves it: same path
    (shelf.root / "Ferry" / "Ferry CD1" / "01.mp3").touch()
    shelf.scan()
    assert shelf.rows() == {}


def test_an_accepted_book_keeps_its_discs_under_another_title(shelf, libs):  # noqa: F811
    """The user corrected the title in the Dump: the folder in the library no longer lends the discs their name."""
    with session_scope() as db:
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks" / "Zz Shelf Ferry"
        _tree(intake, "Zz Shelf Ferry CD1/01.mp3", "Zz Shelf Ferry CD2/01.mp3")
        scanner.scan_library(db, dump)
        a = db.scalar(select(Audiobook).where(Audiobook.path == str(intake)))
        assert [t.rel_path for t in a.tracks] == ["Zz Shelf Ferry CD1/01.mp3", "Zz Shelf Ferry CD2/01.mp3"]
        a.title, a.author = "Zimowy prom", "Zz Shelf"
        db.commit()
        audiobooks.accept(db, a)
        aid, path = a.id, a.path
    shelf.scan()
    with session_scope() as db:
        rows = list(db.scalars(select(Audiobook).where(Audiobook.path.startswith(path))))
        assert [r.id for r in rows] == [aid] and rows[0].title == "Zimowy prom" and rows[0].track_count == 2
    shutil.rmtree(Path(path).parent)


def test_a_merge_keeps_the_discs_of_its_parts(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(audiobooks, "read_track", lambda path, **_kw: audiobooks.TrackInfo(duration=60.0))
    with session_scope() as db:
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks"
        _tree(intake, "Zz Shelf One/Zz Shelf One CD1/01.mp3", "Zz Shelf One/Zz Shelf One CD2/01.mp3",
              "Zz Shelf Two/01.mp3")
        scanner.scan_library(db, dump)
        ids = {Path(a.path).name: a.id for a in db.scalars(select(Audiobook).where(
            Audiobook.path.startswith(f"{intake}/Zz Shelf"), Audiobook.missing.is_(False)))}
        assert sorted(ids) == ["Zz Shelf One", "Zz Shelf Two"]
        db.commit()
        kept = audiobook_merge.merge(db, [ids["Zz Shelf One"], ids["Zz Shelf Two"]], title="Zz Shelf Both")
        tracks = ["Zz Shelf One/Zz Shelf One CD1/01.mp3", "Zz Shelf One/Zz Shelf One CD2/01.mp3", "Zz Shelf Two/01.mp3"]
        assert [t.rel_path for t in kept.tracks] == tracks
        scanner.scan_library(db, dump)
        assert [t.rel_path for t in db.get(Audiobook, kept.id).tracks] == tracks
        parts = audiobook_merge.split(db, kept)
        assert [[t.rel_path for t in p.tracks] for p in parts] == [
            ["Zz Shelf One CD1/01.mp3", "Zz Shelf One CD2/01.mp3"], ["01.mp3"]]
        scanner.scan_library(db, dump)
        alive = list(db.scalars(select(Audiobook.id).where(Audiobook.path.startswith(f"{intake}/Zz Shelf"),
                                                          Audiobook.missing.is_(False))))
        assert sorted(alive) == sorted(p.id for p in parts)
        for a in list(db.scalars(select(Audiobook).where(Audiobook.path.startswith(f"{intake}/Zz Shelf")))):
            db.delete(a)
    for folder in intake.glob("Zz Shelf*"):
        shutil.rmtree(folder)


def test_the_rows_are_asked_once_per_question(shelf):
    """No listing or query per track: the tracks of a row are read only for a folder whose names leave a question."""
    shelf.old(*(f"Plain {n}/{t:02d}.mp3" for n in range(3) for t in range(3)))
    with session_scope() as db:
        known = Known(db)
        audiobooks.discover(shelf.root, known)
        assert len(known._tracks) <= 3
        assert db.scalar(select(func.count()).select_from(AudioTrack)) >= 9


# --- a folder that cannot be listed for a while -----------------------------------------------------------------------

@pytest.mark.parametrize("blind", ["Ferry/CD1", "Ferry/CD2", "Ferry", ""])
def test_a_disc_that_cannot_be_read_keeps_the_listeners_place(shelf, monkeypatch, blind):
    """A permission or a share's hiccup: the book stays as it was, and the position with it."""
    before = shelf.old(*[f"Ferry/CD{d}/{t:02d}.mp3" for d in (1, 2, 3) for t in (1, 2)], "Other/01.mp3")
    with session_scope() as db:
        db.get(AudioProgress, (shelf.user, before["Ferry"]["id"])).track = 1
    before = shelf.rows()
    assert before["Ferry"]["at"] == ("CD1/02.mp3", 30.0)
    _tree(shelf.root / "Other", ("02.mp3", 9))
    with monkeypatch.context() as patch:
        _unreadable(patch, shelf.root / blind if blind else shelf.root)
        stats = shelf.scan()
        assert stats["errors"] == 1 and stats["missing"] == 0
        during = shelf.rows()
        assert during["Ferry"] == before["Ferry"]
        assert during["Other"]["tracks"] == (["01.mp3", "02.mp3"] if blind else ["01.mp3"])  # the others go on
    shelf.scan()
    assert shelf.rows()["Ferry"] == before["Ferry"] and len(shelf.rows()["Other"]["tracks"]) == 2


def test_an_unreadable_folder_of_no_track_never_holds_a_book_back(shelf, monkeypatch):
    before = shelf.old("Ferry/01.mp3", "Ferry/02.mp3", "Ferry/Private/notes.txt")
    _tree(shelf.root / "Ferry", ("03.mp3", 9))
    _tree(shelf.root / "New", ("01.mp3", 9), "Private/notes.txt")
    with monkeypatch.context() as patch:
        _unreadable(patch, shelf.root / "Ferry/Private", shelf.root / "New/Private")
        assert shelf.scan()["errors"] == 2
    after = shelf.rows()
    assert after["Ferry"]["tracks"] == ["01.mp3", "02.mp3", "03.mp3"] and after["Ferry"]["at"] == before["Ferry"]["at"]
    assert after["New"]["tracks"] == ["01.mp3"]


def test_a_stray_file_beside_an_unreadable_book_makes_no_book_of_their_folder(shelf, monkeypatch):
    before = shelf.old("Nora Vale/Ferry/01.mp3", "Nora Vale/Ferry/02.mp3")
    _tree(shelf.root / "Nora Vale", ("Stray.mp3", 9))
    with monkeypatch.context() as patch:
        _unreadable(patch, shelf.root / "Nora Vale/Ferry")
        shelf.scan()
        assert shelf.rows() == before
    shelf.scan()
    assert set(shelf.rows()) == {"Nora Vale/Ferry", "Nora Vale/Stray.mp3"}
