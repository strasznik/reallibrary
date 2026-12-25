"""Training videos: video courses as a library kind of their own with a Dump intake folder;
course / chapter / lesson / attachment recognition, lengths from container headers, a player API with HTTP Range,
subtitles as WebVTT, M3U with signed addresses, per-lesson progress, attachments (signed folder address, sandboxed
HTML, ZIP lists, uploads by drag and drop, trash, moves between chapters), Dump accept, trash, links to books."""

import json
import sys
import time
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, TrashItem, VideoCourse, VideoLink, VideoProgress
from app.services import audiobooks, scanner, trash, video_links, videos
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H, _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402
import videofiles  # noqa: E402


def _video_lib(db, libs) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == "video"))
    if lib is None:
        lib = Library(name="Videos", path=str(libs / "Videos"), kind="video", sort_order=5)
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
    return _client(_app(), "video-admin", admin=True)


def _reader():
    return _client(_app(), "video-reader", admin=False)


def _scan(db, lib: Library) -> dict:
    stats = scanner.scan_library(db, lib)
    db.commit()
    return stats


def _row(db, path: Path) -> VideoCourse:
    return db.scalar(select(VideoCourse).where(VideoCourse.path == str(path)))


def _course(root: Path, author: str, title: str) -> Path:
    """Two chapters with two lessons each (one with subtitles), course and chapter attachments, a cover."""
    course = root / author / title
    for ch in ("01 - Introduction", "02 - Deep Dive"):
        for n in (1, 2, 10):
            videofiles.make_video(course / ch / f"{n} Lesson {n}.mp4")
    (course / "01 - Introduction" / "1 Lesson 1.srt").write_text(videofiles.srt(), encoding="utf-8")
    (course / "01 - Introduction" / "1 Lesson 1.pl.srt").write_text(videofiles.srt(("Cześć", "Dwa")), encoding="utf-8")
    (course / "02 - Deep Dive" / "notes.pdf").write_bytes(b"%PDF-1.4 chapter notes")
    (course / "Attachments").mkdir(parents=True, exist_ok=True)
    (course / "Attachments" / "slides.pdf").write_bytes(b"%PDF-1.4 slides")
    (course / "Attachments" / "page.html").write_text("<html><head><title>Course page</title><script>"
                                                      "document.title='SCRIPT RAN'</script></head><body><img "
                                                      "src='pic.png'>Hi</body></html>", encoding="utf-8")
    (course / "Attachments" / "pic.png").write_bytes(bookfiles.cover_jpeg("pic"))
    (course / "Attachments" / "readme.txt").write_text("Read me", encoding="utf-8")
    (course / "Attachments" / "page.mhtml").write_text("MIME-Version: 1.0\r\n\r\nx", encoding="utf-8")
    (course / "Attachments" / "manual.docx").write_bytes(b"PK\x03\x04 not really a docx")
    with zipfile.ZipFile(course / "Attachments" / "code.zip", "w") as zf:
        zf.writestr("src/main.py", "print('hello')\n")
        zf.writestr("README.md", "# Code\n")
    (course / "cover.jpg").write_bytes(bookfiles.cover_jpeg(title))
    return course


# --- recognising courses ------------------------------------------------------------------------------------

def test_discover_chapters_lessons_subtitles_attachments_and_loose_videos(tmp_path):
    root = tmp_path / "Videos"
    course = _course(root, "Ann Trainer", "Docker Basics")
    videofiles.make_video(root / "Loose Talk.webm")
    (root / "Loose Talk.vtt").write_text("WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n", encoding="utf-8")
    flat = root / "Ann Trainer" / "Flat Course"  # lessons directly in the course folder: one implicit chapter
    for n in (2, 1):
        videofiles.make_video(flat / f"Part {n}.mkv")
    (flat / "Resources").mkdir()
    (flat / "Resources" / "bonus.mp4").write_bytes(b"not a lesson")  # a video in an attachments folder: attachment
    found = {c.path.relative_to(root).as_posix(): c for c in videos.discover(root)}
    assert set(found) == {"Ann Trainer/Docker Basics", "Ann Trainer/Flat Course", "Loose Talk.webm"}
    c = found["Ann Trainer/Docker Basics"]
    assert c.is_folder and [ch["title"] for ch in c.chapters] == ["01 - Introduction", "02 - Deep Dive"]
    assert [c.rel(x.path) for x in c.lessons] == [
        "01 - Introduction/1 Lesson 1.mp4", "01 - Introduction/2 Lesson 2.mp4", "01 - Introduction/10 Lesson 10.mp4",
        "02 - Deep Dive/1 Lesson 1.mp4", "02 - Deep Dive/2 Lesson 2.mp4", "02 - Deep Dive/10 Lesson 10.mp4"]
    assert [lang for _p, lang in c.lessons[0].subtitles] == ["", "pl"]
    atts = {c.rel(p): ch for p, _st, ch in c.attachments}
    assert atts["02 - Deep Dive/notes.pdf"] == 1 and atts["Attachments/slides.pdf"] is None
    assert "cover.jpg" not in atts and not any(k.endswith(".srt") for k in atts)
    assert c.cover is not None and c.cover[0] == course / "cover.jpg"
    f = found["Ann Trainer/Flat Course"]
    assert [x.path.name for x in f.lessons] == ["Part 1.mkv", "Part 2.mkv"] and f.chapters == [{"title": "", "folder": ""}]
    assert [f.rel(p) for p, _s, _c in f.attachments] == ["Resources/bonus.mp4"]
    loose = found["Loose Talk.webm"]
    assert not loose.is_folder and [lang for _p, lang in loose.lessons[0].subtitles] == [""]


def test_author_folder_of_courses_numbered_chapters_and_stray_videos(tmp_path):
    root = tmp_path / "Videos"
    for name in ("Kubernetes Course", "Terraform Course"):  # Videos/<Author>/<Course>/lesson: two courses
        videofiles.make_video(root / "Some Platform" / name / "intro.mp4")
    for ch in ("1. Setup", "2. Basics"):  # Videos/<Course>/<numbered chapter>: one course without an author folder
        videofiles.make_video(root / "Numbered Course" / ch / "a.mp4")
    videofiles.make_video(root / "Mixed" / "stray.mp4")  # next to a course of chapters: a course of its own
    for ch in ("Section 1", "Section 2"):
        videofiles.make_video(root / "Mixed" / "Inner" / "Deep" / ch / "x.mp4")
    found = {c.path.relative_to(root).as_posix() for c in videos.discover(root)}
    assert found == {"Some Platform/Kubernetes Course", "Some Platform/Terraform Course", "Numbered Course",
                     "Mixed/stray.mp4", "Mixed/Inner/Deep"}


def test_lengths_from_container_headers_never_the_whole_file(tmp_path):
    for ext in (".mp4", ".webm", ".mkv", ".m4v", ".mov"):
        p = videofiles.make_video(tmp_path / f"a{ext}")
        assert abs(videos.media_duration(p) - 30.0) < 0.6, ext
    late = tmp_path / "late.mp4"  # not "fast start": moov after a big mdat, found by seeking
    late.write_bytes(videofiles.mp4_boxes(754.5, moov_last=True, mdat_bytes=200_000))
    assert videos.media_duration(late) == pytest.approx(754.5)
    v1 = tmp_path / "v1.mov"
    v1.write_bytes(videofiles.mp4_boxes(3600.25, version=1, timescale=600))
    assert videos.media_duration(v1) == pytest.approx(3600.25, abs=0.01)
    avi = videofiles.make_video(tmp_path / "old.avi")
    assert videos.media_duration(avi) == pytest.approx(12.0)
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"\x00\x00\x00\x01garbage" * 10)
    assert videos.media_duration(junk) == 0.0
    (tmp_path / "empty.mkv").write_bytes(b"")
    assert videos.media_duration(tmp_path / "empty.mkv") == 0.0


def test_srt_becomes_webvtt():
    vtt = videos.to_vtt(videofiles.srt().encode("cp1250"), ".srt")
    assert vtt.startswith("WEBVTT\n\n") and "00:00:01.000 --> 00:00:04.000" in vtt and "\r" not in vtt
    assert videos.to_vtt(b"00:01.000 --> 00:02.000\nx\n", ".vtt").startswith("WEBVTT")


# --- scanning a library -------------------------------------------------------------------------------------

def test_library_scan_reads_courses_keeps_typed_fields_and_skips_unchanged(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = _course(Path(lib.path), "Zscan Trainer", "Zscan Course")
        stats = _scan(db, lib)
        assert stats["new_or_changed"] >= 1
        row = _row(db, course)
        assert row.title == "Zscan Course" and row.author == "Zscan Trainer" and row.lesson_count == 6
        assert row.duration_s == pytest.approx(180.0, abs=3) and row.cover_source == "folder"
        assert len(json.loads(row.attachments_json)) == 8 and videos.cover_file(row.id).exists()
        row.title, row.description = "Typed Title", "Typed text"
        videos.lock(row, ["title", "description"])
        db.commit()
        opened = []
        monkeypatch.setattr(videos, "media_duration", lambda p: opened.append(p) or 1.0)
        _scan(db, lib)
        assert opened == []  # nothing changed: no file opened
        (course / "02 - Deep Dive" / "extra.txt").write_text("new", encoding="utf-8")
        _scan(db, lib)
        db.refresh(row)
        assert opened == []  # an attachment changed: lessons whose size and date match are not opened again
        assert row.title == "Typed Title" and row.description == "Typed text"
        assert any(a["rel_path"] == "02 - Deep Dive/extra.txt" for a in json.loads(row.attachments_json))


def test_empty_mount_marks_nothing_missing(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Zmount Videos", path=str(tmp_path / "mnt"), kind="video", sort_order=50)
        db.add(lib)
        db.flush()
        for i in range(5):
            videofiles.make_video(tmp_path / "mnt" / "T" / f"Mount Course {i}" / "a.mp4")
        _scan(db, lib)
        ids = [c.id for c in db.scalars(select(VideoCourse).where(VideoCourse.library_id == lib.id))]
        assert len(ids) == 5
        import shutil

        shutil.rmtree(tmp_path / "mnt" / "T")
        stats = videos.scan_library(db, lib)
        assert stats.get("skipped") and not any(db.get(VideoCourse, i).missing for i in ids)
        db.delete(lib)
        db.commit()


# --- the Dump -------------------------------------------------------------------------------------------------

def test_dump_videos_never_become_comics_and_accept_moves_the_course(libs):  # noqa: F811
    with session_scope() as db:
        _video_lib(db, libs)
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zdump Course"
        for ch in ("01 Start", "02 More"):
            videofiles.make_video(src / ch / "lesson.mp4")
        (src / "Attachments").mkdir(parents=True)
        (src / "Attachments" / "book.pdf").write_bytes(b"%PDF-1.4")
        with zipfile.ZipFile(src / "Attachments" / "pack.zip", "w") as zf:
            zf.writestr("Pack 001.cbz", b"x")
        _scan(db, dump)
        assert db.scalar(select(Comic).where(Comic.path.like(f"{src}%"))) is None  # never a Dump comic
        row = _row(db, src)
        assert row is not None and row.library_id == dump.id
        cid = row.id
    admin = _admin()
    listed = admin.get("/api/dump/videos").json()
    item = next(i for i in listed["items"] if i["id"] == cid)
    assert item["attachment_count"] == 2 and item["destination"].endswith("/Unknown Author/Zdump Course")
    assert admin.patch(f"/api/videos/{cid}", json={"author": "Zdump Teacher", "title": "Zdump: Final"},
                       headers=H).status_code == 200
    res = admin.post(f"/api/dump/videos/{cid}/accept", headers=H)
    assert res.status_code == 200, res.text
    dest = libs / "Videos" / "Zdump Teacher" / "Zdump - Final"
    assert not src.exists() and (dest / "01 Start" / "lesson.mp4").is_file() and (dest / "Attachments" / "book.pdf").is_file()
    with session_scope() as db:
        row = db.get(VideoCourse, cid)
        assert row.path == str(dest) and row.library_id == _video_lib(db, libs).id
        assert {"title", "author"} <= videos.locked(row)
        _scan(db, _video_lib(db, libs))
        assert db.get(VideoCourse, cid).title == "Zdump: Final"  # the accepted name stays
    assert audiobooks.pending_moves("video") == []


def test_accept_of_a_loose_video_makes_a_folder_and_a_taken_name_gets_a_number(libs):  # noqa: F811
    with session_scope() as db:
        _video_lib(db, libs)
        dump = _dump(db)
        loose = videofiles.make_video(Path(dump.path) / "Videos" / "Zloose Talk.mp4")
        (loose.parent / "Zloose Talk.en.srt").write_text(videofiles.srt(), encoding="utf-8")
        taken = libs / "Videos" / "Unknown Author" / "Zloose Talk"
        taken.mkdir(parents=True, exist_ok=True)
        (taken / "keep.txt").write_text("someone else's", encoding="utf-8")
        _scan(db, dump)
        cid = _row(db, loose).id
    res = _admin().post(f"/api/dump/videos/{cid}/accept", headers=H)
    assert res.status_code == 200, res.text
    dest = libs / "Videos" / "Unknown Author" / "Zloose Talk (2)"
    assert (dest / "Zloose Talk.mp4").is_file() and (dest / "Zloose Talk.en.srt").is_file()
    assert (taken / "keep.txt").read_text(encoding="utf-8") == "someone else's"
    with session_scope() as db:
        row = db.get(VideoCourse, cid)
        assert row.path == str(dest) and row.is_folder


def test_accept_refuses_while_files_are_being_copied(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _video_lib(db, libs)
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zbusy Course"
        videofiles.make_video(src / "a.mp4")
        _scan(db, dump)
        cid = _row(db, src).id
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 3600)
    res = _admin().post(f"/api/dump/videos/{cid}/accept", headers=H)
    assert res.status_code == 409 and src.is_dir()


# --- playing ---------------------------------------------------------------------------------------------------

def _library_course(libs, title: str) -> int:  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = _course(Path(lib.path), "Zplay Trainer", title)
        _scan(db, lib)
        return _row(db, course).id


def test_detail_streams_with_range_and_subtitles_as_vtt(libs):  # noqa: F811
    cid = _library_course(libs, "Zstream Course")
    reader = _reader()
    d = reader.get(f"/api/videos/{cid}").json()
    assert d["path"] is None and len(d["chapters"]) == 2 and d["lessons"][0]["mime"] == "video/mp4"
    assert [s["lang"] for s in d["lessons"][0]["subtitles"]] == ["", "pl"]
    url = d["lessons"][1]["url"]
    full = reader.get(url)
    assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
    part = reader.get(url, headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == full.content[10:20]
    assert reader.head(url).status_code == 200
    vtt = reader.get(d["lessons"][0]["subtitles"][0]["url"])
    assert vtt.status_code == 200 and vtt.headers["content-type"].startswith("text/vtt")
    assert "00:00:01.000 --> 00:00:04.000" in vtt.text
    from fastapi.testclient import TestClient

    assert TestClient(_app()).get(url).status_code == 401


def test_m3u_signed_addresses_no_session_scope_and_origin_rule(libs):  # noqa: F811
    from fastapi.testclient import TestClient

    cid = _library_course(libs, "Zm3u Course")
    reader = _reader()
    res = reader.get(f"/api/videos/{cid}/playlist.m3u?origin=https://lib.example.org", headers={"host": "lib.example.org"})
    lines = res.text.splitlines()
    assert res.status_code == 200 and lines[0] == "#EXTM3U" and len(lines) == 2 + 2 * 6
    assert lines[2].startswith("#EXTINF:30,1 Lesson 1")
    url = lines[3]
    assert url.startswith("https://lib.example.org/api/watch/") and url.endswith(f"/{cid}/0/1%20Lesson%201.mp4")
    anon = TestClient(_app())
    path = url.removeprefix("https://lib.example.org")
    got = anon.get(path, headers={"Range": "bytes=0-9"})
    assert got.status_code == 206 and len(got.content) == 10 and got.headers["content-type"] == "video/mp4"
    assert anon.head(path).status_code == 200
    token = path.split("/")[3]
    assert anon.get(path.replace(token, token[:-1] + ("0" if token[-1] != "0" else "1"))).status_code == 403
    assert anon.get(f"/api/listen/{token}/{cid}/0/x.mp3").status_code in (403, 404)  # never an audiobook's address
    assert anon.get(path.replace(token, "1.2.3.ż" + "0" * 31)).status_code == 403  # malformed
    # another host as origin is ignored
    evil = reader.get(f"/api/videos/{cid}/playlist.m3u?origin=https://evil.example")
    assert "evil.example" not in evil.text
    one = reader.get(f"/api/videos/{cid}/playlist.m3u?lesson=4").text.splitlines()
    assert len(one) == 4 and one[3].endswith(f"/{cid}/4/2%20Lesson%202.mp4")
    chapter = reader.get(f"/api/videos/{cid}/playlist.m3u?chapter=1").text.splitlines()
    assert len(chapter) == 2 + 2 * 3
    with session_scope() as db:
        uid = audiobooks.verify(db, token, cid, scope="video").id
        assert audiobooks.verify(db, token, cid) is None  # the audiobooks' check refuses a video token
        expired = audiobooks.sign(db, uid, cid, now=time.time() - 40 * 86400, scope="video")
    assert anon.get(path.replace(token, expired)).status_code == 403


def test_progress_per_lesson_finishes_only_when_told_and_feeds_home(libs):  # noqa: F811
    cid = _library_course(libs, "Zprogress Course")
    reader = _reader()
    d = reader.get(f"/api/videos/{cid}").json()
    first = d["lessons"][0]
    res = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "key": first["key"], "position": 12.5}, headers=H)
    assert res.status_code == 200 and not res.json()["completed"]
    end = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 1, "position": 29.9}, headers=H)
    assert not end.json()["completed"]  # played to the end is not "watched" by itself
    done = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 1, "position": 29.9, "completed": True}, headers=H)
    assert done.json()["completed"] and done.json()["progress"]["done"] == 1
    again = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 1, "position": 3.0}, headers=H)
    assert again.json()["completed"]  # a finished lesson stays finished when watched again
    off = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 1, "position": 0, "completed": False}, headers=H)
    assert not off.json()["completed"]
    stale = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 1.0, "age": 86400}, headers=H)
    assert stale.json()["kept"] is True
    d = reader.get(f"/api/videos/{cid}").json()
    assert d["lessons"][0]["progress"]["position"] == 12.5 and d["progress"]["last_lesson"] in (0, 1)
    home = reader.get("/api/videos/home").json()
    assert cid in [c["id"] for c in home["continue"]] and cid in [c["id"] for c in home["recent"]]
    assert reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "key": "f" * 12, "position": 1},
                       headers=H).status_code == 404  # a lesson that is not there any more
    assert reader.delete(f"/api/videos/{cid}/progress", headers=H).status_code == 200
    with session_scope() as db:
        assert db.scalar(select(VideoProgress).where(VideoProgress.course_id == cid)) is None


def test_an_unknown_length_is_learned_from_the_browser(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        folder = Path(lib.path) / "Zlen Trainer" / "Zlen Course"
        folder.mkdir(parents=True)
        (folder / "a.mkv").write_bytes(b"\x1aE\xdf\xa3 broken header")
        _scan(db, lib)
        cid = _row(db, folder).id
        assert db.get(VideoCourse, cid).duration_s == 0
    reader = _reader()
    reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 5, "duration": 61.5}, headers=H)
    assert reader.get(f"/api/videos/{cid}").json()["lessons"][0]["duration_s"] == 61.5


# --- attachments -----------------------------------------------------------------------------------------------

def test_attachments_view_sandboxed_html_download_and_zip_members(libs):  # noqa: F811
    from fastapi.testclient import TestClient

    cid = _library_course(libs, "Zatt Course")
    reader = _reader()
    d = reader.get(f"/api/videos/{cid}").json()
    atts = {a["path"]: a for a in d["attachments"]}
    assert atts["Attachments/page.html"]["kind"] == "html" and atts["Attachments/code.zip"]["kind"] == "zip"
    assert atts["Attachments/page.mhtml"]["kind"] == "download" and atts["Attachments/manual.docx"]["kind"] == "download"
    anon = TestClient(_app())  # the folder address is signed: no cookie needed (sandboxed HTML has no origin)
    html = anon.get(atts["Attachments/page.html"]["url"])
    assert html.status_code == 200 and html.headers["content-type"].startswith("text/html")
    csp = html.headers["content-security-policy"]
    assert csp.startswith("sandbox") and "allow-scripts" not in csp and "allow-same-origin" not in csp
    assert "script-src" not in csp  # the app's own policy is not put over it
    pic = anon.get(d["files_base"] + "Attachments/pic.png")  # a relative address of the page resolves here
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/png"
    pdf = anon.get(atts["Attachments/slides.pdf"]["url"])
    assert pdf.headers["content-type"] == "application/pdf" and pdf.headers["content-disposition"].startswith("inline")
    txt = anon.get(atts["Attachments/readme.txt"]["url"])
    assert txt.headers["content-type"].startswith("text/plain") and txt.text == "Read me"
    docx = anon.get(atts["Attachments/manual.docx"]["url"])
    assert docx.headers["content-disposition"].startswith("attachment") and docx.headers["content-type"] == "application/octet-stream"
    forced = anon.get(atts["Attachments/slides.pdf"]["download_url"])
    assert forced.headers["content-disposition"].startswith("attachment")
    listing = reader.get(f"/api/videos/{cid}/zip?path=Attachments/code.zip").json()
    assert {m["name"] for m in listing["members"]} == {"src/main.py", "README.md"} and not listing["truncated"]
    member = anon.get(atts["Attachments/code.zip"]["url"] + "?member=src/main.py&download=1")
    assert member.status_code == 200 and member.content == b"print('hello')\n"
    assert anon.get(atts["Attachments/code.zip"]["url"] + "?member=nope").status_code == 404
    base = d["files_base"]
    for bad in ("../../etc/passwd", "01 - Introduction/1 Lesson 1.mp4", "cover.jpg", "Attachments/missing.pdf"):
        assert anon.get(base + bad).status_code == 404, bad
    token = base.split("/")[3]
    assert anon.get(base.replace(token, token[:-1] + ("0" if token[-1] != "0" else "1")) + "Attachments/readme.txt").status_code == 403


def test_upload_to_a_chapter_makes_its_attachments_folder_and_never_overwrites(libs):  # noqa: F811
    cid = _library_course(libs, "Zupload Course")
    admin = _admin()
    big = b"x" * (3 * 1024 * 1024)  # over the 1 MB body limit of other routes (this route is exempt)
    url = f"/api/videos/{cid}/attachments/upload?name=Exercise.zip&chapter=0"
    first = admin.put(url, content=big, headers={**H, "Content-Type": "application/octet-stream"})
    assert first.status_code == 200, first.text
    second = admin.put(url, content=b"other", headers={**H, "Content-Type": "application/octet-stream"})
    assert first.json()["path"] == "01 - Introduction/Attachments/Exercise.zip"
    assert second.json()["path"] == "01 - Introduction/Attachments/Exercise (2).zip"
    course = libs / "Videos" / "Zplay Trainer" / "Zupload Course"
    assert (course / "01 - Introduction" / "Attachments" / "Exercise.zip").read_bytes() == big
    to_course = admin.put(f"/api/videos/{cid}/attachments/upload?name=notes.txt", content=b"n",
                          headers={**H, "Content-Type": "application/octet-stream"})
    assert to_course.json()["path"] == "Attachments/notes.txt"  # the course's existing Attachments folder
    d = admin.get(f"/api/videos/{cid}").json()
    by_path = {a["path"]: a for a in d["attachments"]}
    assert by_path["01 - Introduction/Attachments/Exercise (2).zip"]["chapter"] == 0
    assert by_path["Attachments/notes.txt"]["chapter"] is None
    assert not list(course.rglob(".rc-upload-*"))
    assert _reader().put(url, content=b"r", headers=H).status_code == 403
    assert admin.put(f"/api/videos/{cid}/attachments/upload?name=x.txt&chapter=9", content=b"x",
                     headers=H).status_code == 400


def test_attachment_trash_restore_and_move_between_chapters(libs):  # noqa: F811
    cid = _library_course(libs, "Zatttrash Course")
    admin = _admin()
    course = libs / "Videos" / "Zplay Trainer" / "Zatttrash Course"
    res = admin.post(f"/api/videos/{cid}/attachments/trash", json={"path": "Attachments/slides.pdf"}, headers=H)
    assert res.status_code == 200, res.text
    assert not (course / "Attachments" / "slides.pdf").exists()
    assert "Attachments/slides.pdf" not in {a["path"] for a in admin.get(f"/api/videos/{cid}").json()["attachments"]}
    listed = next(i for i in admin.get("/api/trash").json()["items"] if i["id"] == res.json()["trash_id"])
    assert listed["snapshot"]["attachment"] and listed["snapshot"]["series"] == "Zatttrash Course"
    back = admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H)
    assert back.status_code == 200 and back.json()["video_id"] == cid
    assert (course / "Attachments" / "slides.pdf").read_bytes() == b"%PDF-1.4 slides"
    assert "Attachments/slides.pdf" in {a["path"] for a in admin.get(f"/api/videos/{cid}").json()["attachments"]}
    moved = admin.post(f"/api/videos/{cid}/attachments/move", json={"path": "Attachments/readme.txt", "chapter": 1},
                       headers=H)
    assert moved.status_code == 200 and moved.json()["path"] == "02 - Deep Dive/Attachments/readme.txt"
    d = admin.get(f"/api/videos/{cid}").json()
    assert {a["path"]: a["chapter"] for a in d["attachments"]}["02 - Deep Dive/Attachments/readme.txt"] == 1
    assert admin.post(f"/api/videos/{cid}/attachments/trash", json={"path": "../outside.txt"},
                      headers=H).status_code == 400
    assert admin.post(f"/api/videos/{cid}/attachments/trash", json={"path": "01 - Introduction/1 Lesson 1.mp4"},
                      headers=H).status_code == 400  # a lesson is no attachment


def test_a_lesson_and_an_attachment_come_back_into_the_accepted_course(libs):  # noqa: F811
    """Taken out while the course waited in the Dump, restored after it was accepted."""
    with session_scope() as db:
        video_library = _video_lib(db, libs)
        dump = _dump(db)
        course = _course(Path(dump.path) / "Videos", "", "Zed Guru - Moved Course")
        scanner.scan_library(db, dump)
        c = _row(db, course)
        lesson = next(x for x in c.lessons if x.rel_path.endswith("2 Lesson 2.mp4") and x.rel_path.startswith("01"))
        items = [videos.trash_lesson(db, c, lesson), videos.trash_attachment(db, c, "Attachments/slides.pdf")]
        assert c.lesson_count == 5
        videos.accept(db, c)
        home = Path(c.path)
        assert Path(video_library.path) in home.parents and not course.exists()
        for item in items:
            trash.restore_item(db, item)
        assert (home / "01 - Introduction" / "2 Lesson 2.mp4").is_file() and (home / "Attachments/slides.pdf").is_file()
        assert c.lesson_count == 6 and videos.attachment_entry(c, "Attachments/slides.pdf")
        assert not course.exists()  # nothing back in the Dump
        videos.delete_files(videos.trash(db, c), db)


def test_a_part_of_a_deleted_course_never_goes_into_another_with_its_id(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = _course(Path(lib.path), "Zed Guru", "First Owner")
        _scan(db, lib)
        c = _row(db, course)
        cid = c.id
        item = videos.trash_attachment(db, c, "Attachments/slides.pdf")
        db.delete(c)
        db.commit()
        other = VideoCourse(id=cid, path=str(Path(lib.path) / "Zed Guru" / "Second"), library_id=lib.id, title="Second")
        db.add(other)
        db.commit()
        trash.restore_item(db, item)
        assert (course / "Attachments/slides.pdf").is_file() and not Path(other.path).exists()
        db.delete(other)
        db.commit()


def test_course_trash_restore_and_delete_for_good(libs):  # noqa: F811
    cid = _library_course(libs, "Ztrash Course")
    admin = _admin()
    course = libs / "Videos" / "Zplay Trainer" / "Ztrash Course"
    files = {p.relative_to(course).as_posix() for p in course.rglob("*") if p.is_file()}
    preview = admin.get(f"/api/videos/{cid}/trash-preview").json()
    assert preview["whole_folder"] and set(preview["files"]) == files
    admin.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 4}, headers=H)
    res = admin.post(f"/api/videos/{cid}/trash", headers=H)
    assert res.status_code == 200 and not course.exists()
    assert admin.get(f"/api/videos/{cid}").status_code == 404
    item_id = res.json()["trash_id"]
    back = admin.post(f"/api/trash/{item_id}/restore", headers=H)
    assert back.status_code == 200 and back.json()["video_id"] == cid
    assert {p.relative_to(course).as_posix() for p in course.rglob("*") if p.is_file()} == files
    d = admin.get(f"/api/videos/{cid}").json()
    assert d["lessons"][0]["progress"]["position"] == 4  # the same row: progress kept
    res = admin.post(f"/api/videos/{cid}/trash", headers=H)
    with session_scope() as db:
        item = db.get(TrashItem, res.json()["trash_id"])
        item_path = item.trash_path
        trash.delete_item(db, item)
        db.commit()
        assert db.get(VideoCourse, cid) is None
    assert not course.exists() and not Path(item_path).exists()


def test_a_loose_video_goes_to_the_trash_with_its_subtitles_and_comes_back(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        v = videofiles.make_video(Path(lib.path) / "Zsolo Talk.mp4")
        (Path(lib.path) / "Zsolo Talk.srt").write_text(videofiles.srt(), encoding="utf-8")
        (Path(lib.path) / "Zsolo Other.txt").write_text("stays", encoding="utf-8")
        _scan(db, lib)
        cid = _row(db, v).id
    admin = _admin()
    res = admin.post(f"/api/videos/{cid}/trash", headers=H)
    assert res.status_code == 200, res.text
    assert not v.exists() and not v.with_suffix(".srt").exists() and (v.parent / "Zsolo Other.txt").exists()
    assert admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H).status_code == 200
    assert v.is_file() and v.with_suffix(".srt").is_file()
    with session_scope() as db:
        assert db.get(VideoCourse, cid).path == str(v)


def test_an_interrupted_course_move_is_undone_at_the_next_start(libs, monkeypatch):  # noqa: F811
    from app.services import safe_move

    with session_scope() as db:
        _video_lib(db, libs)
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zcrash Course"
        for n in (1, 2, 3):
            videofiles.make_video(src / f"{n}.mp4")
        _scan(db, dump)
        row = _row(db, src)
        monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
        real = safe_move.move_file
        calls = []

        def dies(a, b, **kw):
            calls.append(a)
            if len(calls) == 2:
                raise KeyboardInterrupt("killed")
            return real(a, b, **kw)

        monkeypatch.setattr(safe_move, "move_file", dies)
        monkeypatch.setattr(audiobooks.Move, "undo", lambda self: None)
        with pytest.raises(KeyboardInterrupt):
            videos.accept(db, row)
        db.rollback()
        monkeypatch.setattr(safe_move, "move_file", real)
        assert len(audiobooks.pending_moves("video")) == 1
        assert videos.recover_moves(db) == 1
    assert sorted(p.name for p in src.iterdir()) == ["1.mp4", "2.mp4", "3.mp4"]
    assert audiobooks.pending_moves("video") == []


# --- links, libraries, watcher -------------------------------------------------------------------------------

def _book(db, libs, title: str, author: str) -> Comic:  # noqa: F811
    from tests.test_trash_and_dump import import_file

    _books_lib(db, libs)
    path = bookfiles.make_epub(libs / "Books" / author / title / f"{title}.epub", title, [author])
    comic = import_file(db, path)
    db.commit()
    return comic


def test_name_suggestions_platform_author_and_links_on_both_pages(libs):  # noqa: F811
    from app.services import audiobook_links

    with session_scope() as db:
        book = _book(db, libs, "Zlinks Kubernetes in Practice", "Kara Zlinkowa")
        lib = _video_lib(db, libs)
        same = Path(lib.path) / "Kara Zlinkowa" / "Zlinks Kubernetes in Practice"
        platform = Path(lib.path) / "Zplatform" / "Zlinks Kubernetes in Practice"
        for f in (same, platform):
            videofiles.make_video(f / "1.mp4")
        _scan(db, lib)
        audiobook_links.forget_index()
        c_same, c_platform, book_id = _row(db, same).id, _row(db, platform).id, book.id
    admin = _admin()
    d = admin.get(f"/api/videos/{c_same}").json()
    assert [(s["book_id"], s["source"], s["confidence"]) for s in d["book_suggestions"]] == [(book_id, "name", 0.95)]
    p = admin.get(f"/api/videos/{c_platform}").json()
    assert [(s["book_id"], s["confidence"]) for s in p["book_suggestions"]] == [(book_id, 0.5)]
    on_book = admin.get(f"/api/comics/{book_id}/videos").json()
    assert {s["course_id"] for s in on_book["suggested"]} == {c_same, c_platform}
    assert admin.post("/api/video-links", json={"book_id": book_id, "course_id": c_same, "source": "name"},
                      headers=H).status_code == 200
    assert admin.post("/api/video-links/reject", json={"book_id": book_id, "course_id": c_platform},
                      headers=H).status_code == 200
    on_book = _reader().get(f"/api/comics/{book_id}/videos").json()
    assert [c["id"] for c in on_book["linked"]] == [c_same] and on_book["suggested"] == []
    assert _reader().get(f"/api/videos/{c_same}").json()["books"][0]["id"] == book_id
    with session_scope() as db:
        assert db.scalar(select(VideoLink).where(VideoLink.course_id == c_same)).status == "linked"
    cands = admin.get(f"/api/comics/{book_id}/video-candidates?q=kubernetes").json()
    assert c_same in [c["id"] for c in cands]
    assert video_links.JOB in __import__("app.jobs", fromlist=["x"]).AUTO_RESUME


@pytest.mark.parametrize("title, author, course", [
    ("Zharbor 4: The Zlinks Light", "Kara Zlinkowa", "The Zlinks Light"),  # a series before the title
    ("Zlinks £ód\u009f", "Kara Zlinkowa", "Zlinks Łódź"),  # letters read in another code page
])
def test_a_books_page_suggests_the_courses_that_suggest_the_book(libs, title, author, course):  # noqa: F811
    from app.services import audiobook_links

    with session_scope() as db:
        book = _book(db, libs, "Zlinks Both Ways", author)
        lib = _video_lib(db, libs)
        row = VideoCourse(library_id=lib.id, path=str(Path(lib.path) / course), title=course, author=author)
        db.add(row)
        book.title = title
        db.commit()
        audiobook_links.forget_index()
        [there] = [s for s in video_links.links_for_course(db, row)["suggested"] if s["book_id"] == book.id]
        [here] = [s for s in video_links.links_for_book(db, book, admin=True)["suggested"] if s["course_id"] == row.id]
        assert here["confidence"] == there["confidence"] >= 0.6
        db.delete(row)


def test_library_list_counts_courses_and_a_library_with_courses_keeps_its_kind(libs):  # noqa: F811
    _library_course(libs, "Zcount Course")
    admin = _admin()
    lib = next(x for x in admin.get("/api/libraries").json() if x["kind"] == "video")
    assert lib["video_count"] >= 1 and lib["comic_count"] == lib["video_count"]
    res = admin.patch(f"/api/admin/libraries/{lib['id']}", json={"kind": "comic"}, headers=H)
    assert res.status_code == 400 and "Videos" in res.json()["detail"]


def test_watcher_and_comic_scanner_see_video_areas(libs):  # noqa: F811
    from app import watcher

    with session_scope() as db:
        lib = _video_lib(db, libs)
        dump = _dump(db)
        libraries = list(db.scalars(select(Library)))
        assert scanner.library_exts(lib) == set()
        pdf = Path(dump.path) / "Videos" / "C" / "notes.pdf"
        assert not scanner.is_library_file(dump, pdf)
        assert watcher._interesting(None, str(Path(lib.path) / "A" / "B" / "notes.docx"), libraries)
        assert watcher._interesting(None, str(Path(dump.path) / "Videos" / "C" / "lesson.mkv"), libraries)
        assert not videos.watched_file(lib, Path(lib.path) / "A" / ".rc-upload-1.part")


# --- in Dump/Videos every top-level folder is one course ---------------------------------------

def test_dump_top_level_folders_are_always_one_course(tmp_path):
    root = tmp_path / "Videos"
    for ch in ("Wstęp", "Obrazy i warstwy", "Sieci"):  # (a) unnumbered chapters: one course, 3 chapters
        videofiles.make_video(root / "Kontenery od podstaw" / ch / "lekcja.mp4")
    for ch in ("Docker Tutorial", "Kubernetes Course"):  # (b) an author folder in the Dump: ONE course (trade-off)
        videofiles.make_video(root / "CodeWorld with Mira" / ch / "part 1.mp4")
    videofiles.make_video(root / "Deep Course" / "Part 1" / "Section A" / "x.mp4")  # deeper videos join their chapter
    videofiles.make_video(root / "Loose Clip.mp4")  # (d) a loose video: a one-lesson course
    found = {c.path.relative_to(root).as_posix(): c for c in videos.discover(root, dump=True)}
    assert set(found) == {"Kontenery od podstaw", "CodeWorld with Mira", "Deep Course", "Loose Clip.mp4"}
    assert [ch["title"] for ch in found["Kontenery od podstaw"].chapters] == ["Obrazy i warstwy", "Sieci", "Wstęp"]
    assert len(found["CodeWorld with Mira"].chapters) == 2 and len(found["CodeWorld with Mira"].lessons) == 2
    assert [found["Deep Course"].rel(x.path) for x in found["Deep Course"].lessons] == ["Part 1/Section A/x.mp4"]
    assert not found["Loose Clip.mp4"].is_folder
    # (c) the library keeps its rules: the same tree in a library splits the author folder into two courses
    lib = {c.path.relative_to(root).as_posix() for c in videos.discover(root)}
    assert {"CodeWorld with Mira/Docker Tutorial", "CodeWorld with Mira/Kubernetes Course"} <= lib


def test_dump_author_from_the_folder_name():
    assert videos.dump_name_hints("Kontenery od podstaw") == ("", "Kontenery od podstaw")
    assert videos.dump_name_hints("CodeWorld with Mira") == ("", "CodeWorld with Mira")
    assert videos.dump_name_hints("Docker Mastery - Ola Marchetti") == ("Ola Marchetti", "Docker Mastery")
    assert videos.dump_name_hints("Adam Zorn - Kontenery od podstaw") == ("Adam Zorn", "Kontenery od podstaw")
    assert videos.dump_name_hints("[Udemy] Python Bootcamp 2024") == ("Udemy", "Python Bootcamp 2024")
    assert videos.dump_name_hints("[FreeCourseSite.com] Python Bootcamp") == ("", "Python Bootcamp")
    assert videos.dump_name_hints("Terraform - Complete Guide") == ("", "Terraform - Complete Guide")


def test_accept_of_a_dump_course_keeps_its_chapters_and_the_library_reads_one_course(libs):  # noqa: F811
    with session_scope() as db:
        _video_lib(db, libs)
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zkube od zera"
        for ch in ("Wstęp", "Obrazy i warstwy", "Sieci"):
            videofiles.make_video(src / ch / "lekcja.mp4")
        _scan(db, dump)
        row = _row(db, src)
        assert row.author is None and row.title == "Zkube od zera" and len(json.loads(row.chapters_json)) == 3
        cid = row.id
    admin = _admin()
    assert admin.patch(f"/api/videos/{cid}", json={"author": "Zkube Teacher"}, headers=H).status_code == 200
    assert admin.post(f"/api/dump/videos/{cid}/accept", headers=H).status_code == 200
    dest = libs / "Videos" / "Zkube Teacher" / "Zkube od zera"
    assert sorted(p.name for p in dest.iterdir()) == ["Obrazy i warstwy", "Sieci", "Wstęp"]
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
        rows = [c for c in db.scalars(select(VideoCourse).where(VideoCourse.path.like(f"{dest}%")))]
        assert [r.id for r in rows] == [cid] and len(json.loads(rows[0].chapters_json)) == 3
        assert rows[0].lesson_count == 3 and not rows[0].missing
