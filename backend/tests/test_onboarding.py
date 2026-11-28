"""The setup wizard's last questions: the sample items (services/samples.py, Finish ``samples``) and the in-app tour
(Finish ``tour``, ``/auth/status`` ``tour_pending``, ``POST /api/auth/tour/done``).

Fresh installs run in a child process like tests/test_setup_wizard.py (the shared test database counts as set up)."""

import json
import re
from pathlib import Path

from app.services import samples
from tests.test_setup_wizard import FINISH, run_fresh

ROOT = Path(__file__).resolve().parents[2]

# what every child below has: an administrator, the libraries of finish_body() plus a video library on demand,
# the warnings of the app's loggers, and a helper that runs a queued job as the worker would
SETUP = FINISH + r'''
import logging
warnings = []
class _Keep(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            warnings.append(record.getMessage())
logging.getLogger("app").addHandler(_Keep())
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
VIDEO = {"kind": "video", "name": "Videos", "path": lib + "/Videos", "enabled": True}
def files_under(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*") if p.is_file())
def run_job(job_id):
    jobs._run(job_id)
'''


def test_samples_ship_and_match_the_demo_manifest():
    total = 0
    manifest = json.loads((ROOT / "demo" / "manifest.json").read_text())
    by_sha = {item["sha256"]: item for item in manifest["items"]}
    notice = (samples.SAMPLES_DIR / "NOTICE.md").read_text()
    for s in samples.SAMPLES:
        path = samples.SAMPLES_DIR / s.file
        assert path.stat().st_size == s.size, s.file
        assert samples.sha256_of(path) == s.sha256, s.file
        item = by_sha[s.sha256]  # byte for byte the demo library's file
        assert item["size"] == s.size and item["kind"] == s.kind and item["published"] == s.year
        assert item["dest"].split("/", 1)[1] == s.dest  # the layout the wizard proposes, under the library
        assert s.file in notice and item["page_url"] in notice
        total += s.size
    assert total < 6 * 1024 ** 2  # small enough to ship in the image
    assert {s.kind for s in samples.SAMPLES} == {"comic", "book", "video"}
    # the image takes them: backend/app is copied whole and .dockerignore keeps the NOTICE
    assert "COPY backend/app ./app" in (ROOT / "Dockerfile").read_text()
    assert "!backend/app/samples/NOTICE.md" in (ROOT / ".dockerignore").read_text()
    for name in (".gitignore", ".dockerignore"):
        text = (ROOT / name).read_text()
        assert not re.search(r"^\*?\.(pdf|epub|mp4)$", text, re.M), name


def test_the_wizard_knows_the_sample_kinds():
    """The wizard asks the samples question only for these kinds (frontend setupFlow.ts SAMPLE_KINDS)."""
    flow = (ROOT / "frontend" / "src" / "setupFlow.ts").read_text()
    listed = re.search(r"SAMPLE_KINDS: Kind\[\] = \[([^\]]*)\]", flow).group(1)
    assert set(re.findall(r'"(\w+)"', listed)) == samples.kinds()


def test_setup_status_lists_the_samples(tmp_path):
    out = run_fresh(tmp_path, 'result["status"] = client.get("/api/setup/status").json()')
    assert [s["title"] for s in out["status"]["samples"]] == [s.title for s in samples.SAMPLES]
    assert {"kind", "title", "creators", "year", "dest", "size"} <= set(out["status"]["samples"][0])


def test_finish_with_samples_adds_them_and_the_scan_reads_them(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
body = finish_body(scan_now=False, samples=True)
body["libraries"].append(VIDEO)
r = client.post("/api/setup/finish", json=body, headers=H)
result["finish"] = [r.status_code, r.json()]
result["files"] = files_under(LIB)
run_job(r.json()["samples"]["job_id"])
from app.models import Comic, Publisher, VideoCourse
with session_scope() as db:
    def publisher(c):
        p = db.get(Publisher, c.series.publisher_id) if c.series and c.series.publisher_id else None
        return p.name if p else ""
    result["comics"] = sorted([c.title or "", c.series.name if c.series else "", publisher(c), "",
                               db.get(Library, c.library_id).name] for c in db.query(Comic).all())
    result["videos"] = [[v.title, v.author, db.get(Library, v.library_id).name] for v in db.query(VideoCourse).all()]
result["warnings"] = warnings
''')
    assert out["finish"][0] == 200, out["finish"]
    report = out["finish"][1]["samples"]
    assert report["added"] == ["The Hole Book", "The Time Machine", "Workers Leaving the Lumière Factory"]
    assert report["errors"] == [] and report["skipped"] == [] and report["job_id"]
    assert "Comics/Harper & Brothers/The Hole Book/The Hole Book (1908).pdf" in out["files"]
    assert "Books/H. G. Wells/The Time Machine/h-g-wells_the-time-machine.epub" in out["files"]
    assert ("Videos/Film Pioneers/Early Cinema/1 - The Lumière Brothers/"
            "01 - Workers Leaving the Lumière Factory (1895).mp4") in out["files"]
    by_library = {row[4]: row for row in out["comics"]}
    assert set(by_library) == {"Comics", "Books"}  # read by the scan, into the library of their kind
    assert by_library["Comics"][1] == "The Hole Book" and by_library["Comics"][2] == "Harper & Brothers"
    assert by_library["Books"][0] == "The Time Machine"
    assert [v[2] for v in out["videos"]] == ["Videos"]
    assert not out["warnings"], out["warnings"]


def test_no_samples_writes_nothing(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
body = finish_body(samples=False)
body["libraries"].append(VIDEO)
r = client.post("/api/setup/finish", json=body, headers=H)
result["finish"] = [r.status_code, r.json()]
result["files"] = files_under(LIB)
result["folders"] = sorted(str(p.relative_to(LIB)) for p in LIB.rglob("*") if p.is_dir())
result["queued"] = [q for q in queued if q[1] is not None]
''')
    assert out["finish"][0] == 200 and out["finish"][1]["samples"] is None
    assert out["files"] == []  # not a single file in the libraries, the Dump or the trash
    assert not any("/" in f and not f.startswith("Dump/") for f in out["folders"])  # only the wizard's own folders
    assert [q[0] for q in out["queued"]] == ["scan"]  # no scan_paths of copies


def test_samples_default_is_off(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
body = finish_body()
r = client.post("/api/setup/finish", json=body, headers=H)
result["finish"] = r.json()
result["files"] = files_under(LIB)
''')
    assert out["finish"]["samples"] is None and out["files"] == []


def test_samples_again_add_nothing_and_never_overwrite(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
mine = LIB / "Books" / "H. G. Wells" / "The Time Machine" / "h-g-wells_the-time-machine.epub"
mine.parent.mkdir(parents=True)
mine.write_bytes(b"the user's own file")
r = client.post("/api/setup/finish", json=finish_body(samples=True), headers=H)
result["first"] = r.json()["samples"]
result["mine"] = mine.read_bytes().decode()
from app.services import samples
with session_scope() as db:
    result["again"] = samples.install(db)
result["files"] = files_under(LIB)
''')
    first = out["first"]
    assert first["added"] == ["The Hole Book"]
    assert first["skipped"] == [{"title": "The Time Machine", "kind": "book", "reason": "exists"},
                                {"title": "Workers Leaving the Lumière Factory", "kind": "video", "reason": "no_library"}]
    assert out["mine"] == "the user's own file"  # never overwritten
    again = out["again"]
    assert again["added"] == [] and again["present"] == ["The Hole Book"] and again["job_id"] is None
    assert [s["reason"] for s in again["skipped"]] == ["exists", "no_library"]
    assert out["files"] == ["Books/H. G. Wells/The Time Machine/h-g-wells_the-time-machine.epub",
                            "Comics/Harper & Brothers/The Hole Book/The Hole Book (1908).pdf"]


def test_kind_without_a_library_is_skipped(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
body = finish_body(samples=True)
body["libraries"] = [e for e in body["libraries"] if e["kind"] == "comic"]
r = client.post("/api/setup/finish", json=body, headers=H)
result["samples"] = r.json()["samples"]
result["files"] = files_under(LIB)
result["top"] = sorted(p.name for p in LIB.iterdir())
''')
    assert out["samples"]["added"] == ["The Hole Book"]
    assert {s["kind"] for s in out["samples"]["skipped"]} == {"book", "video"}
    assert out["files"] == ["Comics/Harper & Brothers/The Hole Book/The Hole Book (1908).pdf"]
    assert "Books" not in out["top"] and "Videos" not in out["top"]  # no library folder made for a sample


def test_a_folder_that_cannot_be_written_is_reported(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
locked = LIB / "Comics" / "Harper & Brothers"
locked.mkdir(parents=True)
locked.chmod(0o555)
try:
    r = client.post("/api/setup/finish", json=finish_body(samples=True), headers=H)
    result["finish"] = [r.status_code, r.json()]
    result["inside"] = sorted(p.name for p in locked.iterdir())
finally:
    locked.chmod(0o755)
result["files"] = files_under(LIB)
result["pending"] = setup_state.pending()
result["warnings"] = warnings
''')
    assert out["finish"][0] == 200 and out["pending"] is False  # the setup itself is done
    report = out["finish"][1]["samples"]
    assert [e["title"] for e in report["errors"]] == ["The Hole Book"]
    assert report["errors"][0]["folder"].endswith("Comics/Harper & Brothers/The Hole Book")
    assert report["errors"][0]["error"]
    assert report["added"] == ["The Time Machine"]  # the other kinds still get theirs
    assert out["inside"] == []  # nothing left half-made
    assert out["files"] == ["Books/H. G. Wells/The Time Machine/h-g-wells_the-time-machine.epub"]
    assert any("The Hole Book" in w and "not added" in w for w in out["warnings"])


def test_tour_is_pending_after_a_finish_with_the_tour_until_done(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
r = client.post("/api/setup/finish", json=finish_body(tour=True), headers=H)
result["finish"] = r.status_code
result["before"] = client.get("/api/auth/status").json()["tour_pending"]
result["done"] = client.post("/api/auth/tour/done", headers=H).json()
result["after"] = client.get("/api/auth/status").json()["tour_pending"]
result["again"] = client.post("/api/auth/tour/done", headers=H).status_code
client.post("/api/auth/logout", headers=H)
result["anonymous"] = client.get("/api/auth/status").json()["tour_pending"]
result["anonymous_done"] = client.post("/api/auth/tour/done", headers=H).status_code
''')
    assert out["finish"] == 200
    assert out["before"] is True
    assert out["done"] == {"tour_pending": False} and out["after"] is False and out["again"] == 200
    assert out["anonymous"] is False and out["anonymous_done"] == 401


def test_no_tour_without_the_answer(tmp_path):
    out = run_fresh(tmp_path, SETUP + r'''
r = client.post("/api/setup/finish", json=finish_body(tour=False), headers=H)
result["status"] = client.get("/api/auth/status").json()["tour_pending"]
with session_scope() as db:
    result["stored"] = settings_store.is_stored(db, "_tour_pending")
''')
    assert out["status"] is False and out["stored"] is False


def test_an_installed_instance_gets_no_samples_and_no_tour(tmp_path):
    """An install set up before (an upgrade): no wizard, so no samples question, no tour, nothing written."""
    seed = r'''
from app.db import init_engine, create_schema
init_engine(); create_schema()
from app.security import hash_password
(LIB / "Mine").mkdir(parents=True)
with session_scope() as db:
    db.add(User(username="old", password_hash=hash_password("password123"), is_admin=True))
    db.add(Library(name="Mine", path=str(LIB / "Mine"), kind="comic"))
    db.add(Library(name="Dump", path=str(LIB / "Dump"), kind="comic", is_dump=True, sort_order=99))
'''
    out = run_fresh(tmp_path, r'''
client.post("/api/auth/login", json={"username": "old", "password": "password123"}, headers=H)
result["status"] = client.get("/api/auth/status").json()
result["finish"] = client.post("/api/setup/finish", json={"libraries": [], "samples": True, "tour": True},
                               headers=H).status_code
result["after"] = client.get("/api/auth/status").json()["tour_pending"]
result["files"] = sorted(str(p.relative_to(LIB)) for p in LIB.rglob("*") if p.is_file())
with session_scope() as db:
    result["stored"] = settings_store.is_stored(db, "_tour_pending")
''', seed)
    assert out["status"]["user"]["username"] == "old" and out["status"]["setup_pending"] is False
    assert out["status"]["tour_pending"] is False
    assert out["finish"] == 409  # the wizard's routes are closed: samples can never arrive this way
    assert out["after"] is False and out["stored"] is False
    assert out["files"] == []
