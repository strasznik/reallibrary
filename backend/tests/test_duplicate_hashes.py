"""Duplicate detection beyond identical bytes: the original SHA-256 kept across rewrites, and the "same pages"
content hash (services/hashes.py), in the Dump gate and in the library duplicates."""

import hashlib
import io
import os
import zipfile
from pathlib import Path

import py7zr
import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, ComicHash, DuplicateGroup, OrganizeItem
from app.services import duplicates, hashes, organizer, replace, scanner, sidecar
from app.services.archive import open_container
from app.services.comicinfo_writer import convert_to_cbz, write_into_cbz
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


class Ctx:
    def __init__(self):
        self.failed: list = []

    def update(self, **_kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def pages_for(tag: str, n: int = 4) -> list[bytes]:
    """Page images unique to ``tag`` (a JPEG comment), the same bytes every time for one tag."""
    out = []
    for i in range(n):
        buf = io.BytesIO()
        Image.new("RGB", (60, 90), (i * 50, 30, 60)).save(buf, "JPEG", comment=f"{tag}-{i}".encode())
        out.append(buf.getvalue())
    return out


def cbz(path: Path, pages: list[bytes], comicinfo: str | None = None, extra: dict[str, bytes] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i, data in enumerate(pages):
            zf.writestr(f"{i + 1:03d}.jpg", data)
        if comicinfo is not None:
            zf.writestr("ComicInfo.xml", comicinfo)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return path


def xml(series: str, notes: str = "Scanned by someone") -> str:
    return (f"<?xml version='1.0'?><ComicInfo><Series>{series}</Series><Number>1</Number>"
            f"<Notes>{notes}</Notes></ComicInfo>")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def accept(db, comic: Comic) -> OrganizeItem:
    """The Dump flow: analysis (SHA-256), proposal, accept."""
    organizer.ensure_full_hash(comic)
    item = organizer.propose(db, comic)
    organizer.update_item(db, item, {"publisher": "Test"})
    organizer.apply_item(db, item)
    return item


# --- the fingerprint ---------------------------------------------------------------------------------------------

def test_content_hash_ignores_metadata_and_follows_the_pages(tmp_path):
    pages = pages_for("fp")
    a = cbz(tmp_path / "a.cbz", pages, xml("A"))
    b = cbz(tmp_path / "b.cbz", pages, xml("B, other tagger"), {"ComicInfo.original.xml": b"<x/>", "notes.txt": b"hi"})
    c = cbz(tmp_path / "c.cbz", pages[:-1] + pages_for("other")[-1:], xml("A"))
    d = cbz(tmp_path / "d.cbz", list(reversed(pages)), xml("A"))  # same images, other reading order
    fp = {}
    for p in (a, b, c, d):
        with open_container(p) as container:
            fp[p.name] = hashes.fingerprint(container)
    assert fp["a.cbz"][0] and fp["a.cbz"][0] == fp["b.cbz"][0]
    assert fp["c.cbz"][0] != fp["a.cbz"][0] and fp["d.cbz"][0] != fp["a.cbz"][0]
    assert set(fp["b.cbz"][1]) == {"ComicInfo.xml", "ComicInfo.original.xml", "notes.txt"}
    assert fp["a.cbz"][1]["ComicInfo.xml"] != fp["b.cbz"][1]["ComicInfo.xml"]


def test_content_hash_is_the_same_for_cb7_and_cbz(tmp_path):
    pages = pages_for("seven")
    a = cbz(tmp_path / "a.cbz", pages)
    b = tmp_path / "b.cb7"
    with py7zr.SevenZipFile(b, "w") as zf:
        for i, data in enumerate(pages):
            zf.writestr(data, f"{i + 1:03d}.jpg")
    with open_container(a) as ca, open_container(b) as cb:
        assert hashes.fingerprint(ca)[0] == hashes.fingerprint(cb)[0] != ""


def test_pdf_and_books_have_no_content_hash(libs):  # noqa: F811
    pdf = libs / "Comics" / "Hashes" / "Paper 001.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (100, 150), (1, 2, 3)).save(pdf, "PDF")
    with session_scope() as db:
        comic = import_file(db, pdf)
        assert comic.content_hash == hashes.NO_CONTENT


# --- the Dump gate -----------------------------------------------------------------------------------------------

def test_written_comicinfo_does_not_hide_a_reimport_of_the_original(libs):  # noqa: F811
    """Imported with "write metadata into the file", the same file again in Dump."""
    original = cbz(libs / "Dump" / "Gate Original 001 (2020).cbz", pages_for("gate-orig"), xml("Gate Original"))
    keep = original.read_bytes()
    with session_scope() as db:
        comic = import_file(db, original)
        accept(db, comic)
        imported_hash = hashlib.sha256(keep).hexdigest()
        assert hashes.original_sha256(db, comic) == imported_hash
        assert write_into_cbz(comic) == "written"
        db.flush()
        assert comic.full_hash is None and comic.content_hash  # bytes changed, the pages did not
        assert hashes.original_sha256(db, comic) == imported_hash  # kept across the rewrite
        library_id = comic.id

    again = libs / "Dump" / "Gate Original 001 (2020) again.cbz"
    again.write_bytes(keep)
    with session_scope() as db:
        dump_comic = import_file(db, again)
        organizer.ensure_full_hash(dump_comic)
        item = organizer.propose(db, dump_comic)
        assert "same original file" in (item.message or "")
        match = organizer.library_match(db, dump_comic)
        assert (match.comic.id, match.kind, match.origin) == (library_id, "original", "import")
        with pytest.raises(organizer.DuplicateFileError):
            organizer.apply_item(db, item)
    assert again.exists()  # nothing moved


def test_first_write_of_a_scanned_comic_keeps_its_hash(libs):  # noqa: F811
    """A comic copied straight into a library (never hashed) is hashed once, right before its first rewrite."""
    path = cbz(libs / "Comics" / "Hashes" / "Scanned 001.cbz", pages_for("scanned"), xml("Scanned"))
    before = sha(path)
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.full_hash is None
        assert write_into_cbz(comic) == "written"
        db.flush()
        rows = db.execute(select(ComicHash.kind, ComicHash.hash, ComicHash.origin)
                          .where(ComicHash.comic_id == comic.id)).all()
        assert ("sha256", before, "before_write") in rows
        # a second write: the file is already ours, nothing is hashed again
        comic.title = "Another title"
        assert write_into_cbz(comic) == "written"
        db.flush()
        assert db.scalar(select(ComicHash.id).where(ComicHash.comic_id == comic.id, ComicHash.kind == "sha256")
                         .order_by(ComicHash.id.desc())) is not None
        assert hashes.original_sha256(db, comic) == before
        assert len([r for r in db.scalars(select(ComicHash).where(ComicHash.comic_id == comic.id,
                                                                  ComicHash.kind == "sha256"))]) == 1


def test_same_pages_other_comicinfo_is_caught(libs):  # noqa: F811
    pages = pages_for("gate-pages")
    lib_file = cbz(libs / "Comics" / "Hashes" / "Pages Gate 001.cbz", pages, xml("Pages Gate"))
    dump_file = cbz(libs / "Dump" / "Pages Gate 001 [retagged].cbz", pages, xml("Pages Gate", "Other tagger"),
                    {"ComicInfo.original.xml": b"<ComicInfo/>"})
    with session_scope() as db:
        lib_comic = import_file(db, lib_file)
        dump_comic = import_file(db, dump_file)
        organizer.ensure_full_hash(dump_comic)
        item = organizer.propose(db, dump_comic)
        assert "same pages" in (item.message or "")
        match = organizer.library_match(db, dump_comic)
        assert (match.comic.id, match.kind) == (lib_comic.id, "pages")

        from app.api.manage import _item_dict

        shown = _item_dict(item, dump_comic, db)["library_match"]
        assert shown["match"] == "pages" and shown["id"] == lib_comic.id and shown["page_count"] == 4
        assert shown["metadata"] == {"changed": ["ComicInfo.xml"], "only_here": ["ComicInfo.original.xml"],
                                     "only_library": []}
        with pytest.raises(organizer.DuplicateFileError):
            organizer.apply_item(db, item)
        organizer.apply_item(db, item, allow_duplicate=True)  # "Keep both"
        assert item.status == "applied"


def test_a_different_comic_is_not_a_duplicate(libs):  # noqa: F811
    cbz(libs / "Comics" / "Hashes" / "Different 001.cbz", pages_for("diff-a"), xml("Different"))
    dump_file = cbz(libs / "Dump" / "Different 001.cbz", pages_for("diff-b"), xml("Different"))
    with session_scope() as db:
        import_file(db, libs / "Comics" / "Hashes" / "Different 001.cbz")
        dump_comic = import_file(db, dump_file)
        organizer.ensure_full_hash(dump_comic)
        assert organizer.library_match(db, dump_comic) is None
        item = organizer.propose(db, dump_comic)
        assert "already in the library" not in (item.message or "")


def test_bulk_accept_does_not_import_a_same_pages_copy(libs):  # noqa: F811
    pages = pages_for("bulk")
    cbz(libs / "Comics" / "Hashes" / "Bulk 001.cbz", pages, xml("Bulk"))
    dump_file = cbz(libs / "Dump" / "Bulk 001 (other tags).cbz", pages, xml("Bulk", "Other"))
    with session_scope() as db:
        import_file(db, libs / "Comics" / "Hashes" / "Bulk 001.cbz")
        item = organizer.propose(db, import_file(db, dump_file))
        organizer.update_item(db, item, {"publisher": "Test"})
        item_id = item.id
    ctx = Ctx()
    with session_scope() as db:
        jobs._mark_queued(db, [item_id])  # what enqueue does: the handler moves accepted ("queued") items only
    jobs.HANDLERS["dump_apply"](ctx, {"item_ids": [item_id]})
    assert dump_file.exists() and [i for i, _ in ctx.failed] == [item_id]
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).status == "error"


def test_convert_keeps_the_original_hash_and_the_pages(libs):  # noqa: F811
    pages = pages_for("convert")
    path = libs / "Comics" / "Hashes" / "Convert Keep 001.cb7"
    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i, data in enumerate(pages):
            zf.writestr(data, f"{i + 1:03d}.jpg")
    keep = path.read_bytes()
    with session_scope() as db:
        comic = import_file(db, path)
        content = comic.content_hash
        assert content
        convert_to_cbz(db, comic)
        db.flush()
        assert comic.file_ext == ".cbz" and comic.content_hash == content  # pages copied 1:1
        assert hashes.original_sha256(db, comic) == hashlib.sha256(keep).hexdigest()
        comic_id = comic.id
    again = libs / "Dump" / "Convert Keep 001.cb7"
    again.write_bytes(keep)
    with session_scope() as db:
        dump_comic = import_file(db, again)
        organizer.ensure_full_hash(dump_comic)
        match = organizer.library_match(db, dump_comic)
        assert (match.comic.id, match.kind, match.origin) == (comic_id, "original", "converted")


def test_convert_keeps_the_owner_and_the_permissions(libs, monkeypatch):  # noqa: F811
    """Only root may give a file away: what is asked for is looked at, the permissions are really set."""
    path = libs / "Comics" / "Hashes" / "Convert Owner 001.cb7"
    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i, data in enumerate(pages_for("convert-owner")):
            zf.writestr(data, f"{i + 1:03d}.jpg")
    os.chmod(path, 0o604)
    st, given = path.stat(), []
    monkeypatch.setattr(os, "chown", lambda p, uid, gid, **kw: given.append((Path(p).suffix, uid, gid)))
    with session_scope() as db:
        comic = import_file(db, path)
        convert_to_cbz(db, comic)
        db.flush()
        assert comic.path.endswith(".cbz") and os.stat(comic.path).st_mode & 0o777 == 0o604
    assert given == [(".cbz", st.st_uid, st.st_gid)]


def test_replace_keeps_the_old_hashes(libs):  # noqa: F811
    old_pages, new_pages = pages_for("replace-old"), pages_for("replace-new")
    first = cbz(libs / "Dump" / "Replace Keep 001.cbz", old_pages, xml("Replace Keep"))
    first_bytes = first.read_bytes()
    with session_scope() as db:
        comic = import_file(db, first)
        accept(db, comic)
        old_content = comic.content_hash
        better = cbz(libs / "Dump" / "Replace Keep 001 (HD).cbz", new_pages, xml("Replace Keep"))
        better_hash = sha(better)
        dump_comic = import_file(db, better)
        organizer.ensure_full_hash(dump_comic)
        replace.replace_from_dump(db, dump_comic, comic)
        db.flush()
        assert comic.full_hash == better_hash  # moved, not rewritten: still true
        assert comic.content_hash != old_content
        rows = set(db.execute(select(ComicHash.kind, ComicHash.hash, ComicHash.origin)
                              .where(ComicHash.comic_id == comic.id)).all())
        assert ("sha256", hashlib.sha256(first_bytes).hexdigest(), "import") in rows
        assert ("sha256", better_hash, "replace") in rows
        assert ("pages", old_content, "import") in rows
        comic_id = comic.id
    # the old version turns up again: the same original file; retagged: the same pages as the old version
    old_again = libs / "Dump" / "Replace Keep 001 old.cbz"
    old_again.write_bytes(first_bytes)
    retagged = cbz(libs / "Dump" / "Replace Keep 001 retagged.cbz", old_pages, xml("Replace Keep", "Retagged"))
    with session_scope() as db:
        c1, c2 = import_file(db, old_again), import_file(db, retagged)
        organizer.ensure_full_hash(c1)
        organizer.ensure_full_hash(c2)
        assert organizer.library_match(db, c1).kind == "original"
        m2 = organizer.library_match(db, c2)
        assert (m2.comic.id, m2.kind, m2.origin) == (comic_id, "pages", "import")


def test_sidecar_keeps_the_original_hash_for_a_rescan(libs):  # noqa: F811
    path = cbz(libs / "Dump" / "Sidecar Keep 001.cbz", pages_for("sidecar"), xml("Sidecar Keep"))
    original = sha(path)
    with session_scope() as db:
        comic = import_file(db, path)
        accept(db, comic)
        assert "original_sha256" not in (sidecar.read(comic.path) or {})  # unchanged file: sidecar untouched
        write_into_cbz(comic)
        db.flush()
        from app.services.library import save_sidecar

        save_sidecar(db, comic)
        assert sidecar.read(comic.path)["original_sha256"] == original
        # a database loss: the history is gone, the rescan brings the original back from the sidecar
        for row in db.scalars(select(ComicHash).where(ComicHash.comic_id == comic.id)):
            db.delete(row)
        db.flush()
        new_path = Path(comic.path)
        scanner.process_file(db, comic.library, new_path, new_path.stat(), force=True)
        db.flush()
        assert hashes.original_sha256(db, comic) == original


# --- the upgrade backfill ----------------------------------------------------------------------------------------

def test_backfill_job(libs):  # noqa: F811
    root = libs / "Comics" / "Backfill"
    plain = cbz(root / "Plain 001.cbz", pages_for("bf-plain"), xml("Plain"))
    ours = cbz(root / "Ours 001.cbz", pages_for("bf-ours"), xml("Ours", "Tagged with RealComics 0.02"))
    kept = cbz(root / "Kept 001.cbz", pages_for("bf-kept"), xml("Kept", "Tagged with RealLibrary 0.04"),
               {"ComicInfo.original.xml": b"<ComicInfo/>"})
    unhashed = cbz(root / "Unhashed 001.cbz", pages_for("bf-unhashed"))
    with session_scope() as db:
        comics = [import_file(db, p) for p in (plain, ours, kept, unhashed)]
        for c in comics:  # as an older version left them: no content hash, a full hash where known
            c.content_hash = None
            c.content_extras_json = None
            if c.file_name != "Unhashed 001.cbz":
                c.full_hash = sha(Path(c.path))
            for row in db.scalars(select(ComicHash).where(ComicHash.comic_id == c.id)):
                db.delete(row)
        ids = {c.file_name: c.id for c in comics}
    ctx = Ctx()
    jobs.HANDLERS["content_hashes"](ctx, {})
    assert not ctx.failed
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.id.in_(ids.values()))):
            assert c.content_hash, c.file_name
        originals = {name: hashes.original_sha256(db, db.get(Comic, cid)) for name, cid in ids.items()}
        assert originals["Plain 001.cbz"] == sha(plain)  # never rewritten: its current hash is the original
        assert originals["Ours 001.cbz"] is None  # written by the app (old name): not the original bytes
        assert originals["Kept 001.cbz"] is None
        assert originals["Unhashed 001.cbz"] is None  # never hashed: no full read just for this
        assert db.scalar(jobs.content_hashes_query().where(Comic.id.in_(ids.values()))) is None
    # resumable: a second run finds nothing left
    jobs.HANDLERS["content_hashes"](Ctx(), {})


# --- library duplicates ------------------------------------------------------------------------------------------

def test_duplicates_group_same_pages(libs):  # noqa: F811
    pages = pages_for("dup-pages")
    a = cbz(libs / "Comics" / "DupPages" / "Dup Pages 001.cbz", pages, xml("Dup Pages"))
    b = cbz(libs / "Comics" / "DupPages Other" / "Dup Pages 001 (retag).cbz", pages, xml("Dup Pages", "x"))
    with session_scope() as db:
        ids = sorted(import_file(db, p).id for p in (a, b))
        duplicates.detect(db)
        groups = [g for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.reason == "same_pages"))
                  if sorted(m.comic_id for m in g.members) == ids]
        assert len(groups) == 1


def test_duplicates_leave_a_books_files_alone(libs):  # noqa: F811
    """A book's other formats and attachments are one book, not copies: never a "same pages" group, even if they
    had a content hash (e-books and attachments have none)."""
    from tests.test_book_files import _books, _file, _pdf, _scan, bookfiles

    root = libs / "Books" / "Hash Author"
    epub = bookfiles.make_epub(root / "Hash Book.epub", "Hash Book", ["Hash Author"])
    pdf = _pdf(root / "Hash Book.pdf", "Hash Book")
    extras = _file(root / "Hash Book.zip", b"maps and extras")
    with session_scope() as db:
        lib = _books(db, libs)
        book, fmt, att = _scan(db, lib, epub, pdf, extras)
        db.refresh(fmt)
        db.refresh(att)
        assert (book.content_hash, fmt.content_hash, att.content_hash) == ("", "", "")
        assert fmt.book_id == book.id and att.book_id == book.id
        for c in (book, fmt, att):  # even with one fingerprint, a book's files never form a group
            c.content_hash = "f" * 64
        db.flush()
        duplicates.detect(db)
        ids = {book.id, fmt.id, att.id}
        assert not [g for g in db.scalars(select(DuplicateGroup))
                    if {m.comic_id for m in g.members} & ids]
        for c in (book, fmt, att):
            c.content_hash = ""


def test_comicinfo_written_under_the_old_name_is_ours(libs):  # noqa: F811
    """A ComicInfo.xml "Tagged with RealComics" (the app's name up to 0.03) is not kept as another tool's original."""
    path = cbz(libs / "Comics" / "Hashes" / "Old Name 001.cbz", pages_for("old-name"),
               xml("Old Name", "Tagged with RealComics 0.03"))
    with session_scope() as db:
        comic = import_file(db, path)
        assert write_into_cbz(comic) == "written"
    with zipfile.ZipFile(path) as zf:
        assert "ComicInfo.original.xml" not in zf.namelist()
