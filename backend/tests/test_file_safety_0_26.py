"""0.26 file safety: the trash folder setting, moves that never overwrite, an accept never pulls a file out of
the trash, multi-file trash committed per file, the single group "Remove selected" with the bulk guards, book
children being accepted, double trash of one comic and the audit trail. Made-up names only."""

import errno
import json
import logging
import os
import threading
from pathlib import Path

import pytest
from sqlalchemy import select

from app import audit, jobs, locks, settings_store
from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Library, OrganizeItem, TrashItem
from app.services import organizer, safe_move, trash
from tests.test_duplicates_bulk import _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


def _admin():
    from app.main import app

    return _client(app, "safety-admin", admin=True)


def _dump_item(db, libs, name: str) -> tuple[Comic, OrganizeItem]:
    comic = import_file(db, make_cbz(libs / "Dump" / f"{name}.cbz"))
    item = organizer.propose(db, comic)
    item.publisher = "Safepub"
    organizer.refresh_destination(db, item)
    db.commit()
    return comic, item


# --- the trash folder ------------------------------------------------------------------------------------------

def test_trash_path_setting_is_validated(libs, tmp_path, monkeypatch):  # noqa: F811
    client = _admin()
    try:
        def put(value):
            return client.put("/api/admin/settings", json={"trash_path": value}, headers=H)

        assert put("").status_code == 400
        assert put("   ").status_code == 400
        assert put("relative/trash").status_code == 400
        assert put(".").status_code == 400
        assert put("/").status_code == 400
        assert put(str(libs / "Comics" / "_Trash")).status_code == 400  # inside a library
        assert put(str(libs / "Dump")).status_code == 400  # the Dump itself
        assert put(str(libs)).status_code == 400  # holds the libraries
        locked = tmp_path / "ro"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            if not os.access(locked, os.W_OK):  # (root ignores the mode)
                assert put(str(locked / "Trash")).status_code == 400
        finally:
            locked.chmod(0o700)
        # another disk than every library (e.g. the container's own file system)
        real_stat = os.stat
        other = tmp_path / "otherdisk"

        def fake_stat(path, *a, **kw):
            st = real_stat(path, *a, **kw)
            if str(path).startswith(str(other)) or Path(path) == tmp_path:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 999, *tuple(st)[3:]))
            return st

        monkeypatch.setattr("app.api.admin.os.stat", fake_stat)
        assert put(str(other / "Trash")).status_code == 400
        monkeypatch.undo()
        good = libs.parent / "SafeTrash"
        res = put(str(good))
        assert res.status_code == 200, res.text
        assert res.json()["trash_path"] == str(good) and good.is_dir()
        with session_scope() as db:
            assert settings_store.trash_dir(db) == good
            settings_store.set_setting(db, "trash_path", settings_store.default_trash_dir().as_posix())
    finally:
        client.__exit__(None, None, None)


@pytest.mark.parametrize("bad", ["", ".", "relative/Trash", "LIB"])
def test_a_bad_stored_trash_path_falls_back_to_the_default(libs, bad):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "trash_path", str(libs / "Comics" / "T") if bad == "LIB" else bad)
        assert settings_store.trash_dir(db) == settings_store.default_trash_dir()
        path = make_cbz(libs / "Comics" / "Fallback" / f"Fallback {len(bad)} 001.cbz")
        item = trash.move_to_trash(db, import_file(db, path), commit=True)
        assert Path(item.trash_path).is_relative_to(settings_store.default_trash_dir())
        assert Path(item.trash_path).is_file() and Path(item.trash_path).is_absolute()
        settings_store.set_setting(db, "trash_path", str(settings_store.default_trash_dir()))


# --- moves never overwrite ---------------------------------------------------------------------------------------

def test_move_file_never_overwrites(tmp_path):
    a, taken = tmp_path / "a.cbz", tmp_path / "out" / "Book.cbz"
    a.write_bytes(b"AAA")
    taken.parent.mkdir()
    taken.write_bytes(b"TAKEN")
    dest = safe_move.move_file(a, taken)
    assert dest.name == "Book (2).cbz" and dest.read_bytes() == b"AAA" and taken.read_bytes() == b"TAKEN"
    b = tmp_path / "b.cbz"
    b.write_bytes(b"BBB")
    with pytest.raises(FileExistsError):
        safe_move.move_file(b, taken, unique=False)
    assert b.read_bytes() == b"BBB" and taken.read_bytes() == b"TAKEN"


@pytest.mark.parametrize("mode", ["no_renameat2", "no_link"])
def test_move_file_fallbacks_never_overwrite(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    if mode == "no_link":
        def no_link(*_a, **_k):
            raise OSError(errno.EPERM, "links not supported")

        monkeypatch.setattr(safe_move.os, "link", no_link)
    src, dest = tmp_path / "s.cbz", tmp_path / "d.cbz"
    src.write_bytes(b"SRC")
    dest.write_bytes(b"DEST")
    out = safe_move.move_file(src, dest)
    assert out.name == "d (2).cbz" and out.read_bytes() == b"SRC" and dest.read_bytes() == b"DEST"
    assert not src.exists()


def test_move_file_across_disks_copies_then_claims_the_name(tmp_path, monkeypatch):
    real = safe_move.rename_noreplace
    src = tmp_path / "x.cbz"
    src.write_bytes(b"X" * 5000)
    os.utime(src, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))

    def exdev(s, d):
        if Path(s) == src:
            raise OSError(errno.EXDEV, "cross-device link")
        return real(s, d)

    monkeypatch.setattr(safe_move, "rename_noreplace", exdev)
    before = safe_move.stamp(src)
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "x.cbz").write_bytes(b"OTHER")
    out = safe_move.move_file(src, tmp_path / "t" / "x.cbz")
    assert out.name == "x (2).cbz" and out.read_bytes() == b"X" * 5000 and not src.exists()
    assert (tmp_path / "t" / "x.cbz").read_bytes() == b"OTHER"
    assert not list((tmp_path / "t").glob(".rc-move-*"))
    assert safe_move.same_file(out, before)  # size + mtime kept: move_back recognises it


def test_move_back_moves_only_the_moved_file_and_never_over_another(tmp_path):
    src, dest = tmp_path / "a.cbz", tmp_path / "lib" / "a.cbz"
    src.write_bytes(b"MINE")
    before = safe_move.stamp(src)
    safe_move.move_file(src, dest)
    src.write_bytes(b"NEWCOMER")  # something took the old place meanwhile
    assert not safe_move.move_back(src, dest, before)
    assert src.read_bytes() == b"NEWCOMER" and dest.read_bytes() == b"MINE"
    src.unlink()
    dest.unlink()
    dest.write_bytes(b"A DIFFERENT FILE")  # the moved file was replaced by another one
    assert not safe_move.move_back(src, dest, before)
    assert dest.read_bytes() == b"A DIFFERENT FILE" and not src.exists()


def test_accept_never_overwrites_a_file_that_took_its_name(libs, monkeypatch):  # noqa: F811
    """The race: the accept picked a free name, a trash restore took it, the accept renamed over it. Now the
    accept's move claims the name itself and goes to "(2)"; both files keep their bytes."""
    with session_scope() as db:
        comic, item = _dump_item(db, libs, "Racetrack 001")
        dest = Path(item.dest_path)
        src = Path(comic.path)
        src_bytes = src.read_bytes()
        real = safe_move.rename_noreplace
        fired = []

        def restore_meanwhile(s, d):
            if Path(d) == dest and not fired:  # a restore puts its file there just before the accept's rename
                fired.append(1)
                make_cbz(dest)
            return real(s, d)

        monkeypatch.setattr(safe_move, "rename_noreplace", restore_meanwhile)
        restored_bytes = None
        organizer.apply_item(db, item)
        db.commit()
        restored_bytes = dest.read_bytes()
        accepted = db.get(Comic, comic.id)
        assert fired and Path(accepted.path).name == "Racetrack 001 (2).cbz"
        assert Path(accepted.path).read_bytes() == src_bytes
        assert restored_bytes != src_bytes and dest.is_file()


def test_accept_whose_database_write_fails_goes_back_verified(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        comic, item = _dump_item(db, libs, "Backtrack 001")
        src, comic_id, item_id = Path(comic.path), comic.id, item.id
        src_bytes = src.read_bytes()

        def boom(*_a, **_k):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(organizer.hashes, "remember_current", boom)
        with pytest.raises(RuntimeError):
            organizer.apply_item(db, db.get(OrganizeItem, item_id))
        assert src.read_bytes() == src_bytes  # back in the Dump, where the row still points
        assert Path(db.get(Comic, comic_id).path) == src
    # the moved file was swapped for another one before the undo: it is not taken back over the Dump name
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        target = Path(item.dest_path)

        def swap_then_fail(*_a, **_k):
            moved = next(target.parent.glob("Backtrack 001*.cbz"))
            moved.unlink()
            make_cbz(moved, pages=5)
            raise RuntimeError("database is locked")

        monkeypatch.setattr(organizer.hashes, "remember_current", swap_then_fail)
        with pytest.raises(RuntimeError):
            organizer.apply_item(db, item)
        assert not src.exists()  # left where it is (logged), never moved over anything
        assert next(target.parent.glob("Backtrack 001*.cbz")).is_file()


def test_restore_waits_for_the_dump_lock(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Lockstep" / "Lockstep 001.cbz")
    with session_scope() as db:
        item_id = trash.move_to_trash(db, import_file(db, path), commit=True).id
    monkeypatch.setattr(locks, "DUMP_LOCK_WAIT", 0.2)
    held, release = threading.Event(), threading.Event()

    def holder():
        with locks.DUMP_LOCK:
            held.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    try:
        with session_scope() as db:
            with pytest.raises(locks.DumpBusy):
                trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
    finally:
        release.set()
        t.join()
    assert not path.exists()
    with session_scope() as db:
        trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
    assert path.is_file()


# --- an accept never pulls a file out of the trash ----------------------------------------------------------------

def test_a_trashed_dump_file_is_never_accepted(libs):  # noqa: F811
    with session_scope() as db:
        comic, item = _dump_item(db, libs, "Binned 001")
        comic_id, item_id = comic.id, item.id
        tid = trash.move_to_trash(db, comic, reason="dump", commit=True).id
        assert db.get(OrganizeItem, item_id).status == "trashed"
        trash_file = Path(db.get(TrashItem, tid).trash_path)
    client = _admin()
    try:
        res = client.post("/api/dump/apply", json={"item_ids": [item_id]}, headers=H)
        assert res.status_code == 200 and res.json()["queued"] == 0
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        jobs._mark_queued(db, [item_id])  # a job queued another way: the item is still not marked
        db.commit()
        item = db.get(OrganizeItem, item_id)
        assert item.status == "trashed"
        item.status = "proposed"  # even an item left "proposed" by an older version
        with pytest.raises(ValueError):
            organizer.apply_item(db, item)
        db.rollback()
    assert trash_file.is_file()
    with session_scope() as db:
        restored = trash.restore_item(db, db.get(TrashItem, tid), commit=True)
        assert restored.library.is_dump
        assert db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic_id)).status == "proposed"


# --- multi-file trash commits file by file ------------------------------------------------------------------------

def _library_book(db, libs, name: str) -> tuple[Comic, list[Comic]]:
    folder = libs / "Comics" / name
    book = import_file(db, make_cbz(folder / f"{name} 001.cbz"))
    kids = [import_file(db, make_cbz(folder / f"{name} 001 {k}.cbz")) for k in ("alt", "extra")]
    for k in kids:
        k.book_id, k.file_role, k.series_id = book.id, "format", None
    db.commit()
    return book, kids


def test_book_trash_failing_halfway_strands_no_file(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        book, (alt, extra) = _library_book(db, libs, "Halfway")
        ids = book.id, alt.id, extra.id
        paths = [Path(c.path) for c in (book, alt, extra)]
    real = safe_move.move_file

    def fail_extra(src, dest, **kw):
        if Path(src).name == "Halfway 001 extra.cbz" and ".rc-" not in Path(dest).name:
            raise OSError(errno.EIO, "I/O error")
        return real(src, dest, **kw)

    monkeypatch.setattr(safe_move, "move_file", fail_extra)
    client = _admin()
    try:
        res = client.post(f"/api/comics/{ids[0]}/trash?with_files=true", headers=H)
        assert res.status_code == 500
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        b, a, e = (db.get(Comic, i) for i in ids)
        assert a.trashed and Path(a.path).is_file()  # moved and recorded together
        assert db.scalar(select(TrashItem).where(TrashItem.comic_id == a.id)) is not None
        assert not e.trashed and Path(e.path) == paths[2] and paths[2].is_file()
        assert not b.trashed and paths[0].is_file()


def test_a_failed_commit_after_the_move_puts_the_file_back(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Commitfail" / "Commitfail 001.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        real_commit = db.commit

        def boom():
            raise RuntimeError("disk I/O error")

        monkeypatch.setattr(db, "commit", boom)
        with pytest.raises(RuntimeError):
            trash.move_to_trash(db, comic, commit=True)
        monkeypatch.setattr(db, "commit", real_commit)
    assert path.is_file()
    with session_scope() as db:
        assert not db.get(Comic, comic_id).trashed
        assert db.scalar(select(TrashItem).where(TrashItem.comic_id == comic_id)) is None


# --- "Remove selected" in one group ------------------------------------------------------------------------------

def _group(db, comics, reason="same_issue") -> int:
    g = DuplicateGroup(reason=reason, signature=f"{reason}:{','.join(str(c.id) for c in comics)}")
    g.members = [DuplicateMember(comic_id=c.id) for c in comics]
    db.add(g)
    db.commit()
    return g.id


def test_single_group_remove_selected_uses_the_bulk_guards(libs):  # noqa: F811
    with session_scope() as db:
        mk = lambda n: import_file(db, make_cbz(libs / "Comics" / "Onegroup" / f"{n}.cbz"))  # noqa: E731
        a, b = mk("Onegroup 001 a"), mk("Onegroup 001 b")
        b.book_id = a.id  # the PDF of the same book
        g_book = _group(db, [a, b])
        c, d = mk("Onegroup 002 c"), mk("Onegroup 002 d")
        c.language, d.language = "en", "pl"
        g_lang = _group(db, [c, d])
        e, f = mk("Onegroup 003 e"), mk("Onegroup 003 f")
        e.language = "en"  # f: unknown language
        g_unknown = _group(db, [e, f])
        x, y, z = mk("Onegroup 004 x"), mk("Onegroup 004 y"), mk("Onegroup 004 z")
        g_last = _group(db, [x, y, z])
        trash.move_to_trash(db, x, commit=True)  # already in the trash: not a copy that stays
        ids = {k: v.id for k, v in dict(a=a, b=b, c=c, d=d, e=e, f=f, x=x, y=y, z=z).items()}
    client = _admin()
    try:
        def resolve(group, trash_ids):
            return client.post(f"/api/duplicates/{group}/resolve", json={"trash": trash_ids}, headers=H)

        assert resolve(g_book, [ids["b"]]).status_code == 409  # another format of a book
        assert resolve(g_lang, [ids["d"]]).status_code == 409  # another language
        res = resolve(g_unknown, [ids["f"]])
        assert res.status_code == 409 and "Language not verified" in res.text
        res = resolve(g_last, [ids["y"], ids["z"]])  # x is in the trash: y and z are the last live copies
        assert res.status_code == 409 and "Keep at least one copy" in res.text
        res = resolve(g_last, [ids["y"]])
        assert res.status_code == 200 and res.json()["trashed"] == 1
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        assert not any(db.get(Comic, ids[k]).trashed for k in "abcdefz")
        assert db.get(Comic, ids["y"]).trashed
        assert db.get(DuplicateGroup, g_last).status == "resolved"


def test_unknown_language_is_protected_next_to_a_known_one():
    from app.services.duplicates import protected_reason

    known, unknown, unknown2 = Comic(language="en"), Comic(language=None), Comic(language=None)
    for i, c in enumerate((known, unknown, unknown2), 1):
        c.format, c.book_id, c.id = "issue", None, i
    assert protected_reason(unknown, [known]) == "Language not verified"
    assert protected_reason(known, [unknown]) == "Another language"  # protected by the older rule
    assert protected_reason(unknown, [unknown2]) is None
    assert protected_reason(unknown, [known], "identical") is None  # the same bytes: the same language
    assert protected_reason(unknown, [known], "same_pages") is None
    assert protected_reason(known, [Comic(id=4, language="en", format="issue")]) is None


# --- a book's file being accepted is not trashed with the book -----------------------------------------------------

def test_trash_with_files_refuses_a_child_being_accepted(libs):  # noqa: F811
    with session_scope() as db:
        book, item = _dump_item(db, libs, "Childbook 001")
        child, child_item = _dump_item(db, libs, "Childbook 001 alt")
        child.book_id, child.file_role = book.id, "format"
        child_item.status = "queued"  # accepted, its job moves it
        db.commit()
        ids, paths = (book.id, child.id), (Path(book.path), Path(child.path))
    client = _admin()
    try:
        res = client.post(f"/api/comics/{ids[0]}/trash?with_files=true", headers=H)
        assert res.status_code == 409, res.text
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        assert not db.get(Comic, ids[0]).trashed and not db.get(Comic, ids[1]).trashed
        assert all(p.is_file() for p in paths)
        db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == ids[1])).status = "proposed"


# --- one comic trashed twice -------------------------------------------------------------------------------------

def test_a_second_trash_of_the_same_comic_is_a_no_op(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Twice" / "Twice 001.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    with session_scope() as first, session_scope() as second:
        a, b = first.get(Comic, comic_id), second.get(Comic, comic_id)
        assert not a.trashed and not b.trashed  # both sessions saw it live
        item_a = trash.move_to_trash(first, a, commit=True)
        item_b = trash.move_to_trash(second, b, commit=True)
        assert item_b.id == item_a.id
    with session_scope() as db:
        items = list(db.scalars(select(TrashItem).where(TrashItem.comic_id == comic_id)))
        assert len(items) == 1 and Path(items[0].trash_path).is_file()
        assert db.get(Comic, comic_id).path == items[0].trash_path


def test_repair_removes_the_empty_second_item_of_a_double_trash(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Doubled" / "Doubled 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        real = trash.move_to_trash(db, comic, commit=True)
        # what 0.25 left behind: a second item on a reserved "(2)" slot with no file, the row pointing at it
        slot = str(Path(real.trash_path).with_name("Doubled 001 (2).cbz"))
        bogus = TrashItem(comic_id=comic.id, original_path=str(path), trash_path=slot, file_name=path.name,
                          file_size=1, library_name="Comics", reason="duplicate", progress_json="[]",
                          snapshot_json=json.dumps({"file_missing": True}), trashed_at=real.trashed_at)
        db.add(bogus)
        db.flush()
        comic.path = slot
        db.commit()
        real_id, bogus_id, comic_id = real.id, bogus.id, comic.id
    with session_scope() as db:
        assert trash.repair_double_items(db) == 1
    with session_scope() as db:
        assert db.get(TrashItem, bogus_id) is None and db.get(TrashItem, real_id) is not None
        assert db.get(Comic, comic_id).path == db.get(TrashItem, real_id).trash_path
        assert trash.repair_double_items(db) == 0  # idempotent
        restored = trash.restore_item(db, db.get(TrashItem, real_id), commit=True)
        assert Path(restored.path) == path and path.is_file()


# --- audit trail ------------------------------------------------------------------------------------------------

def test_file_moves_are_logged_with_who(libs, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.audit")
    path = make_cbz(libs / "Comics" / "Logged" / "Logged 001.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
        dump_comic, item = _dump_item(db, libs, "Logged accept 001")
        dump_id = dump_comic.id
    client = _admin()
    try:
        assert client.post(f"/api/comics/{comic_id}/trash", headers=H).status_code == 200
        with session_scope() as db:
            tid = db.scalar(select(TrashItem.id).where(TrashItem.comic_id == comic_id))
        assert client.post(f"/api/trash/{tid}/restore", headers=H).status_code == 200
        assert client.post(f"/api/comics/{comic_id}/trash", headers=H).status_code == 200
        with session_scope() as db:
            tid = db.scalar(select(TrashItem.id).where(TrashItem.comic_id == comic_id))
        assert client.delete(f"/api/trash/{tid}", headers=H).status_code == 200
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db, audit.actor("job dump_apply#1 for safety-admin"):
        organizer.apply_item(db, db.get(OrganizeItem, item.id))
        db.commit()
    lines = [r.getMessage() for r in caplog.records if r.name == "app.audit"]
    mine = [m for m in lines if f"comic={comic_id} " in m]
    assert [m.split()[1] for m in mine] == ["trash", "restore", "trash", "delete"]
    assert all('name="Logged 001.cbz"' in m and "by=safety-admin" in m for m in mine)
    assert str(path) in mine[0] and "_Trash" in mine[0]
    accept = [m for m in lines if f"comic={dump_id} " in m]
    assert accept and accept[0].startswith("FILE accept") and "for safety-admin" in accept[0]
    with session_scope() as db:
        assert db.get(Library, db.get(Comic, dump_id).library_id).is_dump is False


# --- a file going to Books is a book at once ---------------------------------------------------

def _books_lib(db, libs):
    lib = db.scalar(select(Library).where(Library.kind == "book"))
    if lib is None:
        lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


def _pdf(path: Path) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 90), (10, 20, 30)).save(path, "PDF")
    return path


def test_dump_epub_is_proposed_as_a_book(libs):  # noqa: F811
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import bookfiles

    with session_scope() as db:
        books = _books_lib(db, libs)
        path = bookfiles.make_epub(libs / "Dump" / "Formatfit Novel.epub", "Formatfit Novel", ["A. Writer"])
        item = organizer.propose(db, import_file(db, path))
        assert item.library_id == books.id and item.format == "book"


def test_choosing_books_in_the_dump_sets_the_book_format_over_a_series_lead(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        comics = db.scalar(select(Library).where(Library.name == "Comics"))
        one = organizer.propose(db, import_file(db, _pdf(libs / "Dump" / "Leadfit Saga v01.pdf")))
        two = organizer.propose(db, import_file(db, _pdf(libs / "Dump" / "Leadfit Saga v02.pdf")))
        organizer.update_item(db, one, {"library_id": comics.id, "format": "tpb"})  # the series lead: TPBs
        organizer.update_item(db, two, {"library_id": books.id}, propagate=False)
        assert two.format == "book"
        organizer.propose(db, two.comic)  # proposed again with the tpb lead around: still a book
        assert two.library_id == books.id and two.format == "book"
        organizer.update_item(db, one, {"library_id": books.id, "format": "tpb"})  # a comic format typed for Books
        assert one.format == "book" and two.format == "book"
        db.rollback()


def test_moving_a_comic_into_books_makes_it_a_book(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        comic = import_file(db, _pdf(libs / "Comics" / "Movefit" / "Movefit 001.pdf"))
        comic.format = "tpb"
        db.commit()
        comic_id, books_id = comic.id, books.id
    client = _admin()
    try:
        res = client.patch(f"/api/comics/{comic_id}", json={"library_id": books_id}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json()["format"] == "book"
    finally:
        client.__exit__(None, None, None)


def test_same_inode_with_other_content_is_not_the_moved_file(tmp_path):
    # Deterministic stand-in for inode reuse: the same inode now holds other bytes.
    path = tmp_path / "a.cbz"
    path.write_bytes(b"MINE")
    before = safe_move.stamp(path)
    assert safe_move.same_file(path, before)
    with open(path, "ab") as fh:
        fh.write(b" AND MORE")
    assert safe_move.stamp(path).ino == before.ino
    assert not safe_move.same_file(path, before)
    os.utime(path, ns=(before.mtime_ns, before.mtime_ns))
    assert not safe_move.same_file(path, before)  # the size still differs
