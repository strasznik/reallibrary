"""Own notes and files (services/own_files.py, api/own_files.py): a Markdown note,
pasted pictures and uploaded attachments per video course / chapter / lesson and per series / item, in ``Moje``
folders next to them; never scanned as content, moved with their course or series, trashed and restored like other
files, served without scripts and never outside their folder."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, OwnPlace, Series, TrashItem, VideoCourse
from app.services import own_files, reorganize, videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_29 import _series_with
from tests.test_videos import _admin, _course, _reader, _row, _scan, _video_lib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402
import videofiles  # noqa: E402

PNG = bookfiles.cover_jpeg("x")  # a JPEG really; served by its extension

# the Polish install language: the folder names these tests check ("Moje", "Notatka.md", ...)
pytestmark = pytest.mark.usefixtures("polish_install")


def _course_id(libs, title: str) -> tuple[int, Path]:  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        path = _course(Path(lib.path), "Ztest Notes Author", title)
        _scan(db, lib)
        return _row(db, path).id, path


def _note(client, kind, eid, text, base, **params):
    return client.put(f"/api/own/{kind}/{eid}/note", params=params, json={"text": text, "base": base}, headers=H)


# --- video course: three levels ---------------------------------------------------------------------------------

def test_course_chapter_and_lesson_notes_live_in_moje(libs):  # noqa: F811
    cid, path = _course_id(libs, "Ztest Notes Course")
    admin = _admin()
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        chapter = videos.chapters_of(c)[1]["folder"]
        lesson = c.lessons[0].rel_path
    got = admin.get(f"/api/own/video/{cid}")
    assert got.status_code == 200, got.text
    assert got.json()["text"] == "" and got.json()["version"] == "" and got.json()["files"] == []
    assert _note(admin, "video", cid, "# Kurs\n\nMoja **notatka**", "").status_code == 200
    assert _note(admin, "video", cid, "Rozdział", "", chapter=chapter).status_code == 200
    res = _note(admin, "video", cid, "Lekcja [link](https://example.com)", "", lesson=lesson)
    assert res.status_code == 200
    moje = path / "Moje"
    assert (moje / "Notatka.md").read_text(encoding="utf-8") == "# Kurs\n\nMoja **notatka**"
    assert (moje / "Rozdziały" / chapter / "Notatka.md").read_text(encoding="utf-8") == "Rozdział"
    lesson_dir = moje / "Lekcje" / Path(lesson).with_suffix("")
    assert (lesson_dir / "Notatka.md").read_text(encoding="utf-8").startswith("Lekcja [link]")
    again = admin.get(f"/api/own/video/{cid}", params={"lesson": lesson}).json()
    assert again["text"].startswith("Lekcja") and again["version"] == res.json()["version"]
    assert again["level"] == "Lekcje/" + Path(lesson).with_suffix("").as_posix()
    # a stale version is a conflict that hands back what is on disk; nothing is overwritten
    stale = _note(admin, "video", cid, "other tab", "", lesson=lesson)
    assert stale.status_code == 409 and stale.json()["conflict"] and stale.json()["text"].startswith("Lekcja")
    assert (lesson_dir / "Notatka.md").read_text(encoding="utf-8").startswith("Lekcja")
    # an unknown chapter or lesson is refused (no folder made from a request)
    assert admin.get(f"/api/own/video/{cid}", params={"lesson": "../../x.mp4"}).status_code == 400
    assert _note(admin, "video", cid, "x", "", chapter="Nope").status_code == 400
    # readers see nothing of it
    assert _reader().get(f"/api/own/video/{cid}").status_code == 403


def test_moje_is_never_a_chapter_lesson_or_original_attachment(libs):  # noqa: F811
    cid, path = _course_id(libs, "Ztest Notes Ignored")
    moje = path / "Moje"
    videofiles.make_video(moje / "Pliki" / "my clip.mp4")
    videofiles.make_video(moje / "Lekcje" / "x" / "Obrazy" / "y.mp4")
    (moje / "Pliki" / "mine.pdf").write_bytes(b"%PDF-1.4 mine")
    with session_scope() as db:
        lib = _video_lib(db, libs)
        before = len(_row(db, path).lessons)
        _scan(db, lib)
        c = _row(db, path)
        assert len(c.lessons) == before == 6
        assert not any("Moje" in x.rel_path for x in c.lessons)
        assert not any("Moje" in (ch.get("folder") or "") for ch in videos.chapters_of(c))
        assert not any("Moje" in a["rel_path"] for a in videos.attachments_of(c)[0])
        # recognition alone (no course folder known): a Moje folder with videos is no course either
        found = videos.discover(Path(lib.path))
        assert not any("Moje" in str(x.path) for x in found)
    from app import watcher

    assert not watcher._interesting(None, str(moje / "Pliki" / "my clip.mp4"))


def test_pasted_picture_and_own_attachment(libs):  # noqa: F811
    cid, path = _course_id(libs, "Ztest Notes Paste")
    admin = _admin()
    with session_scope() as db:
        lesson = db.get(VideoCourse, cid).lessons[1].rel_path
    res = admin.put(f"/api/own/video/{cid}/upload", params={"name": "image.png", "image": "true", "lesson": lesson},
                    content=PNG, headers=H)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["rel"].startswith("Obrazy/") and out["rel"].endswith(".png") and " " not in out["rel"]
    level = path / "Moje" / "Lekcje" / Path(lesson).with_suffix("")
    assert (level / out["rel"]).read_bytes() == PNG
    img = admin.get(f"/api/own/video/{cid}/file/{out['path']}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    # not a picture: refused as a note picture
    bad = admin.put(f"/api/own/video/{cid}/upload", params={"name": "x.svg", "image": "true"}, content=b"<svg/>",
                    headers=H)
    assert bad.status_code == 400
    # an own attachment of the course: its own name, " (2)" for a second one, listed, HTML sandboxed
    for _ in range(2):
        up = admin.put(f"/api/own/video/{cid}/upload", params={"name": "page.html"},
                       content=b"<script>alert(1)</script>", headers=H)
        assert up.status_code == 200
    names = sorted(f["name"] for f in admin.get(f"/api/own/video/{cid}").json()["files"])
    assert names == ["page (2).html", "page.html"]
    page = admin.get(f"/api/own/video/{cid}/file/Pliki/page.html")
    assert page.status_code == 200 and "sandbox" in page.headers["content-security-policy"]
    assert "allow-scripts" not in page.headers["content-security-policy"]
    assert (path / "Moje" / "Pliki" / "page.html").is_file()
    # the original attachments are untouched and do not list ours
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        videos.refresh(db, c)
        assert all("Moje" not in a["rel_path"] for a in videos.attachments_of(c)[0])


def test_traversal_and_links_are_refused(libs, tmp_path):  # noqa: F811
    cid, path = _course_id(libs, "Ztest Notes Traversal")
    admin = _admin()
    assert _note(admin, "video", cid, "x", "").status_code == 200
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    (path / "Moje" / "Pliki").mkdir(parents=True, exist_ok=True)
    (path / "Moje" / "Pliki" / "link.txt").symlink_to(secret)
    for rel in ("../01 - Introduction/1 Lesson 1.srt", "Pliki/link.txt", "%2e%2e/x", ".hidden", "/etc/passwd"):
        res = admin.get(f"/api/own/video/{cid}/file/{rel}")
        assert res.status_code == 404, rel
    assert admin.post(f"/api/own/video/{cid}/trash", json={"path": "../01 - Introduction/1 Lesson 1.mp4"},
                      headers=H).status_code == 404
    assert admin.post(f"/api/own/video/{cid}/trash", json={"path": "Notatka.md"}, headers=H).status_code == 404
    assert admin.post(f"/api/own/video/{cid}/rename", json={"path": "Notatka.md", "name": "x.md"},
                      headers=H).status_code == 404
    assert (path / "01 - Introduction" / "1 Lesson 1.mp4").is_file()


def test_own_file_trash_restore_and_rename(libs):  # noqa: F811
    cid, path = _course_id(libs, "Ztest Notes Trash")
    admin = _admin()
    up = admin.put(f"/api/own/video/{cid}/upload", params={"name": "a.pdf"}, content=b"%PDF a", headers=H)
    assert up.status_code == 200
    ren = admin.post(f"/api/own/video/{cid}/rename", json={"path": "Pliki/a.pdf", "name": "b.pdf"}, headers=H)
    assert ren.status_code == 200 and ren.json()["path"] == "Pliki/b.pdf"
    up = admin.put(f"/api/own/video/{cid}/upload", params={"name": "a.pdf"}, content=b"%PDF a2", headers=H)
    assert up.status_code == 200
    taken = admin.post(f"/api/own/video/{cid}/rename", json={"path": "Pliki/a.pdf", "name": "b.pdf"}, headers=H)
    assert taken.status_code == 409 and (path / "Moje" / "Pliki" / "a.pdf").read_bytes() == b"%PDF a2"
    res = admin.post(f"/api/own/video/{cid}/trash", json={"path": "Pliki/b.pdf"}, headers=H)
    assert res.status_code == 200
    assert not (path / "Moje" / "Pliki" / "b.pdf").exists()
    item = [i for i in admin.get("/api/trash").json()["items"] if i["id"] == res.json()["trash_id"]][0]
    assert item["snapshot"]["own_file"] and item["file_name"] == "b.pdf"
    assert admin.post(f"/api/trash/{item['id']}/restore", headers=H).status_code == 200
    assert (path / "Moje" / "Pliki" / "b.pdf").read_bytes() == b"%PDF a"
    # deleted for good: only that file
    res = admin.post(f"/api/own/video/{cid}/trash", json={"path": "Pliki/b.pdf"}, headers=H)
    with session_scope() as db:
        trash_path = Path(db.get(TrashItem, res.json()["trash_id"]).trash_path)
    assert trash_path.is_file()
    assert admin.delete(f"/api/trash/{res.json()['trash_id']}", headers=H).status_code == 200
    assert not trash_path.exists() and (path / "Moje" / "Pliki" / "a.pdf").is_file()


def test_course_trash_and_restore_carry_moje(libs):  # noqa: F811
    cid, path = _course_id(libs, "Ztest Notes Carry")
    admin = _admin()
    assert _note(admin, "video", cid, "keep me", "").status_code == 200
    res = admin.post(f"/api/videos/{cid}/trash", headers=H)
    assert res.status_code == 200
    assert not (path / "Moje").exists()
    with session_scope() as db:
        trashed = Path(db.get(VideoCourse, cid).path)
    assert (trashed / "Moje" / "Notatka.md").read_text(encoding="utf-8") == "keep me"
    assert admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H).status_code == 200
    assert (path / "Moje" / "Notatka.md").read_text(encoding="utf-8") == "keep me"
    assert admin.get(f"/api/own/video/{cid}").json()["text"] == "keep me"


def test_dump_accept_carries_moje(libs):  # noqa: F811
    with session_scope() as db:
        _video_lib(db, libs)
        from tests.test_videos import _dump

        d = _dump(db)
        folder = Path(d.path) / "Videos" / "Ztest Notes Dump - Jan Kowalski"
        videofiles.make_video(folder / "01 Start.mp4")
        videos.scan_dump(db, d)
        db.commit()
        cid = _row(db, folder).id
    admin = _admin()
    assert _note(admin, "video", cid, "from the dump", "").status_code == 200
    assert (folder / "Moje" / "Notatka.md").is_file()
    assert admin.post(f"/api/dump/videos/{cid}/accept", headers=H).status_code == 200
    with session_scope() as db:
        new = Path(db.get(VideoCourse, cid).path)
        assert new != folder and len(db.get(VideoCourse, cid).lessons) == 1
    assert (new / "Moje" / "Notatka.md").read_text(encoding="utf-8") == "from the dump"


def test_loose_video_course_keeps_notes_in_the_data_folder(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        video = Path(lib.path) / "Ztest Loose Notes.mp4"
        videofiles.make_video(video)
        _scan(db, lib)
        cid = _row(db, video).id
    admin = _admin()
    assert _note(admin, "video", cid, "loose", "").status_code == 200
    with session_scope() as db:
        root = own_files.computed_root(db, "video", db.get(VideoCourse, cid))
    assert "Moje" not in str(root) and (root / "Notatka.md").read_text(encoding="utf-8") == "loose"
    assert not (Path(video).parent / "Moje").exists()


# --- series and items -------------------------------------------------------------------------------------------

def test_series_and_item_notes_and_a_tidy_up_moves_them(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Notes Series", numbers=(1, 2))
    admin = _admin()
    assert _note(admin, "series", series_id, "series note", "").status_code == 200
    assert _note(admin, "comic", ids[0], "issue note", "").status_code == 200
    up = admin.put(f"/api/own/comic/{ids[0]}/upload", params={"name": "shot.png", "image": "true"}, content=PNG,
                   headers=H)
    assert up.status_code == 200
    assert (folder / "Moje" / "Notatka.md").read_text(encoding="utf-8") == "series note"
    with session_scope() as db:
        stem = Path(db.get(Comic, ids[0]).path).stem
    assert (folder / "Moje" / stem / "Notatka.md").read_text(encoding="utf-8") == "issue note"
    assert (folder / "Moje" / stem / up.json()["rel"]).is_file()
    # the scanner never takes anything in Moje: a comic file there stays out
    make_cbz(folder / "Moje" / "Ztest Notes Series 099 (2020).cbz")
    from app.services import scanner

    with session_scope() as db:
        scanner.scan_library(db, db.get(Comic, ids[0]).library)
        db.commit()
        assert db.scalar(select(Comic.id).where(Comic.path.like("%/Moje/%"))) is None
    (folder / "Moje" / "Ztest Notes Series 099 (2020).cbz").unlink()
    # Tidy up folders moves the comics to another publisher folder: the notes follow, the old folder goes
    with session_scope() as db:
        s = db.get(Series, series_id)
        s.publisher_id = None
        for cid in ids:
            db.get(Comic, cid).publisher_name = "Ztest Notes Newpub"
        db.commit()
        out = reorganize.apply(db)
        assert out["moved"] >= 2
        new_folder = Path(db.get(Comic, ids[0]).path).parent
        new_stem = Path(db.get(Comic, ids[0]).path).stem
    assert new_folder != folder
    assert (new_folder / "Moje" / "Notatka.md").read_text(encoding="utf-8") == "series note"
    assert (new_folder / "Moje" / new_stem / "Notatka.md").read_text(encoding="utf-8") == "issue note"
    assert (new_folder / "Moje" / new_stem / up.json()["rel"]).is_file()
    assert not folder.exists(), sorted(str(p) for p in folder.rglob("*"))
    assert admin.get(f"/api/own/series/{series_id}").json()["text"] == "series note"


def test_item_rename_and_a_stale_place_are_settled_on_write(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Notes Rename", numbers=(1,))
    admin = _admin()
    assert _note(admin, "comic", ids[0], "before", "").status_code == 200
    with session_scope() as db:
        c = db.get(Comic, ids[0])
        old = Path(c.path)
        new = old.with_name("Ztest Notes Rename 001 (2020) (Digital).cbz")
        old.rename(new)
        c.path, c.file_name = str(new), new.name
        db.commit()
    # read: still found where it was; a write moves it to the new name's folder
    got = admin.get(f"/api/own/comic/{ids[0]}").json()
    assert got["text"] == "before"
    assert _note(admin, "comic", ids[0], "after", got["version"]).status_code == 200
    assert (folder / "Moje" / new.stem / "Notatka.md").read_text(encoding="utf-8") == "after"
    assert not (folder / "Moje" / old.stem).exists()


def test_shared_folder_series_get_a_named_subfolder(libs):  # noqa: F811
    folder = libs / "Comics" / "Ztest Shared Pub"
    with session_scope() as db:
        a = import_file(db, make_cbz(folder / "Ztest Alpha 001 (2020).cbz"))
        b = import_file(db, make_cbz(folder / "Ztest Beta 001 (2020).cbz"))
        db.commit()
        assert a.series_id != b.series_id
        sa, sb = a.series_id, b.series_id
        root, own = own_files.series_root(db, db.get(Series, sa))
    assert not own and root.parent == folder / "Moje" and root.name.startswith("Seria - ")
    admin = _admin()
    assert _note(admin, "series", sa, "alpha", "").status_code == 200
    assert _note(admin, "series", sb, "beta", "").status_code == 200
    assert admin.get(f"/api/own/series/{sa}").json()["text"] == "alpha"
    assert admin.get(f"/api/own/series/{sb}").json()["text"] == "beta"


def test_two_notes_meeting_are_joined_never_dropped(libs, tmp_path):  # noqa: F811
    a, b = tmp_path / "a", tmp_path / "b"
    (a / "Obrazy").mkdir(parents=True)
    (b / "Obrazy").mkdir(parents=True)
    (a / "Notatka.md").write_text("first", encoding="utf-8")
    (b / "Notatka.md").write_text("second", encoding="utf-8")
    (a / "Obrazy" / "p.png").write_bytes(b"1")
    (b / "Obrazy" / "p.png").write_bytes(b"2")
    own_files._move_tree(a, b, whole=True)
    text = (b / "Notatka.md").read_text(encoding="utf-8")
    assert "first" in text and "second" in text
    assert sorted(p.name for p in (b / "Obrazy").iterdir()) == ["p (2).png", "p.png"]
    assert not a.exists()


def test_dump_items_have_no_notes(libs):  # noqa: F811
    with session_scope() as db:
        from tests.test_videos import _dump

        d = _dump(db)
        c = import_file(db, make_cbz(Path(d.path) / "Ztest Notes Dumpitem 001 (2020).cbz"))
        db.commit()
        cid = c.id
    assert _admin().get(f"/api/own/comic/{cid}").status_code == 400


def test_place_is_remembered_only_after_a_write(libs):  # noqa: F811
    series_id, ids, _folder = _series_with(libs, "Ztest Notes Place", numbers=(1,))
    admin = _admin()
    admin.get(f"/api/own/series/{series_id}")
    with session_scope() as db:
        assert db.scalar(select(OwnPlace).where(OwnPlace.kind == "series", OwnPlace.entity_id == series_id)) is None
    _note(admin, "series", series_id, "x", "")
    with session_scope() as db:
        assert db.scalar(select(OwnPlace).where(OwnPlace.kind == "series", OwnPlace.entity_id == series_id))
        assert own_files.has_notes(db, "series", series_id)
