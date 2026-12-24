"""Book file names on disk follow the names the app cleaned (services/book_file_names.py through
Tidy up folders, services/reorganize.py): "<Title>.<ext>", "<Cycle> <NN> - <Title>.<ext>", one stem per book,
attachments keep their relation to it, collisions get " (n)", sidecars and per-file data stay attached, every rename
is logged and can be undone (then the name is locked); comics and magazines are never renamed. And "Run again" for the
book names pass (POST /api/admin/book-names/run)."""

import json
import shutil
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import ROLE_ATTACHMENT, Comic, FileRename, Job, Library, ReadProgress, User
from app.services import book_file_names, book_files, kosync, reorganize, safe_move, sidecar
from app.services.book_titles import PASS_JOB, PASS_KEY
from app.services.library import assign_series, lock, locked_fields
from tests.test_file_safety_0_26 import H, _admin
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


@pytest.fixture
def lib(libs):  # noqa: F811
    """A Books library of its own (plan/apply run for it only), the book names pass marked done."""
    root = libs / "RenameBooks"
    root.mkdir(parents=True, exist_ok=True)
    with session_scope() as db:
        library = Library(name="RenameBooks", path=str(root), kind="book", sort_order=9)
        db.add(library)
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [*done, PASS_KEY])
        settings_store.set_setting(db, "write_sidecars", True)
        db.flush()
        lib_id = library.id
    yield lib_id
    with session_scope() as db:
        ids = list(db.scalars(select(Comic.id).where(Comic.library_id == lib_id)))
        db.execute(delete(ReadProgress).where(ReadProgress.comic_id.in_(ids)))
        db.execute(delete(FileRename).where(FileRename.comic_id.in_(ids)))
        db.execute(delete(Comic).where(Comic.id.in_(ids)))
        db.execute(delete(Library).where(Library.id == lib_id))
        db.execute(delete(Job).where(Job.type == PASS_JOB))
    shutil.rmtree(root, ignore_errors=True)


def _book(db, lib_id: int, rel: str, title: str, author: str = "Ann Writer", *, series: str | None = None,
          number: str | None = None, pdf: bool = False) -> Comic:
    library = db.get(Library, lib_id)
    path = Path(library.path, rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    if pdf:
        bookfiles.make_text_pdf(path, ["page one"], title=title)
    else:
        bookfiles.make_epub(path, title, [author])
    comic = import_file(db, path)
    comic.title = title
    comic.series_name = series or title
    comic.number = number
    comic.creators_json = json.dumps({"author": [author]})
    assign_series(db, comic, library)
    db.flush()
    return comic


def _zip(db, lib_id: int, rel: str) -> Comic:
    path = Path(db.get(Library, lib_id).path, rel)
    path.write_bytes(b"PK\x05\x06" + b"\0" * 18)
    return import_file(db, path)


def _plan(db, lib_id: int) -> dict[int, dict]:
    return {i["comic_id"]: i for i in reorganize.plan(db, lib_id)}


def test_a_book_with_two_formats_and_attachments_gets_one_stem(lib):
    with session_scope() as db:
        folder = "Ann Writer/Alpha Story"
        epub = _book(db, lib, f"{folder}/rawfile_alpha.epub", "Alpha Story")
        pdf = _book(db, lib, f"{folder}/rawfile_alpha.pdf", "Alpha Story", pdf=True)
        same = _zip(db, lib, f"{folder}/rawfile_alpha.zip")
        maps = _zip(db, lib, f"{folder}/rawfile_alpha - maps.zip")
        other = _zip(db, lib, f"{folder}/extras.zip")
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(library.path, folder))
        db.flush()
        main = book_files.book_of(db, epub) or epub
        assert main.id == epub.id
        for att in (maps, other):
            if att.book_id != epub.id:
                book_files.link(db, att, epub, ROLE_ATTACHMENT)
        db.commit()
        items = _plan(db, lib)
        assert {Path(items[c.id]["to"]).name for c in (epub, pdf, same, maps)} == {
            "Alpha Story.epub", "Alpha Story.pdf", "Alpha Story.zip", "Alpha Story - maps.zip"}
        assert all(items[c.id]["rename"] for c in (epub, pdf, same, maps))
        assert other.id not in items  # an attachment of its own name: stays
        out = reorganize.apply(db, lib)
        assert out["failed"] == 0 and out["renamed"] == 4
        base = Path(library.path, folder)
        for c, name in ((epub, "Alpha Story.epub"), (pdf, "Alpha Story.pdf"), (same, "Alpha Story.zip"),
                        (maps, "Alpha Story - maps.zip"), (other, "extras.zip")):
            row = db.get(Comic, c.id)
            assert Path(row.path) == base / name and row.file_name == name and (base / name).exists()
        assert not (base / "rawfile_alpha.epub").exists()
        assert db.get(Comic, epub.id).original_name == "rawfile_alpha.epub"
        # still one book; a second tidy-up has nothing to do
        assert {c.id for c in book_files.children(db, db.get(Comic, epub.id))} >= {pdf.id, same.id, maps.id}
        assert not _plan(db, lib)
        rows = db.scalars(select(FileRename).where(FileRename.book_id == epub.id)).all()
        assert len(rows) == 4 and len({r.batch for r in rows}) == 1


def test_a_cycle_volume_is_named_cycle_number_title(lib):
    with session_scope() as db:
        book = _book(db, lib, "Cyc Writer/Saga Name/rawsaga2.epub", "Second Tide", "Cyc Writer",
                     series="Saga Name", number="2")
        db.commit()
        item = _plan(db, lib)[book.id]
        assert item["to"] == "Cyc Writer/Saga Name/Saga Name 02 - Second Tide.epub"
        assert book_file_names.volume_label("2.5") == "02.5" and book_file_names.volume_label("12") == "12"


def test_a_collision_gets_a_number_and_never_overwrites(lib):
    with session_scope() as db:
        a = _book(db, lib, "Dup Author/Same Title/copy_one.epub", "Same Title", "Dup Author")
        b = _book(db, lib, "Dup Author/Same Title/copy_two.epub", "Same Title", "Dup Author")
        db.commit()
        items = _plan(db, lib)
        names = {Path(items[a.id]["to"]).name, Path(items[b.id]["to"]).name}
        assert names == {"Same Title.epub", "Same Title (2).epub"}
        # a file that took the name meanwhile (not in the database): the move picks another free name
        folder = Path(db.get(Library, lib).path, "Dup Author/Same Title")
        (folder / "Same Title.epub").write_bytes(b"someone else's file")
        out = reorganize.apply(db, lib)
        assert out["failed"] == 0
        assert (folder / "Same Title.epub").read_bytes() == b"someone else's file"
        paths = {db.get(Comic, a.id).path, db.get(Comic, b.id).path}
        assert len(paths) == 2 and all(Path(p).exists() for p in paths)
        assert str(folder / "Same Title.epub") not in paths
        (folder / "Same Title.epub").unlink()


def test_the_sidecar_moves_along_and_names_the_new_file(lib):
    from app.services.library import save_sidecar

    with session_scope() as db:
        epub = _book(db, lib, "Side Writer/Side Book/side_raw.epub", "Side Book", "Side Writer")
        pdf = _book(db, lib, "Side Writer/Side Book/side_raw.pdf", "Side Book", "Side Writer", pdf=True)
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(epub.path).parent)
        db.commit()
        save_sidecar(db, epub)
        save_sidecar(db, pdf)
        old_side = sidecar.sidecar_path(epub.path)
        assert old_side.exists()
        reorganize.apply(db, lib)
        new = db.get(Comic, epub.id)
        assert new.file_name == "Side Book.epub" and not old_side.exists()
        data = sidecar.read(new.path)
        assert data["file"] == "Side Book.epub" and data["original_name"] == "side_raw.epub"
        child = sidecar.read(db.get(Comic, pdf.id).path)
        assert child["book"]["of"] == "Side Book.epub"  # the other format's sidecar names the book's new file


def test_reading_progress_and_device_sync_survive(lib):
    with session_scope() as db:
        book = _book(db, lib, "Prog Writer/Progress Book/prog_raw.epub", "Progress Book", "Prog Writer")
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=book.id, page=7, completed=False))
        db.commit()
        book_id = book.id
        reorganize.apply(db, lib)
        row = db.get(Comic, book_id)
        assert row.file_name == "Progress Book.epub"
        progress = db.scalar(select(ReadProgress).where(ReadProgress.comic_id == book_id))
        assert progress is not None and progress.page == 7
        # a KOReader device matching by file name still has the old name
        assert kosync.find_comic(db, kosync.name_md5("prog_raw.epub")).id == book_id


def test_undo_gives_the_old_names_back_and_locks_them(lib):
    with session_scope() as db:
        epub = _book(db, lib, "Undo Writer/Undo Book/undo_raw.epub", "Undo Book", "Undo Writer")
        pdf = _book(db, lib, "Undo Writer/Undo Book/undo_raw.pdf", "Undo Book", "Undo Writer", pdf=True)
        book_files.regroup(db, db.get(Library, lib), Path(epub.path).parent)
        db.commit()
        reorganize.apply(db, lib)
        groups = [g for g in book_file_names.renames(db) if g["book_id"] == epub.id]
        assert len(groups) == 1 and len(groups[0]["files"]) == 2
        group_id = groups[0]["id"]
    client = _admin()
    r = client.post(f"/api/admin/reorganize/renames/{group_id}/undo", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["undone"] == 2
    assert client.post(f"/api/admin/reorganize/renames/{group_id}/undo", headers=H).status_code == 409
    with session_scope() as db:
        for cid, name in ((epub.id, "undo_raw.epub"), (pdf.id, "undo_raw.pdf")):
            row = db.get(Comic, cid)
            assert row.file_name == name and Path(row.path).exists()
            assert book_file_names.LOCK in locked_fields(row)
        assert db.get(Comic, epub.id).original_name is None
        assert not [g for g in book_file_names.renames(db) if g["book_id"] == epub.id]
        assert not _plan(db, lib)  # locked: tidy never renames them again


def test_a_locked_name_and_a_slug_waiting_for_the_names_pass_stay(lib):
    with session_scope() as db:
        locked = _book(db, lib, "Lock Writer/Locked Book/locked_raw.epub", "Locked Book", "Lock Writer")
        lock(locked, book_file_names.LOCK)
        slug = _book(db, lib, "Slug Writer/Real Title/real-title-slug-writer-ebookpoint.epub", "Real Title",
                     "Slug Writer")
        db.commit()
        items = _plan(db, lib)
        assert locked.id not in items
        assert Path(items[slug.id]["to"]).name == "Real Title.epub"
        settings_store.set_setting(db, "_startup_passes_done",
                                   [k for k in settings_store.get_setting(db, "_startup_passes_done") if k != PASS_KEY])
        db.commit()
        assert slug.id not in _plan(db, lib)  # the pass still reads the slug


def test_the_files_of_a_book_keep_its_long_name_whole(lib):
    """The book's own file keeps a name longer than a name made from a title may be: so do its files."""
    from app.services.dump_attachments import attachment_name

    long = "A Very Long Handbook " * 7 + "End"  # 150 characters
    with session_scope() as db:
        folder = "Long Writer/Handbook"
        epub = _book(db, lib, f"{folder}/{long}.epub", "Handbook", "Long Writer")
        pdf = _book(db, lib, f"{folder}/{long}.pdf", "Handbook", "Long Writer", pdf=True)
        maps = _zip(db, lib, f"{folder}/{long} - maps.zip")
        lock(epub, book_file_names.LOCK)
        book_files.link(db, pdf, epub, "format")
        book_files.link(db, maps, epub, ROLE_ATTACHMENT)
        db.commit()
        assert not {epub.id, pdf.id, maps.id} & set(_plan(db, lib))
    assert attachment_name("x - maps.zip", "x.epub", long) == f"{long} - maps.zip"
    japanese = "\u672c" * 74  # 222 bytes: with the ending and the sidecar's suffix just under what a name may take
    assert book_file_names.beside(japanese, " - maps", ".zip").startswith("\u672c" * 70)
    assert len(book_file_names.beside(japanese, " - maps", ".zip").encode()) <= safe_move.file_name_limit()


def test_comics_are_never_renamed(lib, libs):  # noqa: F811
    from tests.test_trash_and_dump import make_cbz

    with session_scope() as db:
        path = make_cbz(libs / "Comics" / "Misplaced Folder" / "zqrename comic 001.cbz")
        comic = import_file(db, path)
        comic.title = "A Completely Different Title"
        db.commit()
        comics_lib = comic.library_id
        items = {i["comic_id"]: i for i in reorganize.plan(db, comics_lib)}
        if comic.id in items:
            assert Path(items[comic.id]["to"]).name == path.name and not items[comic.id]["rename"]
        assert not book_file_names.library_book(comic)
        db.delete(comic)
    path.unlink(missing_ok=True)


def test_odd_titles_make_one_safe_name_inside_the_library(lib):
    from app.services.safe_move import file_name_limit

    long_title = "Zażółć gęślą jaźń " * 30
    with session_scope() as db:
        odd = _book(db, lib, "Odd Writer/odd_raw.epub", "../../etc/passwd: A/B \\ C", "Odd Writer")
        dots = _book(db, lib, "Odd Writer/dots_raw.epub", "...hidden", "Odd Writer")
        long = _book(db, lib, "Odd Writer/long_raw.epub", long_title, "Odd Writer")
        db.commit()
        items = _plan(db, lib)
        root = Path(db.get(Library, lib).path)
        for c in (odd, dots, long):
            name = Path(items[c.id]["to"]).name
            assert "/" not in name and "\\" not in name and not name.startswith(".")
            assert len(name.encode("utf-8")) <= file_name_limit() and name.endswith(".epub")
        out = reorganize.apply(db, lib)
        assert out["failed"] == 0
        for c in (odd, dots, long):
            row = db.get(Comic, c.id)
            assert root in Path(row.path).parents and Path(row.path).exists()
            assert ".." not in Path(row.path).relative_to(root).parts
            assert len(row.file_name.encode("utf-8")) + len(sidecar.SUFFIX) <= safe_move.NAME_MAX_BYTES


def test_book_names_run_again_queues_one_pass(lib, monkeypatch):
    from app.main import app
    from tests.test_file_safety_0_26 import _client

    monkeypatch.setattr(jobs, "_put", lambda *a, **kw: None)  # no worker in tests: the row is enough
    assert _client(app, "renames-reader", admin=False).post("/api/admin/book-names/run", headers=H).status_code == 403
    client = _admin()
    r = client.post("/api/admin/book-names/run", headers=H)
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["job_id"] and first["already"] is False
    again = client.post("/api/admin/book-names/run", headers=H).json()
    assert again == {"job_id": first["job_id"], "already": True}
    with session_scope() as db:
        job = db.get(Job, first["job_id"])
        assert job.type == PASS_JOB and job.status == "queued" and job.priority == 2
        job.status = "running"
    assert client.post("/api/admin/book-names/run", headers=H).json()["already"] is True
    with session_scope() as db:
        db.get(Job, first["job_id"]).status = "done"
    assert client.post("/api/admin/book-names/run", headers=H).json()["job_id"] != first["job_id"]


# --- 0.90 fixes -------------------------------------------------------------------------------------------

def _renames_of(db, comic_id: int) -> int:
    return len(db.scalars(select(FileRename).where(FileRename.comic_id == comic_id)).all())


def test_a_name_held_outside_the_plan_settles_on_one_number(lib):
    """A file on disk the database does not know, or a missing row, holds "<Title>.epub": the book gets " (2)" once
    and keeps it; a second tidy-up renames nothing (was (2) -> (3) -> (2) with a FileRename row each run)."""
    with session_scope() as db:
        disk = _book(db, lib, "Flip Writer/Flip Disk/flip_disk_raw.epub", "Flip Disk", "Flip Writer")
        gone = _book(db, lib, "Flip Writer/Flip Gone/flip_gone_raw.epub", "Flip Gone", "Flip Writer")
        db.commit()
        root = Path(db.get(Library, lib).path)
        (root / "Flip Writer/Flip Disk/Flip Disk.epub").write_bytes(b"not in the database")
        ghost = Comic(library_id=lib, path=str(root / "Flip Writer/Flip Gone/Flip Gone.epub"), file_name="Flip Gone.epub",
                      file_ext=".epub", missing=True, title="Flip Gone")
        db.add(ghost)
        db.commit()
        items = _plan(db, lib)
        assert Path(items[disk.id]["to"]).name == "Flip Disk (2).epub"
        assert Path(items[gone.id]["to"]).name == "Flip Gone (2).epub"
        first = reorganize.apply(db, lib)
        assert first["failed"] == 0 and first["renamed"] == 2
        assert db.get(Comic, disk.id).file_name == "Flip Disk (2).epub"
        for _ in range(2):
            again = reorganize.apply(db, lib)
            assert again["renamed"] == 0 and again["moved"] == 0
        assert db.get(Comic, disk.id).file_name == "Flip Disk (2).epub"
        assert db.get(Comic, gone.id).file_name == "Flip Gone (2).epub"
        assert _renames_of(db, disk.id) == 1 and _renames_of(db, gone.id) == 1
        # the plain name free again: the book takes it
        (root / "Flip Writer/Flip Disk/Flip Disk.epub").unlink()
        assert Path(_plan(db, lib)[disk.id]["to"]).name == "Flip Disk.epub"
        db.delete(db.get(Comic, ghost.id))
        db.commit()
    assert book_file_names.numbered("T (2).epub", "T.epub") and not book_file_names.numbered("T (1).epub", "T.epub")
    assert not book_file_names.numbered("T (2).pdf", "T.epub") and not book_file_names.numbered("Tx (2).epub", "T.epub")


def test_a_second_book_of_one_title_keeps_its_formats_on_one_stem(lib):
    with session_scope() as db:
        folder = "Twin Writer/Twin Title"
        one = _book(db, lib, f"{folder}/first.epub", "Twin Title", "Twin Writer")
        two = _book(db, lib, f"{folder}/second.epub", "Twin Title", "Twin Writer")
        two_pdf = _book(db, lib, f"{folder}/second.pdf", "Twin Title", "Twin Writer", pdf=True)
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(library.path, folder))
        db.commit()
        assert db.get(Comic, two_pdf.id).book_id == two.id and db.get(Comic, one.id).book_id is None
        items = _plan(db, lib)
        assert Path(items[one.id]["to"]).name == "Twin Title.epub"
        assert Path(items[two.id]["to"]).name == "Twin Title (2).epub"
        assert Path(items[two_pdf.id]["to"]).name == "Twin Title (2).pdf"
        out = reorganize.apply(db, lib)
        assert out["failed"] == 0 and out["renamed"] == 3
        assert db.get(Comic, two_pdf.id).file_name == "Twin Title (2).pdf"
        assert not _plan(db, lib)


def test_formats_follow_a_number_the_move_added(lib, monkeypatch):
    """A file took the book's name between the plan and the move: the book's EPUB gets " (2)" at the move and its
    PDF follows it, not the planned plain name."""
    with session_scope() as db:
        folder = "Race Writer/Race Book"
        epub = _book(db, lib, f"{folder}/race_raw.epub", "Race Book", "Race Writer")
        pdf = _book(db, lib, f"{folder}/race_raw.pdf", "Race Book", "Race Writer", pdf=True)
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(library.path, folder))
        db.commit()
        items = reorganize.plan(db, lib)
        assert {Path(i["to"]).name for i in items} == {"Race Book.epub", "Race Book.pdf"}
        items.sort(key=lambda i: i["comic_id"] != pdf.id)  # the PDF listed first: apply still moves the book first
        (Path(library.path, folder) / "Race Book.epub").write_bytes(b"came meanwhile")
        monkeypatch.setattr(reorganize, "plan", lambda *_a, **_kw: [dict(i) for i in items])
        out = reorganize.apply(db, lib)
        assert out["failed"] == 0
        assert db.get(Comic, epub.id).file_name == "Race Book (2).epub"
        assert db.get(Comic, pdf.id).file_name == "Race Book (2).pdf"
        (Path(library.path, folder) / "Race Book.epub").unlink()


def test_files_of_a_book_that_did_not_move_wait(lib, monkeypatch):
    with session_scope() as db:
        folder = "Stuck Writer/Stuck Book"
        epub = _book(db, lib, f"{folder}/stuck_raw.epub", "Stuck Book", "Stuck Writer")
        pdf = _book(db, lib, f"{folder}/stuck_raw.pdf", "Stuck Book", "Stuck Writer", pdf=True)
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(library.path, folder))
        db.commit()
        real_move = safe_move.move_file

        def refuse_epub(src, dest, **kw):
            if str(src).endswith(".epub"):
                raise OSError("busy")
            return real_move(src, dest, **kw)

        monkeypatch.setattr(safe_move, "move_file", refuse_epub)
        out = reorganize.apply(db, lib)
        assert out["failed"] == 1 and out["renamed"] == 0
        assert db.get(Comic, pdf.id).file_name == "stuck_raw.pdf"  # not split from its book
        monkeypatch.setattr(safe_move, "move_file", real_move)
        reorganize.apply(db, lib)
        assert {db.get(Comic, epub.id).file_name, db.get(Comic, pdf.id).file_name} == {"Stuck Book.epub",
                                                                                       "Stuck Book.pdf"}


def test_an_attachment_left_on_the_old_stem_follows_on_the_next_run(lib, monkeypatch):
    with session_scope() as db:
        folder = "Half Writer/Half Book"
        epub = _book(db, lib, f"{folder}/half_raw.epub", "Half Book", "Half Writer")
        maps = _zip(db, lib, f"{folder}/half_raw - maps.zip")
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(library.path, folder))
        db.flush()
        if db.get(Comic, maps.id).book_id != epub.id:
            book_files.link(db, maps, epub, ROLE_ATTACHMENT)
        db.commit()
        items = reorganize.plan(db, lib)
        # a stop halfway: the book renamed, its attachment not
        monkeypatch.setattr(reorganize, "plan", lambda *_a, **_kw: [i for i in items if i["comic_id"] == epub.id])
        reorganize.apply(db, lib)
        monkeypatch.undo()
        assert db.get(Comic, epub.id).file_name == "Half Book.epub"
        assert db.get(Comic, maps.id).file_name == "half_raw - maps.zip"
        assert Path(_plan(db, lib)[maps.id]["to"]).name == "Half Book - maps.zip"
        reorganize.apply(db, lib)
        assert db.get(Comic, maps.id).file_name == "Half Book - maps.zip"
        assert not _plan(db, lib)


def test_an_undo_blocked_by_a_taken_name_can_be_tried_again(lib):
    with session_scope() as db:
        folder = "Retry Writer/Retry Book"
        epub = _book(db, lib, f"{folder}/retry_raw.epub", "Retry Book", "Retry Writer")
        pdf = _book(db, lib, f"{folder}/retry_raw.pdf", "Retry Book", "Retry Writer", pdf=True)
        library = db.get(Library, lib)
        book_files.regroup(db, library, Path(library.path, folder))
        db.commit()
        reorganize.apply(db, lib)
        blocker = Path(library.path, folder, "retry_raw.epub")
        blocker.write_bytes(b"took the old name")
        group = next(g for g in book_file_names.renames(db) if g["book_id"] == epub.id)
        out = book_file_names.undo(db, group["id"])
        assert out["undone"] == 1 and out["skipped"] == 1
        assert db.get(Comic, pdf.id).file_name == "retry_raw.pdf"
        assert db.get(Comic, epub.id).file_name == "Retry Book.epub"
        left = [g for g in book_file_names.renames(db) if g["book_id"] == epub.id]
        assert len(left) == 1 and [f["comic_id"] for f in left[0]["files"]] == [epub.id]
        blocker.unlink()
        assert book_file_names.undo(db, left[0]["id"])["undone"] == 1
        assert db.get(Comic, epub.id).file_name == "retry_raw.epub"
        assert not [g for g in book_file_names.renames(db) if g["book_id"] == epub.id]
