"""In-place libraries (Library.mode = "in_place", services/write_guard.py): the app never changes anything under
the folder of such a library.

The proof runs a fresh install in a child process (the shared test database counts as set up, conftest): the setup
wizard's Finish makes only in-place libraries (no Dump, no trash folder under the collection), the startup bootstrap
runs again, then the full scan, ``scan_paths``, the scheduler's background passes and follow-up jobs, the sidecars,
ComicInfo.xml and CBZ conversion with their settings on, the empty-folder cleanup and Tidy up folders, "remove"
(hide) and its restore, duplicates, own notes, subtitles, an audiobook cover and a podcast's extracted audio. The
listing of the whole tree (names, sizes, modes, mtimes in nanoseconds; folders too, so a temp file made and removed
again shows) must be identical before and after, and no "Permission denied" / "Read-only file system" or traceback
may reach the log. Two variants: the tree made read-only (chmod, as a user that is not root) and a writable tree
(the guard alone keeps it unchanged).
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_setup_wizard import PREAMBLE

BACKEND = Path(__file__).resolve().parents[1]
SCRIPTS = BACKEND.parent / "scripts"

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def run_child(tmp_path: Path, body: str, timeout: int = 900) -> dict:
    env = os.environ | {"RC_DATA_DIR": str(tmp_path / "data"), "RC_LIBRARY_DIR": str(tmp_path / "library"),
                        "RC_WATCH_ENABLED": "false", "PYTHONPATH": str(BACKEND)}
    code = PREAMBLE + TOOLS + "\nwith TestClient(app) as client:\n" + "\n".join(
        "    " + line for line in body.strip("\n").splitlines()) + "\nprint('RESULT' + json.dumps(result))\n"
    proc = subprocess.run([sys.executable, "-c", code], env=env, cwd=BACKEND, capture_output=True, text=True,
                          timeout=timeout)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
    line = next(x for x in proc.stdout.splitlines() if x.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


TOOLS = r'''
import logging, shutil, stat, time, traceback
sys.path.insert(0, ''' + repr(str(SCRIPTS)) + r''')
import audiofiles, bookfiles, layoutpdf, videofiles
from make_sample_library import cbz
problems = []
blocked = []
class _Keep(logging.Handler):
    def emit(self, record):
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + "".join(traceback.format_exception(*record.exc_info))
        if record.name == "app.services.write_guard" and record.levelno >= logging.WARNING:
            blocked.append(text)
            return
        low = text.lower()
        if record.exc_info or "permission denied" in low or "read-only file system" in low or "errno 30" in low \
                or "errno 13" in low:
            problems.append(f"{record.levelname} {record.name}: {text}"[:1500])
logging.getLogger().addHandler(_Keep())
logging.getLogger().setLevel(logging.INFO)

def listing(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath, name)
            st = p.lstat()
            out[str(p.relative_to(root))] = [stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_size,
                                             st.st_mtime_ns]
    st = Path(root).lstat()
    out["."] = [stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_size, st.st_mtime_ns]
    return out

def make_tree(root):
    comics = root / "Comics"
    cbz(comics / "Acme" / "Example Hero" / "Example Hero 001 (2020).cbz", "Example Hero 1", 3, (200, 30, 30))
    cbz(comics / "Acme" / "Example Hero" / "Example Hero 002 (2020).cbz", "Example Hero 2", 3, (30, 30, 200))
    cbz(comics / "Loose One-Shot (2019).cbz", "Loose One-Shot", 2, (30, 160, 30))
    # the same bytes twice: a duplicate pair
    (comics / "Copies").mkdir(parents=True)
    shutil.copyfile(comics / "Loose One-Shot (2019).cbz", comics / "Copies" / "Loose One-Shot (2019) copy.cbz")
    # a user's own folder with the app's folder name: content of the user, scanned like any other folder
    cbz(comics / "My notes" / "Notes Hero 001.cbz", "Notes Hero", 2, (120, 120, 0))
    (comics / ".DS_Store").write_bytes(b"junk the cleanup would delete")
    (comics / "Empty folder").mkdir()
    bookfiles.make_epub(root / "Books" / "Some Author" / "A Novel.epub", "A Novel", ["Some Author"])
    # 1.4: a text PDF ("Make an EPUB copy" adds no file here)
    layoutpdf.typeset_book(root / "Books" / "Some Author" / "A Report" / "A Report.pdf", title="A Report",
                           author="Some Author", chapters=[{"heading": "Chapter 1",
                                                           "paragraphs": [layoutpdf.filler(1, 8)]}])
    audiofiles.make_mp3(root / "Audiobooks" / "Some Narrator" / "Talking Book" / "01.mp3", title="Talking Book 1",
                        artist="Tag Author", album="Talking Book")
    audiofiles.make_mp3(root / "Audiobooks" / "Some Narrator" / "Talking Book" / "02.mp3", title="Talking Book 2",
                        artist="Tag Author", album="Talking Book")
    videofiles.make_video(root / "Videos" / "A Course" / "01 Intro.mp4")
    videofiles.make_video(root / "Videos" / "A Course" / "02 Next.mp4")
    if HAVE_FFMPEG:
        videofiles.make_talk(root / "Podcasts" / "A Show" / "Episode 1.mp4", seconds=2.0)
    else:
        audiofiles.make_mp3(root / "Podcasts" / "A Show" / "Episode 1.mp3")
    old = time.time() - 86400  # files of yesterday: nothing counts as still being copied
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames + dirnames:
            os.utime(Path(dirpath, name), (old, old), follow_symlinks=False)

def libs(root):
    return [{"kind": "comic", "name": "Comics", "path": str(root / "Comics"), "enabled": True},
            {"kind": "book", "name": "Books", "path": str(root / "Books"), "enabled": True},
            {"kind": "audiobook", "name": "Audiobooks", "path": str(root / "Audiobooks"), "enabled": True},
            {"kind": "video", "name": "Videos", "path": str(root / "Videos"), "enabled": True},
            {"kind": "podcast", "name": "Podcasts", "path": str(root / "Podcasts"), "enabled": True}]

def drain(limit=200):
    """Runs every queued job as the worker would, until nothing waits (or ``limit`` jobs ran)."""
    from app.models import Job
    ran = []
    # Consume the actual lanes: calling _run on a row left in the queue makes every
    # later background job yield forever to a priority item already completed.
    for _ in range(limit):
        with session_scope() as db:
            lane = next((q for q in (jobs._fast_queue, jobs._queue, jobs._ai_queue, jobs._media_queue)
                         if not q.empty()), None)
            if lane is None:
                assert db.query(Job).filter(Job.status == "queued").first() is None
                return ran
            job = db.get(Job, lane.get_nowait())
            if job is None or job.status != "queued":
                continue
            job_id, job_type = job.id, job.type
        try:
            jobs._run(job_id)
        except Exception as exc:
            problems.append(f"job {job_type} raised {exc!r}")
        with session_scope() as db:
            j = db.get(Job, job_id)
            ran.append([job_type, j.status, (j.message or "")[:300]])
            if j.status == "queued":  # stepped aside (a yield point): run it again later
                continue
    return ran
'''

HAVE = "HAVE_FFMPEG = " + repr(HAVE_FFMPEG) + "\n"

PROOF = r'''
root = LIB / "Media"
make_tree(root)
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
body = {"libraries": libs(root), "mode": "in_place", "dump_path": "", "trash_path": "", "storage_mode": "all_ssd",
        "sources": {"comicvine_auto": False, "isbn_lookup_auto": False, "audiobook_web_covers": False},
        "watch": {}, "allow_registration": False, "scan_now": False, "language": "en"}
r = client.post("/api/setup/finish", json=body, headers=H)
result["finish"] = [r.status_code, r.text[:500]]
assert r.status_code == 200, r.text
if READ_ONLY:
    subprocess_run = __import__("subprocess").run
    subprocess_run(["chmod", "-R", "a-w", str(root)], check=True)
before = listing(root)
from app import main
from app.services import write_guard
# every switch that would write next to the files is on: the guard alone keeps the folder unchanged
with session_scope() as db:
    for key, value in (("write_sidecars", True), ("auto_disk_cleanup", True), ("auto_tidy_folders", True),
                       ("write_comicinfo", True), ("comicinfo_convert", True), ("watch_enabled", True)):
        settings_store.set_setting(db, key, value)
main.bootstrap()  # the startup: folders made, trash folder, once-passes
result["jobs1"] = drain()
jobs.enqueue("scan", {"force": True})
result["scan"] = drain()
with session_scope() as db:
    from app.models import Comic, Audiobook, VideoCourse, Podcast, Library as L
    comics = db.query(Comic).all()
    result["comics"] = sorted(c.file_name for c in comics)
    result["audiobooks"] = db.query(Audiobook).count()
    result["courses"] = db.query(VideoCourse).count()
    result["podcasts"] = db.query(Podcast).count()
    result["dumps"] = db.query(L).filter(L.is_dump.is_(True)).count()
    result["modes"] = sorted({l.mode for l in db.query(L).all()})
    ids = [c.id for c in comics]
    hero = next(c.id for c in comics if c.file_name.startswith("Example Hero 001"))
    paths = [c.path for c in comics]
jobs.enqueue("scan_paths", {"paths": paths})
result["scan_paths"] = drain()
jobs._queue_background_passes()
for t in ("metadata", "detect_language", "duplicates", "disk_cleanup", "tag_suggestions", "content_hashes",
          "collected", "page_previews", "ai_fill"):
    jobs.enqueue(t, {})
jobs.enqueue("disk_cleanup", {"move_files": True})
jobs.enqueue("reorganize_folders", {"library_id": None})
jobs.queue_comicinfo(ids)
jobs.enqueue("convert_cbz", {"comic_ids": ids})
result["passes"] = drain()
from app.services import disk_cleanup, sidecar
with session_scope() as db:
    disk_cleanup.run(db, move_files=True)
    for c in db.query(Comic).all():
        sidecar.write(c, "comic")
# edits that save sidecars and queue ComicInfo.xml
r = client.patch(f"/api/comics/{hero}", json={"title": "A new title"}, headers=H)
result["edit"] = r.status_code
result["after_edit"] = drain()
# own notes of an item: kept in the data folder
r = client.put(f"/api/own/comic/{hero}/note", json={"text": "my note", "base": None}, headers=H)
result["note"] = [r.status_code, r.text[:300]]
r = client.get(f"/api/own/comic/{hero}", headers=H)
result["note_read"] = [r.status_code, r.text[:300]]
# "Back to the Dump": refused, nothing moves (no Dump here, and an in-place library never gives a file away)
r = client.post("/api/comics/back-to-dump", json={"comic_ids": [hero]}, headers=H)
result["back_to_dump"] = [r.status_code, r.text[:300]]
# remove = hide (database only) and its restore
r = client.post(f"/api/comics/{hero}/trash", json={}, headers=H)
result["hide"] = [r.status_code, r.text[:300]]
trash_list = client.get("/api/trash", headers=H).json()
result["trash_items"] = len(trash_list.get("items", trash_list) if isinstance(trash_list, dict) else trash_list)
jobs.enqueue("scan", {"force": True})
result["scan_hidden"] = drain()
with session_scope() as db:
    result["hidden_rows"] = db.query(Comic).filter(Comic.trashed.is_(True)).count()
    result["rows_after_hide"] = db.query(Comic).count()
    from app.models import TrashItem
    item_id = db.query(TrashItem).first().id
r = client.post("/api/trash/empty", headers=H)
result["empty"] = [r.status_code, r.text[:200]]
r = client.delete(f"/api/trash/{item_id}", headers=H)
result["delete_hidden"] = [r.status_code, r.text[:200]]
r = client.post(f"/api/trash/{item_id}/restore", headers=H)
result["restore"] = [r.status_code, r.text[:300]]
# duplicates: the selection is hidden, never moved
from app.models import DuplicateGroup, DuplicateMember
with session_scope() as db:
    group = db.query(DuplicateGroup).first()
    members = [m.comic_id for m in db.query(DuplicateMember).filter(DuplicateMember.group_id == group.id)] \
        if group is not None else []
result["dup_members"] = len(members)
r = client.post("/api/duplicates/trash-selected",
                json={"groups": [{"group_id": group.id if group else 0, "comic_ids": members[1:]}]}, headers=H)
result["dup_trash"] = [r.status_code, r.text[:300]]
result["after_dup"] = drain()
# subtitles, an audiobook cover, a podcast's audio: written into the data folder
from app.services import video_subtitles, audiobook_covers, podcasts as pod_svc
with session_scope() as db:
    course = db.query(VideoCourse).first()
    lesson = sorted(course.lessons, key=lambda x: x.rel_path)[0]
    folder = Path(course.path) / Path(lesson.rel_path).parent if course.is_folder else Path(course.path).parent
    out = video_subtitles.write_srt(db, course, folder, Path(lesson.rel_path).name, "en",
                                    "1\n00:00:00,000 --> 00:00:01,000\nHello\n", overwrite=True, model="test")
    result["srt"] = list(out)
from app.services import videos as video_svc
with session_scope() as db:
    course = db.query(VideoCourse).first()
    video_svc.refresh(db, course)
    lesson = sorted(course.lessons, key=lambda x: x.rel_path)[0]
    result["srt_listed"] = [s.get("lang") for s in video_subtitles.videos_subs(lesson)]
    cid, lidx = course.id, lesson.idx
r = client.get(f"/api/videos/{cid}/lessons/{lidx}/subtitles/0.vtt", headers=H)
result["srt_served"] = [r.status_code, r.text[:80]]
with session_scope() as db:
    book = db.query(Audiobook).first()
    from PIL import Image
    import io as _io
    buf = _io.BytesIO(); Image.new("RGB", (600, 600), (10, 20, 30)).save(buf, "JPEG")
    try:
        where = audiobook_covers.save(db, book, audiobook_covers.Found(source="test", url="", data=buf.getvalue()))
        result["cover"] = str(where)
    except Exception as exc:
        result["cover"] = repr(exc)
with session_scope() as db:
    pod_id = db.query(Podcast).first().id
r = client.post(f"/api/podcasts/{pod_id}/extract", json={}, headers=H)
result["extract"] = [r.status_code, r.text[:300]]
result["after_extract"] = drain()
with session_scope() as db:
    pod = db.get(Podcast, pod_id)
    result["episode_audio"] = [e.audio_rel for e in pod.episodes]
    idx = pod.episodes[0].idx
r = client.get(f"/api/podcasts/{pod_id}/episodes/{idx}/audio", headers=H)
result["audio_served"] = [r.status_code, len(r.content)]
# the trash of a whole audiobook, course, podcast: hidden too
with session_scope() as db:
    ab, vc = db.query(Audiobook).first().id, db.query(VideoCourse).first().id
result["hide_audiobook"] = client.post(f"/api/audiobooks/{ab}/trash", headers=H).status_code
result["hide_course"] = client.post(f"/api/videos/{vc}/trash", headers=H).status_code
result["hide_podcast"] = client.post(f"/api/podcasts/{pod_id}/trash", headers=H).status_code
jobs.enqueue("scan", {"force": True})
result["final_scan"] = drain()
with session_scope() as db:
    result["hidden_media"] = sorted(bool(x.trashed) for x in (db.query(Audiobook).first(), db.query(VideoCourse).first(),
                                                              db.query(Podcast).first()))
    result["media_rows"] = [db.query(Audiobook).count(), db.query(VideoCourse).count(), db.query(Podcast).count()]
    from app.models import TrashItem as _T
    media_items = [i.id for i in db.query(_T).filter(_T.hidden.is_(True)).all()]
result["restore_media"] = [client.post(f"/api/trash/{i}/restore", headers=H).status_code for i in media_items]
with session_scope() as db:
    result["shown_media"] = sorted(bool(x.trashed) for x in (db.query(Audiobook).first(), db.query(VideoCourse).first(),
                                                             db.query(Podcast).first()))
# 1.4: "Make an EPUB copy" of a PDF: refused, and the filing step itself is blocked by the guard
from app.services import pdf_epub
with session_scope() as db:
    report = db.query(Comic).filter(Comic.file_name == "A Report.pdf").first()
    report_id = report.id if report else 0
r = client.post(f"/api/comics/{report_id}/epub-copy", json={}, headers=H)
result["epub_copy"] = [r.status_code, r.text[:300]]
spare = Path(os.environ["RC_DATA_DIR"]) / "spare.epub"
spare.write_bytes(b"not filed")
with session_scope() as db:
    try:
        pdf_epub.place(db, report_id, spare, as_version=False)
        result["epub_place"] = "filed"
    except Exception as exc:
        result["epub_place"] = type(exc).__name__
main.bootstrap()
after = listing(root)
result["changed"] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))[:50]
result["problems"] = problems[:20]
result["blocked"] = blocked[:40]
data = Path(os.environ["RC_DATA_DIR"])
result["data_own"] = sorted(str(p.relative_to(data)) for p in (data / "own").rglob("*") if p.is_file()) \
    if (data / "own").exists() else []
result["data_extras"] = sorted(str(p.relative_to(data)) for p in (data / "extras").rglob("*") if p.is_file()) \
    if (data / "extras").exists() else []
if READ_ONLY:
    subprocess_run(["chmod", "-R", "u+w", str(root)], check=True)
'''


@pytest.mark.parametrize("read_only", [True, False], ids=["read-only", "writable"])
def test_in_place_library_is_never_changed(tmp_path, read_only):
    if read_only and os.geteuid() == 0:
        pytest.skip("root ignores file modes: the writable variant proves the guard")
    try:
        out = run_child(tmp_path, HAVE + f"READ_ONLY = {read_only!r}\n" + PROOF)
    finally:  # the tree back to writable whatever happened, so the temporary folder can be removed
        subprocess.run(["chmod", "-R", "u+w", str(tmp_path)], check=False)
    try:
        assert out["changed"] == [], out["changed"]
        assert out["problems"] == [], out["problems"]
        assert out["dumps"] == 0 and out["modes"] == ["in_place"]
        assert "Example Hero 001 (2020).cbz" in out["comics"]
        assert "Notes Hero 001.cbz" in out["comics"]  # a user's own "My notes" folder is content here
        assert out["audiobooks"] == 1 and out["courses"] == 1 and out["podcasts"] == 1
        assert out["note"][0] == 200 and "my note" in out["note_read"][1]
        assert out["back_to_dump"][0] == 400 and "in place" in out["back_to_dump"][1], out["back_to_dump"]
        assert out["hide"][0] == 200
        assert out["hidden_rows"] == 1  # still hidden after a forced scan; no second row for the file
        assert out["rows_after_hide"] == len(out["comics"])
        assert out["restore"][0] == 200, out["restore"]
        assert out["dup_trash"][0] == 200, out["dup_trash"]
        assert out["srt"][0] == "written", out["srt"]
        assert "en" in out["srt_listed"] and out["srt_served"][0] == 200 and "Hello" in out["srt_served"][1]
        assert out["episode_audio"] == ["Episode 1.m4a"] if HAVE_FFMPEG else True
        assert out["audio_served"][0] == 200 and out["audio_served"][1] > 0
        assert out["dup_members"] == 2
        assert out["hide_audiobook"] == 200 and out["hide_course"] == 200 and out["hide_podcast"] == 200
        assert out["hidden_media"] == [True, True, True] and out["media_rows"] == [1, 1, 1]  # no second rows (4 hidden: these 3 and the duplicate)
        assert set(out["restore_media"]) == {200} and len(out["restore_media"]) == 4 and out["shown_media"] == [False, False, False]
        assert out["epub_copy"][0] == 400 and "read-only" in out["epub_copy"][1], out["epub_copy"]
        assert out["epub_place"] in ("PdfEpubError", "WriteBlocked"), out["epub_place"]
        assert out["data_own"], out["data_own"]  # the note lives in the data folder
        assert out["data_extras"], out["data_extras"]  # the subtitles and the cover live in the data folder
    except AssertionError:
        print(json.dumps(out, indent=1)[:20000])
        raise
