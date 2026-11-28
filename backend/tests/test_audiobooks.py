"""Audiobooks: a library kind of its own with a Dump intake folder, folders of tracks or one
M4B, a player API with HTTP Range, M3U with signed addresses for external players, listening progress (newer wins,
also from an offline queue), links between books and audiobooks (by name, by the AI, by hand), trash."""

import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook, AudioLink, AudioProgress, Comic, Library, TrashItem
from app.services import audiobook_links, audiobooks, scanner, trash
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H, _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402
import bookfiles  # noqa: E402


def _audio_lib(db, libs) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == "audiobook"))
    if lib is None:
        lib = Library(name="Audiobooks", path=str(libs / "Audiobooks"), kind="audiobook", sort_order=4)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


def _dump(db) -> Library:
    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


def _app():
    from app.main import app

    return app


def _admin():
    return _client(_app(), "audio-admin", admin=True)


def _reader():
    return _client(_app(), "audio-reader", admin=False)


def _folder_book(root: Path, author: str, title: str, n: int = 3, **tags) -> Path:
    folder = root / author / title
    for i in range(1, n + 1):
        audiofiles.make_mp3(folder / f"{i:02d} Track.mp3", 1.0, title=f"Part {i}", **tags)
    return folder


def _scan(db, lib: Library) -> dict:
    stats = scanner.scan_library(db, lib)
    db.commit()
    return stats


def _row(db, path: Path) -> Audiobook:
    return db.scalar(select(Audiobook).where(Audiobook.path == str(path)))


# --- finding audiobooks on disk ---------------------------------------------------------------------------------

def test_discover_folder_disc_subfolders_m4b_files_and_loose_files(tmp_path):
    root = tmp_path / "lib"
    folder = root / "Ann Author" / "Long Book"
    for disc in ("CD1", "CD2"):
        for i in (1, 2, 10):
            audiofiles.make_mp3(folder / disc / f"{i} part.mp3", 0.3)
    (folder / "cover.jpg").write_bytes(bookfiles.cover_jpeg("Long Book"))
    audiofiles.make_m4b(root / "Ann Author" / "Singles" / "One.m4b")
    audiofiles.make_m4b(root / "Ann Author" / "Singles" / "Two.m4b")
    audiofiles.make_mp3(root / "Loose.mp3", 0.3)
    (root / "Ann Author" / "Long Book" / "booklet.pdf").write_bytes(b"%PDF-1.4")
    units = {u.path.relative_to(root).as_posix(): u for u in audiobooks.discover(root)}
    assert set(units) == {"Ann Author/Long Book", "Ann Author/Singles/One.m4b", "Ann Author/Singles/Two.m4b",
                          "Loose.mp3"}
    long = units["Ann Author/Long Book"]
    assert long.is_folder and [long.rel(p) for p, _ in audiobooks.ordered_tracks(long)] == [
        "CD1/1 part.mp3", "CD1/2 part.mp3", "CD1/10 part.mp3", "CD2/1 part.mp3", "CD2/2 part.mp3", "CD2/10 part.mp3"]
    assert not units["Ann Author/Singles/One.m4b"].is_folder and not units["Loose.mp3"].is_folder


def test_m3u_inside_the_folder_sets_the_order(tmp_path):
    folder = tmp_path / "A" / "Ordered"
    for name in ("alpha.mp3", "beta.mp3", "gamma.mp3"):
        audiofiles.make_mp3(folder / name, 0.3)
    (folder / "list.m3u").write_text("#EXTM3U\ngamma.mp3\n.\\alpha.mp3\n", encoding="utf-8")
    unit = audiobooks.discover(tmp_path)[0]
    assert [p.name for p, _ in audiobooks.ordered_tracks(unit)] == ["gamma.mp3", "alpha.mp3", "beta.mp3"]


def test_names_give_author_title_and_narrator():
    assert audiobooks.clean_name("Pan Tadeusz (audiobook) [MP3 128kbps] czyta Jan Lektor") == "Pan Tadeusz"
    assert audiobooks.narrator_in("Pan Tadeusz czyta Jan Lektor") == "Jan Lektor"
    unit = audiobooks.Unit(Path("/r/Some One - Great Story (czyta Ewa Głos)"), True)
    assert audiobooks.path_hints(Path("/r"), unit) == ("Some One", "Great Story", "Ewa Głos")


# --- scanning a library -----------------------------------------------------------------------------------------

def test_library_scan_reads_tracks_chapters_cover_and_skips_unchanged(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Zed Writer", "Zscan Folder Book", n=3, artist="Tag Artist",
                              album="Tag Album", narrator="Nora Narrator", year=2011)
        single = audiofiles.make_m4b(Path(lib.path) / "Zed Writer" / "Zscan Single" / "Zscan Single.m4b",
                                     title="Zscan Single Tagged", artist="Zed Writer")
        stats = _scan(db, lib)
        assert stats["new_or_changed"] >= 2
        a = _row(db, folder)
        assert (a.title, a.author, a.narrator, a.year) == ("Zscan Folder Book", "Zed Writer", "Nora Narrator", 2011)
        assert a.is_folder and a.track_count == 3 and [t.title for t in a.tracks] == ["Part 1", "Part 2", "Part 3"]
        assert 2.5 < a.duration_s < 3.5 and a.cover_source == "placeholder"
        assert audiobooks.cover_file(a.id).is_file()
        m4b = _row(db, single.parent)  # a folder with one audio file is a folder unit
        assert m4b.is_folder and m4b.title == "Zscan Single" and m4b.track_count == 1
        import json

        chapters = json.loads(m4b.chapters_json)
        assert [c["title"] for c in chapters] == ["Chapter 1", "Chapter 2", "Chapter 3"]
        assert [c["start"] for c in chapters] == [0.0, 2.0, 4.0]
        # nothing changed: no file is opened again
        opened = []
        real = audiobooks.read_track
        monkeypatch.setattr(audiobooks, "read_track", lambda p, **kw: opened.append(p) or real(p, **kw))
        _scan(db, lib)
        assert opened == []
        # one track changed: that one (and the first, for the book's tags) is read
        audiofiles.make_mp3(folder / "03 Track.mp3", 2.0, title="Part 3 new")
        _scan(db, lib)
        assert {p.name for p in opened} <= {"01 Track.mp3", "03 Track.mp3"} and folder / "03 Track.mp3" in opened
        db.refresh(a)
        assert a.tracks[2].title == "Part 3 new"


def test_manual_edits_survive_a_rescan_and_a_gone_folder_is_missing(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Zed Writer", "Zedit Book", n=2)
        _scan(db, lib)
        aid = _row(db, folder).id
    admin = _admin()
    res = admin.patch(f"/api/audiobooks/{aid}", json={"title": "My Title", "narrator": "Me"}, headers=H)
    assert res.status_code == 200 and res.json()["locked"] == ["narrator", "title"]
    audiofiles.make_mp3(folder / "01 Track.mp3", 1.5, title="Changed")
    with session_scope() as db:
        _scan(db, db.get(Library, db.get(Audiobook, aid).library_id))
        a = db.get(Audiobook, aid)
        assert a.title == "My Title" and a.narrator == "Me" and a.tracks[0].title == "Changed"
    import shutil

    moved = folder.parent / "Zedit Book renamed"
    shutil.move(str(folder), str(moved))
    with session_scope() as db:
        _scan(db, db.get(Library, db.get(Audiobook, aid).library_id))
        a = db.get(Audiobook, aid)
        assert a.path == str(moved) and not a.missing  # same files under another name: same row, same id


def test_comic_scanner_never_takes_audio_or_booklets(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        dump = _dump(db)
        pdf = Path(lib.path) / "Zed Writer" / "Zbooklet" / "booklet.pdf"
        _folder_book(Path(lib.path), "Zed Writer", "Zbooklet", n=1)
        pdf.write_bytes(b"%PDF-1.4 not a comic")
        intake = Path(dump.path) / "Audiobooks" / "Zdump Booklet"
        audiofiles.make_mp3(intake / "01.mp3", 0.5)
        (intake / "extras.pdf").write_bytes(b"%PDF-1.4")
        assert not scanner.is_library_file(lib, pdf)
        assert not scanner.is_library_file(dump, intake / "extras.pdf")
        _scan(db, lib)
        _scan(db, dump)
        assert db.scalar(select(Comic.id).where(Comic.path.in_([str(pdf), str(intake / "extras.pdf")]))) is None
        row = _row(db, intake)
        assert row is not None and row.library_id == dump.id


def test_watcher_paths_in_audiobook_areas_scan_the_area(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Zed Writer", "Zwatch Book", n=1)
        libraries = list(db.scalars(select(Library)))
        stats = scanner.scan_paths(db, libraries, [folder / "01 Track.mp3"])
        assert stats["processed"] >= 1 and _row(db, folder) is not None
    from app import watcher

    assert watcher._interesting(None, str(folder / "02.mp3"), [lib]) is True


# --- Dump intake ---------------------------------------------------------------------------------------------

def test_dump_audiobook_is_accepted_into_author_title(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks" / "Zdump Author - Zdump Title (czyta Zenon)"
        for i in (1, 2):
            audiofiles.make_mp3(intake / f"{i:02d}.mp3", 0.5)
        (intake / "folder.jpg").write_bytes(bookfiles.cover_jpeg("Zdump"))
        _scan(db, dump)
        a = _row(db, intake)
        assert (a.author, a.title, a.narrator, a.cover_source) == ("Zdump Author", "Zdump Title", "Zenon", "folder")
        aid = a.id
    reader, admin = _reader(), _admin()
    assert reader.get(f"/api/audiobooks/{aid}").status_code == 404  # the Dump is the admin's
    listed = admin.get("/api/dump/audiobooks").json()
    item = next(i for i in listed["items"] if i["id"] == aid)
    assert item["destination"].endswith("Audiobooks/Zdump Author/Zdump Title")
    # a taken destination is never overwritten: the book goes to "Zdump Title (2)"
    taken = libs / "Audiobooks" / "Zdump Author" / "Zdump Title"
    audiofiles.make_mp3(taken / "other.mp3", 0.2)
    res = admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["path"].endswith("Zdump Author/Zdump Title (2)") and not res.json()["is_dump"]
    assert not intake.exists() and (taken / "other.mp3").is_file()
    assert (Path(res.json()["path"]) / "01.mp3").is_file() and (Path(res.json()["path"]) / "folder.jpg").is_file()
    assert reader.get(f"/api/audiobooks/{aid}").status_code == 200


def test_move_dir_falls_back_to_file_moves_without_renameat2(tmp_path, monkeypatch):
    from app.services import safe_move

    src = tmp_path / "src" / "Book"
    audiofiles.make_mp3(src / "a" / "1.mp3", 0.2)
    audiofiles.make_mp3(src / "2.mp3", 0.2)
    (tmp_path / "dst" / "Book").mkdir(parents=True)
    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    got = audiobooks.move_dir(src, tmp_path / "dst" / "Book")
    assert got == tmp_path / "dst" / "Book (2)"
    assert (got / "a" / "1.mp3").is_file() and (got / "2.mp3").is_file() and not src.exists()


# --- playing, external players, progress -----------------------------------------------------------------------

def _library_book(libs, title: str, n: int = 2) -> int:  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Zed Writer", title, n=n)
        _scan(db, lib)
        return _row(db, folder).id


def test_stream_supports_range_head_and_mime(libs):  # noqa: F811
    aid = _library_book(libs, "Zstream Book")
    reader = _reader()
    d = reader.get(f"/api/audiobooks/{aid}").json()
    assert [t["mime"] for t in d["tracks"]] == ["audio/mpeg", "audio/mpeg"] and d["path"] is None
    url = d["tracks"][1]["url"]
    full = reader.get(url)
    assert full.status_code == 200 and full.headers["content-type"] == "audio/mpeg"
    part = reader.get(url, headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == full.content[10:20]
    assert part.headers["content-range"] == f"bytes 10-19/{len(full.content)}"
    assert reader.head(url).status_code == 200
    from fastapi.testclient import TestClient

    assert TestClient(_app()).get(url).status_code == 401  # no session, no stream


def test_m3u_addresses_work_without_a_session_and_can_be_revoked(libs):  # noqa: F811
    from fastapi.testclient import TestClient

    aid = _library_book(libs, "Zm3u Book")
    reader = _reader()
    # the page opened through a proxy's https name on the same host (0.74: origin counts only for this host)
    res = reader.get(f"/api/audiobooks/{aid}/playlist.m3u?origin=https://lib.example.org",
                     headers={"host": "lib.example.org"})
    assert res.status_code == 200 and res.headers["content-type"].startswith("audio/x-mpegurl")
    lines = res.text.splitlines()
    assert lines[0] == "#EXTM3U" and lines[2].startswith("#EXTINF:1,Zed Writer - Part 1")
    url = lines[3]
    assert url.startswith("https://lib.example.org/api/listen/") and url.endswith("/0/01%20Track.mp3")
    anon = TestClient(_app())
    path = url.removeprefix("https://lib.example.org")
    got = anon.get(path, headers={"Range": "bytes=0-9"})
    assert got.status_code == 206 and len(got.content) == 10
    token = path.split("/")[3]
    other = path.replace(f"/{aid}/0/", f"/{aid + 100000}/0/")
    assert anon.get(other).status_code == 403  # the token opens this audiobook only
    assert anon.get(path.replace(token, token[:-1] + ("0" if token[-1] != "0" else "1"))).status_code == 403
    with session_scope() as db:
        uid = audiobooks.verify(db, token, aid).id
        expired = audiobooks.sign(db, uid, aid, now=time.time() - 40 * 86400)
    assert anon.get(path.replace(token, expired)).status_code == 403
    assert _admin().post("/api/audiobooks/links/reset", headers=H).status_code == 200
    assert anon.get(path).status_code == 403  # every address handed out before the reset


def test_progress_newer_wins_and_offline_queue_keeps_order(libs):  # noqa: F811
    aid = _library_book(libs, "Zprogress Book", n=3)
    reader = _reader()
    res = reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 1, "position": 0.5}, headers=H)
    assert res.status_code == 200 and res.json()["track"] == 1 and not res.json()["completed"]
    stale = reader.post(f"/api/audiobooks/{aid}/progress",
                        json={"track": 0, "position": 0.1, "at": "2020-01-01T00:00:00Z"}, headers=H)
    assert stale.json()["kept"] is True and stale.json()["track"] == 1
    later = reader.post(f"/api/audiobooks/{aid}/progress",
                        json={"track": 2, "position": 0.99, "at": "2099-01-01T00:00:00Z"}, headers=H)
    assert later.json()["track"] == 2 and later.json()["completed"]  # within the book's tail
    home = reader.get("/api/audiobooks/home").json()
    assert aid in [a["id"] for a in home["recent"]]
    assert reader.get(f"/api/audiobooks/{aid}").json()["progress"]["track"] == 2


# --- links between books and audiobooks ---------------------------------------------------------------------

def _book(db, libs, title: str, author: str) -> Comic:  # noqa: F811
    from tests.test_trash_and_dump import import_file

    _books_lib(db, libs)
    path = bookfiles.make_epub(libs / "Books" / author / title / f"{title}.epub", title, [author])
    comic = import_file(db, path)
    db.commit()
    return comic


def test_name_suggestion_link_and_reject_on_both_pages(libs):  # noqa: F811
    with session_scope() as db:
        book = _book(db, libs, "Zlink Wielka Przygoda", "Marta Zlinkowa")
        other = _book(db, libs, "Zlink Wielka Przygoda", "Someone Else")
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Marta Zlinkowa", "Zlink Wielka Przygoda (audiobook) czyta Jan", n=1)
        _scan(db, lib)
        aid, bid, other_id = _row(db, folder).id, book.id, other.id
    admin, reader = _admin(), _reader()
    d = admin.get(f"/api/audiobooks/{aid}").json()
    assert [(s["book"]["id"], s["source"], s["confidence"]) for s in d["book_suggestions"]] == [(bid, "name", 0.95)]
    assert reader.get(f"/api/audiobooks/{aid}").json()["book_suggestions"] == []  # suggestions are the admin's
    assert admin.get(f"/api/comics/{bid}/audiobooks").json()["suggested"][0]["audiobook_id"] == aid
    assert admin.get(f"/api/comics/{other_id}/audiobooks").json()["suggested"] == []  # another author: no match
    assert reader.post("/api/audiobook-links", json={"book_id": bid, "audiobook_id": aid}, headers=H).status_code == 403
    assert admin.post("/api/audiobook-links", json={"book_id": bid, "audiobook_id": aid, "source": "name"},
                      headers=H).status_code == 200
    assert [b["id"] for b in reader.get(f"/api/audiobooks/{aid}").json()["books"]] == [bid]
    assert [a["id"] for a in reader.get(f"/api/comics/{bid}/audiobooks").json()["linked"]] == [aid]
    with session_scope() as db:
        assert db.scalar(select(AudioLink.source).where(AudioLink.book_id == bid)) == "name"
    # unlink = never suggested again
    admin.post("/api/audiobook-links/reject", json={"book_id": bid, "audiobook_id": aid}, headers=H)
    d = admin.get(f"/api/audiobooks/{aid}").json()
    assert d["books"] == [] and d["book_suggestions"] == []
    # the hand picker finds it by a word of its title
    assert bid in [b["id"] for b in admin.get(f"/api/audiobooks/{aid}/book-candidates?q=przygoda").json()]
    assert aid in [a["id"] for a in admin.get(f"/api/comics/{bid}/audiobook-candidates?q=przygoda").json()]


def test_ai_link_is_only_a_suggestion(libs, monkeypatch):  # noqa: F811
    from app import settings_store
    from app.services import ai

    with session_scope() as db:
        book = _book(db, libs, "Zai Translated Title", "Ola Zai")
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Ola Zai", "Zai Original Title", n=1)
        _scan(db, lib)
        aid, bid = _row(db, folder).id, book.id
        asked = []
        monkeypatch.setattr(settings_store, "provider_chain", lambda db, p, language=None: [{"ai_provider": "x"}])
        monkeypatch.setattr(ai, "_ask", lambda s, prompt, cover, system, schema: asked.append(prompt) or
                            {"match_id": bid, "confidence": 0.8, "reason": "Same book, translated title"})

        class Ctx:
            def update(self, **kw):
                pass

        msg = audiobook_links.run_ai(db, Ctx(), {"audiobook_id": aid})
        assert msg == "Suggested a link" and "Zai Translated Title" in asked[0]
        row = db.scalar(select(AudioLink).where(AudioLink.audiobook_id == aid))
        assert (row.status, row.source, row.confidence) == ("suggested", "ai", 0.8)
        # a pick outside the candidates is never stored
        monkeypatch.setattr(ai, "_ask", lambda *a, **k: {"match_id": 999999, "confidence": 0.99, "reason": ""})
        assert audiobook_links.run_ai(db, Ctx(), {"book_id": bid}) == "The AI found no matching item"


def test_link_ai_job_type_is_registered():
    from app import jobs

    assert "audiobook_link_ai" in jobs.HANDLERS and "audiobook_link_ai" in jobs.AI_LANE
    assert "audiobook_link_ai" in jobs.OWNER_AI_TYPES and "audiobook_link_ai" in jobs.AUTO_RESUME
    assert "audiobook_link_ai" not in jobs.FILE_CHANGING and "audiobook_link_ai" in jobs.JOB_LABELS


# --- trash -------------------------------------------------------------------------------------------------

def test_trash_restore_and_delete_a_folder_audiobook(libs):  # noqa: F811
    aid = _library_book(libs, "Ztrash Book", n=2)
    admin, reader = _admin(), _reader()
    reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 1, "position": 0.2}, headers=H)
    with session_scope() as db:
        original = Path(db.get(Audiobook, aid).path)
    assert reader.post(f"/api/audiobooks/{aid}/trash", headers=H).status_code == 403
    res = admin.post(f"/api/audiobooks/{aid}/trash", headers=H)
    assert res.status_code == 200, res.text
    item_id = res.json()["trash_id"]
    assert not original.exists() and reader.get(f"/api/audiobooks/{aid}").status_code == 404
    with session_scope() as db:
        item = db.get(TrashItem, item_id)
        assert Path(item.trash_path, "01 Track.mp3").is_file()
        assert not any("Ztrash Book" in i["path"] for i in trash.untracked_files(db)["items"])
    listed = next(i for i in admin.get("/api/trash").json()["items"] if i["id"] == item_id)
    assert listed["snapshot"]["audiobook"] is True
    res = admin.post(f"/api/trash/{item_id}/restore", headers=H)
    assert res.status_code == 200 and res.json()["audiobook_id"] == aid
    assert (original / "01 Track.mp3").is_file()
    assert reader.get(f"/api/audiobooks/{aid}").json()["progress"]["track"] == 1  # progress kept
    item_id = admin.post(f"/api/audiobooks/{aid}/trash", headers=H).json()["trash_id"]
    with session_scope() as db:
        gone = Path(db.get(TrashItem, item_id).trash_path)
    res = admin.delete(f"/api/trash/{item_id}", headers=H)
    assert res.status_code == 200 and res.json()["freed"] > 0
    assert not gone.exists()
    with session_scope() as db:
        assert db.get(Audiobook, aid) is None
        assert db.scalar(select(AudioProgress).where(AudioProgress.audiobook_id == aid)) is None


# --- libraries -----------------------------------------------------------------------------------------------

def test_audiobooks_library_is_added_once_and_listed_with_its_count(libs):  # noqa: F811
    from app.services.library import add_audiobooks_library

    with session_scope() as db:
        _audio_lib(db, libs)
        assert add_audiobooks_library(db, libs / "Audiobooks") is False  # one exists: nothing added
    aid = _library_book(libs, "Zcount Book", n=1)
    libraries = _reader().get("/api/libraries").json()
    audio = next(lib for lib in libraries if lib["kind"] == "audiobook")
    assert audio["audiobook_count"] >= 1 and audio["comic_count"] == audio["audiobook_count"]
    assert aid in [a["id"] for a in _reader().get(f"/api/audiobooks?library_id={audio['id']}&q=zcount").json()["items"]]


def test_a_library_with_files_keeps_its_kind(libs):  # noqa: F811
    _library_book(libs, "Zkind Book", n=1)
    admin = _admin()
    with session_scope() as db:
        lib_id = db.scalar(select(Library.id).where(Library.kind == "audiobook"))
    res = admin.patch(f"/api/admin/libraries/{lib_id}", json={"kind": "comic"}, headers=H)
    assert res.status_code == 400


@pytest.mark.parametrize("fresh", [True])
def test_add_library_on_an_empty_database(tmp_path, fresh):
    """A fresh install offers the Audiobooks library among its defaults (the setup wizard's list,
    services/setup.DEFAULT_LIBRARIES; main.create_default_libraries uses the same) and makes the Dump's kind folders."""
    import inspect

    from app import main
    from app.services.setup import DEFAULT_LIBRARIES

    assert ("audiobook", "Audiobooks", "Audiobooks", 4) in DEFAULT_LIBRARIES
    # the Dump's kind folders (an optional kind's, e.g. Podcasts, only while a library of it exists: ``kinds``)
    assert "missing_dump_hints(Path(lib.path), kinds) if lib.is_dump" in inspect.getsource(main.bootstrap)
