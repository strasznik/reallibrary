"""0.56: search inside books. EPUB and PDF text in ``<data>/fulltext.db`` (FTS5), Polish without diacritics,
incremental, never the Dump or a trashed book, scanned PDFs left out."""

import os
import sys
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library
from app.services import fulltext
from tests.test_regressions_0_04 import H, Ctx, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

POLISH = [
    "Wstęp do opowieści.\n\nNic tu nie ma.",
    "Żółw łapał źdźbło trawy w Łodzi, a gęś patrzyła z daleka.\n\nZAŻÓŁĆ GĘŚLĄ JAŹŃ.",
    "Kot siedział na płocie. Kota widziano też w sadzie, z kotem sąsiada.",
]


def _lib(db, libs, kind="book", name="Books"):  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == kind, Library.is_dump.is_(False), Library.name == name))
    if lib is None:
        lib = Library(name=name, path=str(libs / name), kind=kind, sort_order=3)
        db.add(lib)
        db.flush()
    return lib


def _epub(db, libs, title, texts, lib_name="Books"):  # noqa: F811
    lib = _lib(db, libs, name=lib_name)
    path = Path(lib.path) / "Search Author" / title / f"{title}.epub"
    bookfiles.make_epub(path, title, ["Search Author"], texts=texts, language="pl")
    return import_file(db, path)


def _run() -> Ctx:
    ctx = Ctx()
    fulltext.run(ctx, {})
    return ctx


def _hits(query):
    with session_scope() as db:
        return fulltext.search(db, query, readable_ids=lambda ids: set(ids))


def _ids(found) -> set[int]:
    return {b["comic_id"] for b in found["books"]}


def test_fold_keeps_one_character_for_one():
    text = "Łódź, żółw i ŁĄKA"
    assert fulltext.fold(text) == "Lódź, żólw i LĄKA" and len(fulltext.fold(text)) == len(text)


def test_queries_are_plain_text():
    assert fulltext.build_query("żółw łapał") == '"żólw"* "lapal"*'
    assert fulltext.build_query('"gęś patrzyła" ok') == '"gęś patrzyla" "ok"'
    assert fulltext.build_query('NEAR(a b) OR "x" -y *') == '"NEAR"* "a" "b" "OR" "x" "y"'
    assert fulltext.build_query("  ") is None


def test_epub_polish_search_snippets_and_chapters(libs):  # noqa: F811
    with session_scope() as db:
        book = _epub(db, libs, "Polska Opowieść", POLISH)
        db.commit()
        book_id = book.id
    ctx = _run()
    assert not ctx.failed
    for query in ("zolw", "ŻÓŁW", "żółw", "lapal", "łapał", "zdzblo", "lodz", "gesla jazn", '"zolw lapal"'):
        found = _hits(query)
        assert book_id in _ids(found), query
    entry = next(b for b in _hits("zolw")["books"] if b["comic_id"] == book_id)
    hit = entry["hits"][0]
    assert entry["kind"] == "epub" and hit["unit"] == 1 and hit["label"] == "Chapter 2"  # spine index, nav label
    assert hit["match"] == "Żółw"  # the original word, highlighted from the original text
    assert ["Żółw", True] in hit["snippet"] and any(not m for _t, m in hit["snippet"])
    # inflection: a word of 3+ letters is also the start of longer ones
    kot = next(b for b in _hits("kot")["books"] if b["comic_id"] == book_id)
    assert kot["hits"][0]["unit"] == 2
    assert book_id not in _ids(_hits("hipopotam"))
    assert book_id not in _ids(_hits('"lapal zolw"'))  # a phrase keeps its order


def test_pdf_pages_and_scans(libs):  # noqa: F811
    with session_scope() as db:
        lib = _lib(db, libs)
        text_pdf = bookfiles.make_text_pdf(Path(lib.path) / "Search Author" / "Pdf Book" / "Pdf Book.pdf",
                                           ["First page about ri-\nvers", "Second page about the mountain kingdom"])
        scan = Path(lib.path) / "Search Author" / "Scan Book" / "Scan Book.pdf"
        scan.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (400, 600), (200, 200, 200)).save(scan, "PDF")
        pdf_id = import_file(db, text_pdf).id
        scan_id = import_file(db, scan).id
        db.commit()
    _run()
    assert pdf_id in _ids(_hits("rivers"))  # a word broken at the end of a line
    hit = next(b for b in _hits("mountain kingdom")["books"] if b["comic_id"] == pdf_id)
    assert hit["kind"] == "pdf" and hit["hits"][0]["unit"] == 1  # the page (0-based; the reader opens page 2)
    conn = fulltext.connect()
    try:
        assert conn.execute("SELECT status FROM docs WHERE comic_id = ?", (scan_id,)).fetchone() == ("no_text",)
        assert conn.execute("SELECT COUNT(*) FROM chunk_text WHERE comic_id = ?", (scan_id,)).fetchone() == (0,)
    finally:
        conn.close()
    with session_scope() as db:
        todo, gone = fulltext.pending(db)
        assert scan_id not in {t.comic_id for t in todo}  # a scan is not read again on every pass


def test_incremental_on_change_and_trash(libs):  # noqa: F811
    with session_scope() as db:
        book = _epub(db, libs, "Changing Book", ["Pierwsza wersja o latarniach morskich."])
        db.commit()
        book_id, path = book.id, Path(book.path)
    _run()
    assert book_id in _ids(_hits("latarniach"))
    with session_scope() as db:
        assert book_id not in {t.comic_id for t in fulltext.pending(db)[0]}
    # replaced with another text (a replace or a new copy on disk): the stamp changes, it is read again
    bookfiles.make_epub(path, "Changing Book", ["Search Author"], texts=["Druga wersja o wielbłądach na pustyni."])
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
    with session_scope() as db:
        import_file(db, path)
        db.commit()
        assert book_id in {t.comic_id for t in fulltext.pending(db)[0]}
    _run()
    assert book_id in _ids(_hits("wielbładach")) and book_id not in _ids(_hits("latarniach"))
    # to the trash: out of the results at once (the API's readable_ids), its rows go with the next pass
    with session_scope() as db:
        db.get(Comic, book_id).trashed = True
        db.commit()
        assert book_id in fulltext.pending(db)[1]
    _run()
    assert book_id not in _ids(_hits("wielbładach"))
    with session_scope() as db:
        db.get(Comic, book_id).trashed = False
        db.commit()


def test_the_api_and_who_sees_what(libs):  # noqa: F811
    from app.main import app

    _user("search-reader", "search-pass-1")
    with session_scope() as db:
        seen = _epub(db, libs, "Visible Search Book", ["Opowieść o kaszalotach i ośmiornicach."])
        hidden_lib = _lib(db, libs, name="Hidden Books")
        hidden = _epub(db, libs, "Hidden Search Book", ["Też o kaszalotach."], lib_name="Hidden Books")
        db.commit()
        seen_id, hidden_id, hidden_lib_id = seen.id, hidden.id, hidden_lib.id
    _run()
    with session_scope() as db:
        db.get(Library, hidden_lib_id).enabled = False
        db.commit()
    try:
        with TestClient(app) as client:
            _signed_in(client, "search-reader", "search-pass-1")
            r = client.get("/api/fulltext", params={"q": "kaszalot"})
            assert r.status_code == 200
            books = {b["comic_id"]: b for b in r.json()["books"]}
            assert seen_id in books and hidden_id not in books  # a switched-off library: never shown
            assert books[seen_id]["book"]["id"] == seen_id and books[seen_id]["file_ext"] == ".epub"
            status = client.get("/api/fulltext/status").json()
            assert status["indexed"] >= 1 and status["enabled"] is True and status["size"] > 0
            assert client.post("/api/fulltext/index", headers=H).status_code == 403  # admins only
            assert client.get("/api/fulltext", params={"q": ""}).json()["books"] == []
    finally:
        with session_scope() as db:
            db.get(Library, hidden_lib_id).enabled = True
            db.commit()


def test_the_job_is_background_work_that_yields(libs, monkeypatch):  # noqa: F811
    assert "fulltext_index" in jobs.HANDLERS and "fulltext_index" in jobs.AUTO_RESUME
    assert "fulltext_index" not in jobs.FILE_CHANGING and jobs.lane_of("fulltext_index") == "main"
    assert jobs.tier_for("fulltext_index") == jobs.TIER_BACKGROUND and jobs.pausable("fulltext_index", 3)
    with session_scope() as db:
        a = _epub(db, libs, "Yield Book One", ["Jeden."]).id
        b = _epub(db, libs, "Yield Book Two", ["Dwa."]).id
        db.commit()
    ctx = jobs.JobContext(0, "fulltext_index")
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: True)
    with pytest.raises(jobs.JobYielded) as stepped:
        fulltext.run(ctx, {})
    assert {a, b} <= set(stepped.value.params[jobs.REST_IDS])


def test_the_setting_switches_automatic_indexing_off(libs, monkeypatch):  # noqa: F811
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **kw: queued.append(job_type) or 1)
    with session_scope() as db:
        _epub(db, libs, "Setting Book", ["Tekst."])
        settings_store.set_setting(db, "fulltext_index", False)
        db.commit()
    try:
        assert fulltext.queue_if_due() is None and not queued
        with session_scope() as db:
            settings_store.set_setting(db, "fulltext_index", True)
            db.commit()
        assert fulltext.queue_if_due() == 1 and queued == ["fulltext_index"]
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "fulltext_index", True)
            db.commit()


def test_hits_the_reader_may_not_see_do_not_use_up_the_search(libs, monkeypatch):  # noqa: F811
    """The hits looked at are limited: books of a library the reader was not given are left out before that limit, and
    the counts on the search page are of the reader's own books."""
    from app.main import app
    from app.models import LibraryGrant, User

    uid = _user("granted-reader", "granted-pass-1")
    with session_scope() as db:
        shared = _lib(db, libs, name="Shared Books")
        others = _lib(db, libs, name="Other Books")
        long_text = "Quillwort. " + "Filler words of a much longer chapter. " * 40
        mine = _epub(db, libs, "Granted Quill", [long_text], lib_name="Shared Books").id
        for n in range(4):  # better matches (short texts), so they come first
            _epub(db, libs, f"Other Quill {n}", ["Quillwort quillwort."], lib_name="Other Books")
        db.flush()
        db.get(User, uid).limited_libraries = True
        db.add(LibraryGrant(user_id=uid, library_id=shared.id))
        db.commit()
        other_ids = {c.id for c in db.scalars(select(Comic).where(Comic.library_id == others.id))}
    _run()
    monkeypatch.setattr(fulltext, "MAX_HITS", 3)
    assert _ids(_hits("quillwort")) <= other_ids and _hits("quillwort")["capped"]
    with TestClient(app) as client:
        _signed_in(client, "granted-reader", "granted-pass-1")
        found = client.get("/api/fulltext", params={"q": "quillwort"}).json()
        assert [b["comic_id"] for b in found["books"]] == [mine] and found["capped"] is False
        assert client.get("/api/fulltext/status").json()["indexed"] == 1


def test_readable_files_are_asked_about_in_parts(monkeypatch):
    conn = fulltext.connect()
    try:
        conn.executemany("INSERT INTO docs (comic_id, stamp, status) VALUES (?, 'x', 'ok')",
                         [(i,) for i in range(900001, 902001)])
        asked = []
        got = fulltext._readable(conn, lambda ids: asked.append(len(ids)) or {i for i in ids if i > 901990})
        assert [i for i in got if i > 900000] == list(range(901991, 902001)) and max(asked) <= 900
    finally:
        conn.rollback()
        conn.close()


@pytest.mark.parametrize("member", ["META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml"])
def test_an_oversized_package_member_is_not_read(tmp_path, monkeypatch, member):
    """A few kilobytes in the file can unpack to gigabytes: the declared size is checked first, as everywhere else."""
    from app.services import archive
    from app.services.books import BookError

    path = bookfiles.make_epub(tmp_path / "Plain.epub", "Plain", ["Ann Author"], texts=["Some text."])
    packed = tmp_path / "Packed.epub"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            out.writestr(info.filename, src.read(info) + (b"\n" * 200_000 if info.filename == member else b""))
    monkeypatch.setattr(archive, "MAX_XML_BYTES", 100_000)
    seen = []
    real = zipfile.ZipFile.read
    monkeypatch.setattr(zipfile.ZipFile, "read",
                        lambda self, name, *a: seen.append(getattr(name, "filename", name)) or real(self, name, *a))
    if member.endswith("nav.xhtml"):  # only the chapter names come from it
        assert "Some text." in fulltext.read_epub(packed)[0][2]
    else:
        with pytest.raises(BookError):
            fulltext.read_epub(packed)
    assert member not in seen


def test_a_book_whose_disk_is_away_is_read_when_it_is_back(libs):  # noqa: F811
    with session_scope() as db:
        epub = _epub(db, libs, "Away Epub", ["Rozdział o niebieskim termosie."])
        pdf = import_file(db, bookfiles.make_text_pdf(Path(_lib(db, libs).path) / "Search Author" / "Away Pdf"
                                                      / "Away Pdf.pdf", ["A chapter about the crimson teapot"]))
        db.commit()
        ids, paths, root = {epub.id, pdf.id}, {epub.path, pdf.path}, Path(epub.path).parents[2]
    unplugged = root.rename(root.with_name("Books unplugged"))
    ctx = Ctx()
    try:
        message = fulltext.run(ctx, {})
    finally:
        unplugged.rename(root)
    assert "not on the disk now, tried again later: " in message and "failed" not in message
    assert not ids & {f["id"] for f in getattr(ctx, "failed", [])}
    with session_scope() as db:
        for cid in ids:
            assert db.get(Comic, cid).read_stamp is None, "a file nobody read is not on Unreadable files"
        assert ids <= {t.comic_id for t in fulltext.pending(db)[0]}
    assert all(fulltext._away[p] for p in paths)
    _run()
    assert not paths & set(fulltext._away)
    assert epub.id in _ids(_hits("termosie")) and pdf.id in _ids(_hits("teapot"))


def test_a_disk_that_stays_away_is_not_a_job_every_few_minutes(libs, monkeypatch):  # noqa: F811
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **kw: queued.append(job_type))
    waiting = fulltext.Target(1, 1, "/shelf/Away Again.epub", ".epub", "1:1:/shelf/Away Again.epub")
    monkeypatch.setattr(fulltext, "pending", lambda db: ([waiting], []))
    monkeypatch.setattr(fulltext, "_old_rows", lambda: False)
    monkeypatch.setitem(fulltext._away, waiting.path, time.monotonic())
    fulltext.queue_if_due()
    assert queued == []
    monkeypatch.setitem(fulltext._away, waiting.path, time.monotonic() - fulltext.AWAY_PAUSE - 1)
    fulltext.queue_if_due()
    assert queued == ["fulltext_index"]


def test_books_noted_as_failed_while_their_disk_was_away_are_read_again(libs):  # noqa: F811
    from app import migrations
    from app.db import get_engine

    with session_scope() as db:
        away = _epub(db, libs, "Once Away", ["Opowieść o srebrnym kompasie."])
        broken = _epub(db, libs, "Really Broken", ["Nic."])
        noted = _epub(db, libs, "Once Noted", ["Opowieść o miedzianym czajniku."])
        for book, why in ((away, f"Cannot open EPUB: [Errno 2] No such file or directory: '{away.path}'"),
                          (broken, "Cannot open EPUB: File is not a zip file")):
            book.read_stamp, book.read_where, book.read_message = "1:1", "fulltext", why
        db.commit()
        away_id, broken_id, noted_id = away.id, broken.id, noted.id
        target = fulltext.candidates(db)[noted_id]
    fulltext.record_failure(target, FileNotFoundError(2, "No such file or directory", target.path))
    fulltext.reset_for_tests()  # the next start of the app
    with get_engine().begin() as conn:
        migrations._never_unreadable(conn)
    with session_scope() as db:
        assert db.get(Comic, away_id).read_message is None and db.get(Comic, away_id).read_where is None
        assert db.get(Comic, broken_id).read_stamp == "1:1"
        assert {away_id, noted_id} <= {t.comic_id for t in fulltext.pending(db)[0]}
        db.get(Comic, broken_id).trashed = True
        db.commit()


def _damage(how: str) -> None:
    path = fulltext.db_path()
    conn = fulltext.connect()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    raw = bytearray(path.read_bytes())
    if how == "header":
        raw[:200] = bytes(200)
    else:  # the first page, which lists the tables, is still good: the damage shows with the first row read
        raw[4096:] = b"\xa5" * (len(raw) - 4096)
    path.write_bytes(raw)


@pytest.mark.parametrize("how", ["header", "rows"])
@pytest.mark.parametrize("first", ["search", "status", "chars", "pending", "follow", "languages", "job"])
def test_a_damaged_index_is_emptied_and_filled_again(libs, how, first):  # noqa: F811
    from app.services.language_corrections import _Texts

    with session_scope() as db:
        book = _epub(db, libs, f"Damp Paper {how} {first}", ["Opowieść o zardzewiałym barometrze."])
        db.commit()
        cid, path = book.id, book.path
    _run()
    assert _ids(_hits("barometrze")) >= {cid}
    _damage(how)
    if first == "search":
        assert _hits("barometrze")["books"] == []
    elif first == "status":
        assert fulltext.status()["indexed"] == 0
    elif first == "chars":
        assert fulltext.chars_of([cid]) == {}
    elif first == "pending":
        with session_scope() as db:
            assert cid in {t.comic_id for t in fulltext.pending(db)[0]}
    elif first == "follow":
        assert fulltext.follow_moves([(cid, path, path + ".new")]) == 0
    elif first == "languages":
        assert _Texts({}).books == {}
    _run()
    assert _ids(_hits("barometrze")) >= {cid} and fulltext.chars_of([cid])[cid] > 0
    assert not [p.name for p in fulltext.db_path().parent.glob("fulltext.db*")
                if p.name not in ("fulltext.db", "fulltext.db-wal", "fulltext.db-shm")]


def test_only_damage_empties_the_index_and_only_once(libs, monkeypatch):  # noqa: F811
    import sqlite3

    with session_scope() as db:
        cid = _epub(db, libs, "Dry Paper", ["Opowieść o suchym higrometrze."]).id
        db.commit()
    _run()

    @fulltext.renews
    def busy():
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError):
        busy()
    assert _ids(_hits("higrometrze")) >= {cid}
    damage = sqlite3.DatabaseError("malformed")
    damage.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
    fulltext._renew(fulltext._renewed - 1, damage)  # another thread emptied it since: what was read again stays
    assert _ids(_hits("higrometrze")) >= {cid}
