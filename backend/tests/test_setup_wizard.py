"""The first-run setup wizard: app/setup_state.py, api/setup.py, services/setup.py, the "foundry" AI kind.

A fresh install is a fresh database, so those tests run the app in a child process with data and library folders of
their own (the shared test database counts as set up, conftest). Nothing talks to the internet: AI and Ollama servers
are local fake HTTP servers."""

import inspect
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app import install_language, settings_store
from app.services import setup as svc

BACKEND = Path(__file__).resolve().parents[1]

PREAMBLE = r'''
import json, os, sys, threading
from pathlib import Path
from app import jobs, watcher
jobs.start = lambda *a, **kw: None
jobs.stop = lambda *a, **kw: None
watcher.start = lambda *a, **kw: None
queued = []
_enqueue = jobs.enqueue
def spy(job_type, params=None, **kw):
    out = _enqueue(job_type, params, **kw)
    queued.append([job_type, out])
    return out
jobs.enqueue = spy
from fastapi.testclient import TestClient
from app.main import app
from app.db import session_scope
from app.models import Library, User
from app import settings_store, setup_state
H = {"X-Requested-With": "RealLibrary"}
result = {}
LIB = Path(os.environ["RC_LIBRARY_DIR"])
def libraries():
    with session_scope() as db:
        return sorted([l.name, l.path, l.kind, l.is_dump] for l in db.query(Library).all())
'''


def run_fresh(tmp_path: Path, body: str, seed: str = "") -> dict:
    """Runs ``body`` (with ``client`` = a TestClient whose lifespan ran) in a child process on a fresh data folder;
    ``seed`` runs before the app starts (an older install's database). Returns the child's ``result``."""
    env = os.environ | {"RC_DATA_DIR": str(tmp_path / "data"), "RC_LIBRARY_DIR": str(tmp_path / "library"),
                        "RC_WATCH_ENABLED": "false", "PYTHONPATH": str(BACKEND)}
    code = PREAMBLE + seed + "\nwith TestClient(app) as client:\n" + "\n".join(
        "    " + line for line in body.strip("\n").splitlines()) + "\nprint('RESULT' + json.dumps(result))\n"
    proc = subprocess.run([sys.executable, "-c", code], env=env, cwd=BACKEND, capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    line = next(x for x in proc.stdout.splitlines() if x.startswith("RESULT"))
    return json.loads(line[len("RESULT"):])


FINISH = r'''
lib = str(LIB)
def finish_body(**over):
    body = {"libraries": [{"kind": "comic", "name": "Comics", "path": lib + "/Comics", "enabled": True},
                          {"kind": "book", "name": "Books", "path": lib + "/Books", "enabled": True},
                          {"kind": "manga", "name": "Manga", "path": lib + "/Manga", "enabled": False}],
            "dump_path": lib + "/Dump", "trash_path": lib + "/_Trash", "storage_mode": "all_ssd",
            "sources": {"comicvine_auto": False, "isbn_lookup_auto": False, "audiobook_web_covers": True},
            "watch": {"force_polling": True, "poll_seconds": 300}, "allow_registration": True,
            "scan_now": True, "language": "pl"}
    body.update(over)
    return body
'''


# --- fresh install and existing installs ------------------------------------------------------------------------

def test_fresh_install_creates_nothing_and_queues_nothing(tmp_path):
    out = run_fresh(tmp_path, r'''
result["libraries"] = libraries()
result["folders"] = sorted(p.name for p in LIB.iterdir()) if LIB.exists() else []
result["pending"] = setup_state.pending()
result["status"] = client.get("/api/setup/status").json()
result["auth"] = client.get("/api/auth/status").json()["setup_pending"]
result["queued"] = queued
result["direct"] = jobs.enqueue("isbn_lookup")
with session_scope() as db:
    from app.models import Job
    result["jobs"] = db.query(Job).count()
''')
    assert out["libraries"] == []
    assert out["folders"] == []  # no Comics/, Dump/, _Trash/ before the wizard
    assert out["pending"] is True and out["auth"] is True
    assert out["status"]["done"] is False and out["status"]["has_users"] is False
    assert all(job_id is None for _t, job_id in out["queued"])  # whatever bootstrap asked for: nothing queued
    assert out["direct"] is None and out["jobs"] == 0


def test_the_servers_folders_are_told_to_the_administrator_only(tmp_path):
    """The wizard's address answers anybody until it is finished: where the folders are is for the one who runs it."""
    out = run_fresh(tmp_path, r'''
def status(c):
    r = c.get("/api/setup/status")
    return [r.json()["has_users"], r.json()["prefills"], str(LIB) in r.text]
result["before"] = status(client)
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
result["admin"] = status(client)
from fastapi.testclient import TestClient
from app.main import app
result["others"] = status(TestClient(app))
''')
    assert out["before"] == [False, None, False] and out["others"] == [True, None, False]
    assert out["admin"][1]["library_dir"] == str(tmp_path / "library")


def test_existing_install_with_users_is_marked_done_and_untouched(tmp_path):
    seed = r'''
from app.db import init_engine, create_schema
init_engine(); create_schema()
from app.security import hash_password
with session_scope() as db:
    db.add(User(username="old", password_hash=hash_password("password123"), is_admin=True))
    db.add(Library(name="Mine", path=str(LIB / "Mine"), kind="comic"))
    db.add(Library(name="Dump", path=str(LIB / "Dump"), kind="comic", is_dump=True, sort_order=99))
'''
    out = run_fresh(tmp_path, r'''
result["libraries"] = libraries()
result["pending"] = setup_state.pending()
with session_scope() as db:
    result["stored"] = settings_store.get_setting(db, "_setup_done")
result["finish"] = client.post("/api/setup/finish", json={}, headers=H).status_code
result["account"] = client.post("/api/setup/account", json={"username": "xy", "password": "password123"},
                                headers=H).status_code
result["status"] = client.get("/api/setup/status").json()["done"]
''', seed)
    assert out["pending"] is False and out["stored"] is True and out["status"] is True
    names = [row[0] for row in out["libraries"]]
    # no default set (no Comics/Manga); the one-time passes of an older install ran as before (Books, Audiobooks, ...)
    assert "Mine" in names and "Dump" in names and "Comics" not in names and "Manga" not in names
    assert out["account"] == 409
    assert out["finish"] in (401, 409)  # no session: refused either way


def test_existing_install_with_libraries_only_is_marked_done(tmp_path):
    seed = r'''
from app.db import init_engine, create_schema
init_engine(); create_schema()
with session_scope() as db:
    db.add(Library(name="Dump", path=str(LIB / "Dump"), kind="comic", is_dump=True, sort_order=99))
'''
    out = run_fresh(tmp_path, 'result["pending"] = setup_state.pending()', seed)
    assert out["pending"] is False


def test_pending_survives_a_restart_after_the_account(tmp_path):
    """The admin made, the wizard not finished, the app restarted: still the wizard (the stored false wins)."""
    seed = r'''
from app.db import init_engine, create_schema
init_engine(); create_schema()
from app.security import hash_password
with session_scope() as db:
    settings_store.set_setting(db, "_setup_done", False)
    db.add(User(username="admin", password_hash=hash_password("password123"), is_admin=True))
'''
    out = run_fresh(tmp_path, 'result["pending"] = setup_state.pending(); result["libs"] = libraries()', seed)
    assert out["pending"] is True and out["libs"] == []


# --- the wizard's routes ----------------------------------------------------------------------------------------

def test_finish_creates_libraries_settings_and_closes_the_routes(tmp_path):
    out = run_fresh(tmp_path, FINISH + r'''
result["mounts_before"] = client.get("/api/setup/mounts").status_code
r = client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
result["account"] = r.json()
result["second"] = client.post("/api/setup/account", json={"username": "bb", "password": "password123"},
                               headers=H).status_code
m = client.get("/api/setup/mounts").json()
result["mounts"] = sorted(m)
result["check"] = client.post("/api/setup/check-path", json={"path": "relative"}, headers=H).json()
(LIB / "Comic").mkdir(parents=True)
result["suggest"] = client.post("/api/setup/check-path", json={"path": lib, "library_root": lib}, headers=H).json()
r = client.post("/api/setup/finish", json=finish_body(), headers=H)
result["finish"] = [r.status_code, r.json()]
result["libraries"] = libraries()
result["folders"] = sorted(p.name for p in LIB.iterdir())
result["dump_folders"] = sorted(p.name for p in (LIB / "Dump").iterdir())
with session_scope() as db:
    s = settings_store
    result["settings"] = {k: s.get_setting(db, k) for k in ("trash_path", "comicvine_auto", "isbn_lookup_auto",
        "audiobook_web_covers", "watch_force_polling", "watch_poll_seconds", "allow_registration", "auto_ai_language",
        "default_palette", "_setup_done")}
    result["passes"] = s.get_setting(db, "_startup_passes_done")
result["pending"] = setup_state.pending()
result["queued"] = queued
result["again"] = client.post("/api/setup/finish", json=finish_body(), headers=H).status_code
result["mounts_after"] = client.get("/api/setup/mounts").status_code
result["status"] = client.get("/api/setup/status").json()
''')
    assert out["mounts_before"] == 401  # nothing but the account before the admin exists
    assert out["account"]["is_admin"] is True
    assert out["second"] == 409
    assert out["mounts"] == ["data", "disks", "gid", "library", "uid"]
    assert out["check"]["ok"] is False
    assert {"kind": "comic", "name": "Comic", "path": str(tmp_path / "library" / "Comic")} in \
        out["suggest"]["suggestions"]
    assert out["suggest"]["same_fs"] is True
    assert out["finish"][0] == 200, out["finish"]
    lib = str(tmp_path / "library")
    assert out["libraries"] == sorted([["Books", lib + "/Books", "book", False], ["Comics", lib + "/Comics", "comic", False],
                                       ["Dump", lib + "/Dump", "comic", True]])  # Manga was not ticked
    assert {"Books", "Comics", "Dump", "_Trash"} <= set(out["folders"]) and "Manga" not in out["folders"]
    assert "Books" in out["dump_folders"]  # the Dump's kind folders
    assert out["settings"] == {"trash_path": lib + "/_Trash", "comicvine_auto": False, "isbn_lookup_auto": False,
                               "audiobook_web_covers": True, "watch_force_polling": True, "watch_poll_seconds": 300,
                               "allow_registration": True, "auto_ai_language": "pl", "default_palette": "paper",
                               "_setup_done": True}
    assert set(svc.FRESH_INSTALL_PASSES) <= set(out["passes"])
    assert out["pending"] is False
    assert ["scan", 1] in [q for q in out["queued"] if q[1] is not None]  # the scan now, after the setup ended
    assert out["again"] == 409 and out["mounts_after"] == 409
    assert out["status"]["done"] is True and out["status"]["prefills"] is None


def test_finish_validation_and_retry(tmp_path):
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
cases = {
  "relative": finish_body(dump_path="Dump"),
  "overlap": finish_body(libraries=[{"kind": "comic", "name": "A", "path": lib + "/A", "enabled": True},
                                    {"kind": "manga", "name": "B", "path": lib + "/A/B", "enabled": True}]),
  "dump_inside": finish_body(dump_path=lib + "/Comics/Dump"),
  "trash_inside": finish_body(trash_path=lib + "/Comics/_Trash"),
  "none": finish_body(libraries=[]),
  "kind": finish_body(libraries=[{"kind": "nope", "name": "A", "path": lib + "/A"}]),
  "mode": finish_body(storage_mode="fast"),
  "flag": finish_body(sources={"isbn_lookup_auto": "yes"}),
  "provider": finish_body(ai_providers=[{"kind": "nope"}]),
  "root": finish_body(trash_path="/"),
  "palette": finish_body(palette="neon"),
  # refused before anything is made (these made the folders first), or 500s before
  "poll": finish_body(watch={"poll_seconds": "abc"}),
  "polling": finish_body(watch={"force_polling": "yes"}),
  "bogus_provider": finish_body(ai_providers=[{"bogus": 1}]),
  "list_kind": finish_body(ai_providers=[{"kind": ["x"]}]),
  "nul_library": finish_body(libraries=[{"kind": "comic", "name": "A", "path": lib + "/A\x00b"}]),
  "nul_dump": finish_body(dump_path=lib + "/Du\x00mp"),
  "nul_trash": finish_body(trash_path=lib + "/_Tr\x00ash"),
  "no_user": finish_body(trash_path="~nosuchuser-rl-probe/_Trash"),
  "proxy_over_http": finish_body(https="proxy"),
  "disk": finish_body(storage_mode="hdd_with_ssd_cache", reader_cache="/no/such/disk"),
}
codes = {}
for k, b in cases.items():
    r = client.post("/api/setup/finish", json=b, headers=H)
    codes[k] = r.status_code
    if k in ("nul_dump", "no_user", "list_kind"):
        result["detail_" + k] = r.json()["detail"]
result["codes"] = codes
result["after_errors"] = libraries()
result["folders_after_errors"] = sorted(p.name for p in LIB.iterdir()) if LIB.exists() else []
result["pending"] = setup_state.pending()
with session_scope() as db:
    result["stored_after_errors"] = {k: settings_store.is_stored(db, k) for k in (
        "allow_registration", "default_palette", "trash_path", "watch_poll_seconds", "ai_providers", "_setup_done")}
    result["done_after_errors"] = settings_store.get_setting(db, "_setup_done")
# a refusal while the folders are made (Books under a file): the folders made before it go again
LIB.mkdir(parents=True, exist_ok=True)
(LIB / "afile").write_text("x")
r = client.post("/api/setup/finish", json=finish_body(libraries=[
    {"kind": "comic", "name": "Comics", "path": lib + "/Comics", "enabled": True},
    {"kind": "book", "name": "Books", "path": lib + "/afile/Books", "enabled": True}]), headers=H)
result["half_made"] = [r.status_code, sorted(p.name for p in LIB.iterdir()), libraries()]
(LIB / "afile").unlink()
ok = finish_body(scan_now=False, ai_providers=[{"kind": "local", "label": "Ollama", "base_url": "http://x:11434/v1",
                                                "model": "gemma3:4b"}])
r = client.post("/api/setup/finish", json=ok, headers=H)
result["ok"] = [r.status_code, r.json()]
result["libraries"] = libraries()
with session_scope() as db:
    result["tonight"] = bool(settings_store.get_setting(db, jobs.SCAN_TONIGHT))
    result["providers"] = [[p["kind"], p["model"]] for p in settings_store.ai_providers(db)]
result["scans"] = [q for q in queued if q[0] == "scan" and q[1] is not None]
''')
    assert all(code == 400 for code in out["codes"].values()), out["codes"]
    assert out["after_errors"] == [] and out["pending"] is True  # a refused Finish leaves nothing behind
    # ... not on disk either, and no setting is stored
    assert out["folders_after_errors"] == []
    assert out["stored_after_errors"] == {"allow_registration": False, "default_palette": False, "trash_path": False,
                                          "watch_poll_seconds": False, "ai_providers": False,
                                          "_setup_done": True}  # stored false by the first start, still false
    assert out["done_after_errors"] is False
    assert out["detail_nul_dump"] == "Dump: the path contains a character a folder name cannot have"
    assert out["detail_no_user"] == "Trash: use an absolute path (e.g. /library/Comics)"
    assert out["detail_list_kind"] == "Unknown AI provider"
    assert out["half_made"][0] == 400 and out["half_made"][1] == ["afile"] and out["half_made"][2] == []
    assert out["ok"][0] == 200 and out["ok"][1]["scan"] == "tonight"
    assert len(out["libraries"]) == 3
    assert out["tonight"] is True and out["scans"] == []
    assert out["providers"] == [["local", "gemma3:4b"]]


def test_finish_retry_reuses_rows(tmp_path):
    """A retry after a failure late in Finish updates the same rows. One commit at the end, so the
    failed try leaves no rows at all now (and the retry still makes each once)."""
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
real = setup_state.finish
def broken(db):
    raise RuntimeError("boom")
setup_state.finish = broken
try:
    client.post("/api/setup/finish", json=finish_body(), headers=H)
except RuntimeError:
    pass
setup_state.finish = real
result["between"] = len(libraries())
r = client.post("/api/setup/finish", json=finish_body(), headers=H)
result["code"] = r.status_code
result["libraries"] = libraries()
''')
    assert out["between"] == 0
    assert out["code"] == 200
    assert len(out["libraries"]) == 3  # Comics, Books, Dump once each


def test_first_admin_is_atomic(tmp_path):
    out = run_fresh(tmp_path, r'''
import time
from app.security import hash_password as real_hash
def slow_hash(p):
    time.sleep(0.3)  # widens the window between the count and the insert
    return real_hash(p)
import app.api.auth as auth
auth.hash_password = slow_hash
codes = []
def reg(name):
    with TestClient(app) as c:
        codes.append(c.post("/api/auth/register", json={"username": name, "password": "password123"},
                            headers=H).status_code)
threads = [threading.Thread(target=reg, args=(f"user{i}",)) for i in range(3)]
[t.start() for t in threads]
[t.join() for t in threads]
with session_scope() as db:
    result["admins"] = db.query(User).filter(User.is_admin.is_(True)).count()
    result["users"] = db.query(User).count()
result["codes"] = sorted(codes)
''')
    assert out["admins"] == 1 and out["users"] == 1
    assert out["codes"] == [200, 403, 403]


def test_fresh_install_passes_match_bootstrap():
    from app import main

    src = inspect.getsource(main.bootstrap)
    for key in svc.FRESH_INSTALL_PASSES:
        if key in (settings_store.OLD_DEFAULTS_PASS, settings_store.BOOK_TYPES_PASS):  # one call after setup_state.resolve
            assert "settings_store.keep_old_defaults(db)" in src
            continue
        if key == install_language.PASS:  # its own call right after setup_state.resolve too
            assert "install_language.resolve(db, pending)" in src
            continue
        assert f'("{key}",' in src, key


# --- disks ------------------------------------------------------------------------------------------------------

MOUNTS = """overlay / overlay rw 0 0
/dev/sdb1 /library ext4 rw 0 0
//nas/share /collection cifs rw 0 0
nas:/export /nfs nfs4 rw 0 0
/dev/nvme0n1p2 /data ext4 rw 0 0
"""


def test_mount_of_and_network():
    table = svc.read_mounts(MOUNTS)
    assert svc.mount_of("/collection/library/Comics", table)["fstype"] == "cifs"
    assert svc.mount_of("/nfs/x", table)["fstype"] == "nfs4"
    assert svc.mount_of("/library", table)["source"] == "/dev/sdb1"
    root = svc.mount_of("/somewhere/else", table)
    assert root["mount"] == "/" and root["fstype"] == "overlay"
    assert svc.is_network("cifs") and svc.is_network("fuse.sshfs") and not svc.is_network("ext4")


def test_rotational(tmp_path):
    sys_root = tmp_path / "sys"
    (sys_root / "block" / "sda" / "queue").mkdir(parents=True)
    (sys_root / "block" / "sda" / "queue" / "rotational").write_text("1\n")
    (sys_root / "block" / "nvme0n1" / "queue").mkdir(parents=True)
    (sys_root / "block" / "nvme0n1" / "queue" / "rotational").write_text("0\n")
    part = sys_root / "block" / "sda" / "sda1"
    part.mkdir()
    (part / "partition").write_text("1\n")
    (sys_root / "class" / "block").mkdir(parents=True)
    (sys_root / "class" / "block" / "sda1").symlink_to(part)
    (sys_root / "class" / "block" / "nvme0n1").symlink_to(sys_root / "block" / "nvme0n1")
    assert svc.rotational("/dev/sda1", str(sys_root)) == "hdd"
    assert svc.rotational("/dev/nvme0n1", str(sys_root)) == "ssd"
    assert svc.rotational("rpool/data/subvol-999", str(sys_root)) == "unknown"
    assert svc.rotational("/dev/missing", str(sys_root)) == "unknown"


def test_plan_libraries_rules():
    good = [{"kind": "comic", "name": "Comics", "path": "/c/Comics"}]
    plan = svc.plan_libraries(good, "/c/Dump", "/c/_Trash", [])
    assert plan["dump"] == Path("/c/Dump") and plan["libraries"][0]["path"] == Path("/c/Comics")
    with pytest.raises(svc.SetupError):
        svc.plan_libraries(good, "/c/Dump", "/c/_Trash", [("Old", "/c/Comics/Old")])
    assert svc.plan_libraries(good, "/c/Dump", "/c/_Trash", [("Same", "/c/Comics")])  # the same row again: fine
    with pytest.raises(svc.SetupError):
        svc.plan_libraries(good, "/c/Dump", "/c/Dump/_Trash", [])


# --- memory and the local AI configurations ---------------------------------------------------------------------

def _meminfo(tmp_path, total_kb, avail_kb):
    p = tmp_path / "meminfo"
    p.write_text(f"MemTotal:       {total_kb} kB\nMemFree:  1 kB\nMemAvailable:   {avail_kb} kB\n")
    return str(p)


def test_memory_info_without_cgroup_limit(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.max").write_text("max\n")
    out = svc.memory_info(_meminfo(tmp_path, 16 * 1024 * 1024, 10 * 1024 * 1024), str(cg))
    assert out == {"total": 16 * svc.GB, "available": 10 * svc.GB, "limited": False}


def test_memory_info_cgroup_v2_limit(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.max").write_text(str(4 * svc.GB))
    (cg / "memory.current").write_text(str(1 * svc.GB))
    out = svc.memory_info(_meminfo(tmp_path, 64 * 1024 * 1024, 50 * 1024 * 1024), str(cg))
    assert out == {"total": 4 * svc.GB, "available": 3 * svc.GB, "limited": True}


def test_memory_info_cgroup_v1(tmp_path):
    cg = tmp_path / "cg"
    (cg / "memory").mkdir(parents=True)
    (cg / "memory" / "memory.limit_in_bytes").write_text(str(8 * svc.GB))
    (cg / "memory" / "memory.usage_in_bytes").write_text(str(2 * svc.GB))
    out = svc.memory_info(_meminfo(tmp_path, 32 * 1024 * 1024, 30 * 1024 * 1024), str(cg))
    assert out == {"total": 8 * svc.GB, "available": 6 * svc.GB, "limited": True}
    (cg / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712")  # v1's "no limit"
    out = svc.memory_info(_meminfo(tmp_path, 32 * 1024 * 1024, 30 * 1024 * 1024), str(cg))
    assert out["limited"] is False and out["total"] == 32 * svc.GB


@pytest.mark.parametrize("gb, can, marks", [
    (4, False, ["not_supported", "not_supported", "not_supported"]),
    (8, True, ["recommended", "not_supported", "not_supported"]),
    (12, True, ["recommended", "not_supported", "not_supported"]),
    (16, True, ["supported", "recommended", "not_supported"]),
    (24, True, ["supported", "recommended", "not_supported"]),
    (64, True, ["supported", "supported", "recommended"]),
])
def test_local_ai_marking(gb, can, marks):
    out = svc.local_ai_proposals(gb * svc.GB)
    assert out["can_create"] is can
    assert [c["status"] for c in out["configs"]] == marks
    for c in out["configs"]:
        if c["status"] == "not_supported":
            assert f"Needs {c['min_ram_gb']} GB, you have {gb} GB." == c["reason"]
        if c["status"] == "recommended":
            assert f"your {gb} GB" in c["reason"]


def test_local_ai_configs_are_three_fixed_ollama_tags():
    assert [c["id"] for c in svc.LOCAL_AI_CONFIGS] == ["small", "medium", "large"]
    assert [c["model"] for c in svc.LOCAL_AI_CONFIGS] == ["gemma3:4b", "qwen2.5vl:7b", "gemma3:27b"]
    mins = [c["min_ram_gb"] for c in svc.LOCAL_AI_CONFIGS]
    assert mins == sorted(mins)
    doc = (BACKEND.parent / "docs" / "setup.md").read_text()
    for c in svc.LOCAL_AI_CONFIGS:
        assert c["model"] in doc and f"{c['min_ram_gb']} GB" in doc
    assert svc.local_ai_proposals(None)["can_create"] is True


# --- fake HTTP servers: Foundry, Ollama -------------------------------------------------------------------------

class _Fake(BaseHTTPRequestHandler):
    routes: dict = {}
    seen: list = []

    def log_message(self, *a):
        pass

    def _answer(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))  # drain POST before closing the socket
        type(self).seen.append((self.command, self.path, dict(self.headers)))
        found = type(self).routes.get((self.command, self.path))
        if found is None:
            self.send_response(404)
            self.end_headers()
            return
        status, body, ctype = found
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body.encode())

    do_GET = do_POST = _answer


@pytest.fixture
def fake_server():
    handler = type("H", (_Fake,), {"routes": {}, "seen": []})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield handler, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_foundry_urls():
    from app.services import ai

    assert ai.foundry_base_url({"ai_base_url": "https://r.openai.azure.com/"}) == "https://r.openai.azure.com/openai/v1"
    assert ai.foundry_base_url({"ai_base_url": "https://r.services.ai.azure.com/openai"}) == \
        "https://r.services.ai.azure.com/openai/v1"
    assert ai.foundry_base_url({"ai_base_url": "https://r.openai.azure.com/openai/v1/"}) == \
        "https://r.openai.azure.com/openai/v1"
    with pytest.raises(ai.ProviderUnavailable):
        ai.foundry_base_url({"ai_base_url": ""})
    assert ai.auth_headers({"ai_provider": "foundry", "ai_api_key": "k"}) == {"api-key": "k"}
    assert ai.auth_headers({"ai_provider": "openai", "ai_api_key": "k"}) == {"Authorization": "Bearer k"}


def test_foundry_models_and_chat_through_the_fake_server(fake_server):
    from app.services import ai

    handler, url = fake_server
    handler.routes[("GET", "/openai/v1/models")] = (200, json.dumps({"data": [{"id": "gpt-5-mini"}]}),
                                                    "application/json")
    answer = {"choices": [{"message": {"content": json.dumps({"series": "X"})}, "finish_reason": "stop"}]}
    handler.routes[("POST", "/openai/v1/chat/completions")] = (200, json.dumps(answer), "application/json")
    assert svc.test_ai("foundry", url, "secret", "") == ["gpt-5-mini"]  # unsaved config, as the wizard tests it
    settings = {"ai_provider": "foundry", "ai_base_url": url, "ai_api_key": "secret", "ai_model": "my-deployment"}
    assert ai._send(settings, "prompt", None)["series"] == "X"
    for _method, _path, headers in handler.seen:
        assert headers.get("api-key") == "secret" and "Authorization" not in headers
    post = [s for s in handler.seen if s[0] == "POST"]
    assert post and post[0][1] == "/openai/v1/chat/completions"


def test_foundry_saved_provider_lists_models(fake_server):
    from app import settings_store
    from app.api import admin
    from app.db import session_scope

    handler, url = fake_server
    handler.routes[("GET", "/openai/v1/models")] = (200, json.dumps({"data": [{"id": "dep-a"}, {"id": "dep-b"}]}),
                                                    "application/json")
    with session_scope() as db:
        old = settings_store.get_setting(db, "ai_providers")
        try:
            settings_store.save_ai_providers(db, [{"id": "foundry-t", "kind": "foundry", "base_url": url,
                                                   "api_key": "k2", "model": "dep-a"}])
            saved = settings_store.public_ai_providers(db)[0]
            assert saved["kind"] == "foundry" and saved["has_key"] and saved["web_search"] is False
            assert admin.ai_models("foundry-t", db, None) == {"models": ["dep-a", "dep-b"]}
        finally:
            settings_store.set_setting(db, "ai_providers", old)
            db.commit()


def test_ai_test_unsaved_errors(fake_server):
    from app.services.ai import AIError

    handler, url = fake_server
    handler.routes[("GET", "/v1/models")] = (401, "{}", "application/json")
    with pytest.raises(AIError, match="rejected"):
        svc.test_ai("openai", url + "/v1", "bad")
    with pytest.raises(AIError):
        svc.test_ai("nope")
    handler.routes[("GET", "/v1/models")] = (200, json.dumps({"data": [{"id": "llama"}]}), "application/json")
    assert svc.test_ai("local", url) == ["llama"]  # a bare address gets /v1


def test_ollama_status_and_pull(fake_server):
    handler, url = fake_server
    handler.routes[("GET", "/api/version")] = (200, '{"version": "0.12.0"}', "application/json")
    handler.routes[("GET", "/api/tags")] = (200, '{"models": [{"name": "gemma3:4b"}]}', "application/json")
    lines = [{"status": "pulling manifest"},
             {"status": "pulling abc", "digest": "abc", "total": 100, "completed": 40},
             {"status": "pulling abc", "digest": "abc", "total": 100, "completed": 100},
             {"status": "verifying sha256 digest"}, {"status": "success"}]
    handler.routes[("POST", "/api/pull")] = (200, "\n".join(json.dumps(x) for x in lines) + "\n",
                                             "application/x-ndjson")
    status = svc.ollama_status(url + "/v1")
    assert status == {"reachable": True, "version": "0.12.0", "models": ["gemma3:4b"], "error": None}
    out = svc.pull_model(url + "/v1", "gemma3:4b")
    assert out["state"] == "done" and out["completed"] == 0 or out["state"] == "done"
    sent = [s for s in handler.seen if s[0] == "POST"]
    assert sent[-1][1] == "/api/pull"

    handler.routes[("POST", "/api/pull")] = (200, json.dumps({"error": "pull model manifest: file does not exist"})
                                             + "\n", "application/x-ndjson")
    out = svc.pull_model(url, "gemma3:4b")
    assert out["state"] == "error" and "does not exist" in out["error"]
    assert svc.ollama_status("http://127.0.0.1:9")["reachable"] is False


def test_ollama_pull_progress_is_kept(fake_server, monkeypatch):
    """The progress the wizard polls: the last line's numbers while it runs."""
    handler, url = fake_server
    seen = []
    real = svc._set_pull

    def spy(**values):
        real(**values)
        seen.append(svc.pull_state())

    monkeypatch.setattr(svc, "_set_pull", spy)
    lines = [{"status": "pulling abc", "total": 200, "completed": 50}, {"status": "success"}]
    handler.routes[("POST", "/api/pull")] = (200, "\n".join(json.dumps(x) for x in lines), "application/x-ndjson")
    svc.pull_model(url, "qwen2.5vl:7b")
    assert any(s["completed"] == 50 and s["total"] == 200 and s["state"] == "running" for s in seen)
    assert seen[-1]["state"] == "done" and seen[-1]["model"] == "qwen2.5vl:7b"


# --- OpenRouter (kind "openrouter") -----------------------------------------------------------------------------

OR_MODELS = {"data": [
    {"id": "openai/gpt-5-mini", "name": "GPT-5 mini", "context_length": 400000,
     "architecture": {"input_modalities": ["text", "image"]},
     "pricing": {"prompt": "0.00000025", "completion": "0.000002", "web_search": "0.01"}},
    {"id": "meta-llama/llama-4-scout:free", "name": "Llama 4 Scout (free)", "context_length": 128000,
     "architecture": {"input_modalities": ["text"]}, "pricing": {"prompt": "0", "completion": "0"}},
    {"name": "no id: skipped"},
]}


def _or_settings(url, **over):
    return {"ai_provider": "openrouter", "ai_api_key": "or-key", "ai_model": "openai/gpt-5-mini",
            "_openrouter_url": url + "/api/v1", "_provider_id": "or-test"} | over


def test_openrouter_model_list(fake_server):
    from app.services import ai

    handler, url = fake_server
    handler.routes[("GET", "/api/v1/models")] = (200, json.dumps(OR_MODELS), "application/json")
    handler.routes[("GET", "/api/v1/key")] = (200, '{"data": {"is_free_tier": true}}', "application/json")
    models = ai.openrouter_models(_or_settings(url))
    assert [m["id"] for m in models] == ["meta-llama/llama-4-scout:free", "openai/gpt-5-mini"]
    free, paid = models
    assert free["free"] is True and free["image"] is False and free["input_per_m"] == 0
    assert paid == {"id": "openai/gpt-5-mini", "name": "GPT-5 mini", "context_length": 400000, "input_per_m": 0.25,
                    "output_per_m": 2.0, "image": True, "free": False, "web_search_price": 0.01}
    assert ai.list_models(_or_settings(url)) == ["meta-llama/llama-4-scout:free", "openai/gpt-5-mini"]
    for _m, _p, headers in handler.seen:  # the app's name only, never an address of the user
        assert headers.get("X-Title") == "RealLibrary" and "HTTP-Referer" not in headers
        assert headers.get("Authorization") == "Bearer or-key"
    handler.routes[("GET", "/api/v1/key")] = (401, "{}", "application/json")
    with pytest.raises(ai.AIError, match="rejected"):
        ai.openrouter_models(_or_settings(url))


def test_openrouter_chat_records_reported_cost(fake_server, monkeypatch):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import AiUsage
    from app.services import ai, ai_usage

    handler, url = fake_server
    answer = {"choices": [{"message": {"content": '{"series": "Saga"}'}, "finish_reason": "stop"}],
              "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.00042}}
    handler.routes[("POST", "/api/v1/chat/completions")] = (200, json.dumps(answer), "application/json")
    settings = _or_settings(url, _provider_id="or-cost-test")
    assert ai._send(settings, "prompt", None)["series"] == "Saga"
    ai_usage.record(settings, "openai", answer["usage"], ok=True)
    with session_scope() as db:
        row = db.scalars(select(AiUsage).where(AiUsage.provider_id == "or-cost-test")).all()[-1]
        assert row.cost == pytest.approx(0.00042) and row.currency == "USD" and row.input_tokens == 100
    assert ai_usage.provider_cost({"ai_provider": "openai"}, {"cost": 1.0}) is None


def test_openrouter_web_search_request_shape(fake_server):
    from app.services import web_search

    handler, url = fake_server
    answer = {"choices": [{"message": {"content": '{"publisher": "Image Comics"}', "annotations": [
        {"type": "url_citation", "url_citation": {"url": "https://example.org/saga", "title": "Saga",
                                                  "start_index": 0, "end_index": 5}}]}}],
              "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.02}}
    handler.routes[("POST", "/api/v1/chat/completions")] = (200, json.dumps(answer), "application/json")
    text, sources, searches = web_search.call(_or_settings(url, _provider_id="or-web"), "Who publishes Saga?",
                                              "Answer.", {"type": "object"})
    assert searches == 1 and sources == [{"url": "https://example.org/saga", "title": "Saga"}]
    assert "Image Comics" in text
    import http.client  # noqa: F401  (the fake server keeps the request headers, not the body: check the shape below)
    assert web_search.OPENROUTER_PLUGIN == {"id": "web", "max_results": 5}
    assert web_search.test(_or_settings(url, _provider_id="or-web")) == (True, None)


def test_openrouter_web_search_body(monkeypatch):
    from app.services import web_search

    sent = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.update(url=url, body=json, headers=headers)
        return Resp()

    monkeypatch.setattr(web_search.httpx, "post", fake_post)
    web_search._openrouter({"ai_provider": "openrouter", "ai_api_key": "k", "ai_model": "x/y"}, "q", "sys",
                           {"type": "object"})
    assert sent["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert sent["body"]["plugins"] == [{"id": "web", "max_results": 5}] and sent["body"]["model"] == "x/y"
    assert sent["body"]["messages"][-1] == {"role": "user", "content": "q"}
    assert "JSON" in sent["body"]["messages"][0]["content"]


def test_openrouter_migration_keeps_the_provider():
    from app import settings_store
    from app.db import session_scope

    with session_scope() as db:
        old = settings_store.get_setting(db, "ai_providers")
        try:
            settings_store.set_setting(db, "ai_providers", [
                {"id": "or1", "kind": "openai", "label": "OR", "api_key": "k", "model": "a/b",
                 "base_url": "https://openrouter.ai/api/v1", "enabled": True, "send_cover": False,
                 "web_search": True, "web_search_ok": False},
                {"id": "oa", "kind": "openai", "label": "OpenAI", "api_key": "k2", "model": "m", "base_url": ""}])
            assert settings_store.migrate_openrouter(db) == 1
            first, second = settings_store.get_setting(db, "ai_providers")
            assert first == {"id": "or1", "kind": "openrouter", "label": "OR", "api_key": "k", "model": "a/b",
                             "base_url": "", "enabled": True, "send_cover": False, "web_search": False}
            assert second["kind"] == "openai"
            assert settings_store.migrate_openrouter(db) == 0  # every start: nothing more
            assert settings_store.provider_settings(db, "or1")["ai_provider"] == "openrouter"
        finally:
            settings_store.set_setting(db, "ai_providers", old)
            db.commit()


def test_default_palette_setting():
    from fastapi import HTTPException

    from app import settings_store
    from app.api import admin, auth
    from app.db import session_scope

    with session_scope() as db:
        assert auth.auth_status(db, None)["default_palette"] == "paper"
        assert "default_palette" in settings_store.PUBLIC_KEYS
        with pytest.raises(HTTPException):
            admin.put_settings({"default_palette": "neon"}, db, None)
        try:
            admin.put_settings({"default_palette": "dusk"}, db, None)
            assert auth.auth_status(db, None)["default_palette"] == "dusk"
            assert auth.auth_status(db, None)["setup_pending"] is False
        finally:
            settings_store.set_setting(db, "default_palette", "paper")
            db.commit()


# --- phase 2: the external web search and the Extras -------------------------------------------------

def test_finish_saves_the_web_search_and_the_extras(tmp_path):
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
result["status"] = client.get("/api/setup/status").json()["prefills"]
result["ws_off"] = client.post("/api/setup/web-search/test", json={"kind": "off"}, headers=H).json()
result["ws_bad"] = client.post("/api/setup/web-search/test", json={"kind": "searxng", "url": "nope"}, headers=H).json()
result["smtp_bad"] = client.post("/api/setup/smtp/test", json={"smtp": {"host": "mail.example.org", "port": 99999},
                                                              "to": "me@example.org"}, headers=H).status_code
# a refused Finish (a bad OCR language) creates nothing
r = client.post("/api/setup/finish", json=finish_body(ocr_langs="english!"), headers=H)
result["bad_ocr"] = [r.status_code, libraries()]
r = client.post("/api/setup/finish", json=finish_body(https="sideways"), headers=H)
result["bad_https"] = r.status_code
body = finish_body(
    ai_providers=[{"kind": "local", "label": "Local model", "model": "m", "base_url": "http://127.0.0.1:9/v1",
                   "web_search_mode": "external"}],
    web_search={"kind": "brave", "api_key": "brave-secret-key-77", "max_results": 4},
    https="proxy", backups={"auto_backup_days": 3, "backup_keep": 5}, ocr_langs="eng+jpn",
    smtp={"host": "mail.example.org", "port": 465, "security": "ssl", "user": "me", "password": "smtp-secret-9",
          "from_addr": "me@example.org"})
# "behind an HTTPS proxy" over plain http is refused (nobody could sign in afterwards) ...
r = client.post("/api/setup/finish", json=body, headers=H)
result["plain_http"] = [r.status_code, r.json()["detail"], libraries(), sorted(p.name for p in LIB.iterdir())
                        if LIB.exists() else []]
# ... and accepted when a proxy in front says HTTPS
r = client.post("/api/setup/finish", json=body, headers=H | {"X-Forwarded-Proto": "https"})
result["finish"] = [r.status_code, r.json()]
with session_scope() as db:
    s = settings_store
    result["settings"] = {k: s.get_setting(db, k) for k in ("cookie_secure", "auto_backup_days", "backup_keep",
                                                             "ocr_langs", "web_search_external", "send_smtp")}
    chosen = s.provider_settings(db, None)
    result["provider"] = [chosen["_web_search_mode"], bool(chosen["_web_search"])]
result["admin_settings"] = client.get("/api/admin/settings").text
result["admin_smtp"] = client.get("/api/admin/smtp").json()
''')
    p = out["status"]
    assert p["ocr_available"] and p["auto_backup_days"] == 7 and p["backup_keep"] == 10 and p["https_port"] == 8443
    assert out["ws_off"]["ok"] is False and out["ws_bad"]["ok"] is False and "SearXNG address" in out["ws_bad"]["error"]
    assert out["smtp_bad"] == 400
    assert out["bad_ocr"] == [400, []] and out["bad_https"] == 400
    from app.api.admin import COOKIE_SECURE_NEEDS_HTTPS

    assert out["plain_http"] == [400, COOKIE_SECURE_NEEDS_HTTPS, [], []]
    assert out["finish"][0] == 200, out["finish"]
    assert out["finish"][1]["https"] is None
    s = out["settings"]
    assert s["cookie_secure"] is True and s["auto_backup_days"] == 3 and s["backup_keep"] == 5 and s["ocr_langs"] == "eng+jpn"
    assert s["web_search_external"] == {"kind": "brave", "url": "", "api_key": "brave-secret-key-77", "max_results": 4}
    assert s["send_smtp"]["password"] == "smtp-secret-9" and s["send_smtp"]["port"] == 465
    assert out["provider"] == ["external", True]
    assert "brave-secret-key-77" not in out["admin_settings"] and "smtp-secret-9" not in out["admin_settings"]
    assert out["admin_smtp"]["password_set"] is True and "password" not in out["admin_smtp"]


def test_finish_with_the_apps_own_certificate(tmp_path):
    out = run_fresh(tmp_path, FINISH + r'''
from app import tls
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
r = client.post("/api/setup/finish", json=finish_body(https="self_signed"), headers=H)
result["finish"] = [r.status_code, r.json()]
result["enabled"] = tls.enabled()
result["cert"] = tls.has_certificate()
result["names"] = (tls.info() or {}).get("names")
''')
    assert out["finish"][0] == 200, out["finish"]
    https = out["finish"][1]["https"]
    assert https["restarting"] is False and https["url"].startswith("https://")  # not under app.serve here
    assert out["enabled"] is True and out["cert"] is True
    assert "localhost" in out["names"] or "testserver" in out["names"]


def test_ocr_languages_from_tesseract_or_the_image():
    class Proc:
        stdout = 'List of available languages in "/usr/share/tesseract-ocr/5/tessdata/" (4):\neng\njpn\nosd\npol\n'

    assert svc.ocr_languages(run=lambda *a, **kw: Proc()) == ["eng", "jpn", "pol"]

    def missing(*a, **kw):
        raise FileNotFoundError("tesseract")

    assert svc.ocr_languages(run=missing) == ["eng", "pol", "jpn"]


def test_the_cookie_is_secure_when_the_setting_says_so(monkeypatch):
    from fastapi.testclient import TestClient

    from app import settings_store
    from app.db import session_scope
    from app.main import app
    from app.models import User
    from app.security import hash_password

    with session_scope() as db:
        if not db.query(User).filter_by(username="cookie-user").first():
            db.add(User(username="cookie-user", password_hash=hash_password("password123"), is_admin=False))
        settings_store.set_setting(db, "cookie_secure", False)
    request_cleanup_user("cookie-user")
    try:
        with TestClient(app) as client:
            h = {"X-Requested-With": "RealLibrary"}
            r = client.post("/api/auth/login", json={"username": "cookie-user", "password": "password123"}, headers=h)
            assert r.status_code == 200 and "secure" not in r.headers["set-cookie"].lower()
            with session_scope() as db:
                settings_store.set_setting(db, "cookie_secure", True)
            r = client.post("/api/auth/login", json={"username": "cookie-user", "password": "password123"}, headers=h)
            assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "cookie_secure", False)



# --- more checks --------------------------------------------------------------------------------------

def request_cleanup_user(username: str) -> None:
    """The user (and its sign-ins) leaves the shared test database when the test ends ("cookie-user" stayed)."""
    from sqlalchemy import delete, select

    from app.db import session_scope
    from app.models import AuthSession, User

    def drop():
        with session_scope() as db:
            uid = db.scalar(select(User.id).where(User.username == username))
            if uid is not None:
                db.execute(delete(AuthSession).where(AuthSession.user_id == uid))
                db.execute(delete(User).where(User.id == uid))

    _CLEANUPS.append(drop)


_CLEANUPS: list = []


@pytest.fixture(autouse=True)
def _run_cleanups():
    yield
    while _CLEANUPS:
        _CLEANUPS.pop()()


def test_cookie_user_is_gone_after_the_cookie_test():
    """Runs after test_the_cookie_is_secure_when_the_setting_says_so (file order): the user it made was removed."""
    from app.db import session_scope
    from app.models import User

    with session_scope() as db:
        assert db.query(User).filter_by(username="cookie-user").first() is None


def _request(scheme: str = "http", headers: dict | None = None):
    from starlette.requests import Request

    return Request({"type": "http", "scheme": scheme, "method": "PUT", "path": "/api/admin/settings",
                    "query_string": b"", "server": ("testserver", 443 if scheme == "https" else 80),
                    "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]})


def test_https_hint():
    from app.api.admin import https_hint

    assert https_hint(_request("https"))
    assert https_hint(_request(headers={"X-Forwarded-Proto": "https"}))
    assert https_hint(_request(headers={"X-Forwarded-Proto": "https, http"}))
    assert https_hint(_request(headers={"Forwarded": "for=192.0.2.1;proto=https;by=203.0.113.4"}))
    assert https_hint(_request(headers={"Forwarded": 'for="[2001:db8::1]";Proto="HTTPS"'}))
    assert not https_hint(_request())
    assert not https_hint(_request(headers={"X-Forwarded-Proto": "http"}))
    assert not https_hint(_request(headers={"Forwarded": "for=192.0.2.1;proto=http"}))
    assert not https_hint(_request(headers={"Forwarded": "for=192.0.2.1;proto=httpsx"}))


def test_cookie_secure_cannot_be_switched_on_over_plain_http():
    """Regression: on over plain http, every later sign-in failed (the browser drops a Secure cookie on http)."""
    from fastapi import HTTPException

    from app import settings_store
    from app.api import admin
    from app.db import session_scope

    def stored(db):
        db.expire_all()
        return settings_store.get_setting(db, "cookie_secure")

    with session_scope() as db:
        settings_store.set_setting(db, "cookie_secure", False)
    try:
        with session_scope() as db:
            with pytest.raises(HTTPException) as exc:
                admin.put_settings({"cookie_secure": True}, db, None, _request())
            assert exc.value.status_code == 400 and exc.value.detail == admin.COOKIE_SECURE_NEEDS_HTTPS
            db.rollback()
            assert stored(db) is False
            admin.put_settings({"cookie_secure": True}, db, None, _request(headers={"X-Forwarded-Proto": "https"}))
            assert stored(db) is True
            admin.put_settings({"cookie_secure": True}, db, None, _request())  # kept on: fine over http
            admin.put_settings({"cookie_secure": False}, db, None, _request())  # switched off: always
            assert stored(db) is False
            admin.put_settings({"cookie_secure": True}, db, None, _request("https"))
            assert stored(db) is True
            admin.put_settings({"cookie_secure": False}, db, None, _request())
            admin.put_settings({"cookie_secure": True}, db, None,
                               _request(headers={"Forwarded": "for=192.0.2.1;proto=https"}))
            assert stored(db) is True
            admin.put_settings({"cookie_secure": False}, db, None)  # code without a request: not checked
            admin.put_settings({"cookie_secure": True}, db, None)
            assert stored(db) is True
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "cookie_secure", False)


def test_cookie_secure_guard_through_the_route():
    """The route gets the request (FastAPI fills ``request``) and answers 400 / 200."""
    from fastapi.testclient import TestClient

    from app import settings_store
    from app.api.admin import COOKIE_SECURE_NEEDS_HTTPS
    from app.db import session_scope
    from app.main import app
    from app.models import User
    from app.security import hash_password

    with session_scope() as db:
        if not db.query(User).filter_by(username="probe-secure-admin").first():
            db.add(User(username="probe-secure-admin", password_hash=hash_password("probe-pass-123"), is_admin=True))
        settings_store.set_setting(db, "cookie_secure", False)
    request_cleanup_user("probe-secure-admin")
    h = {"X-Requested-With": "RealLibrary"}
    try:
        with TestClient(app) as client:
            assert client.post("/api/auth/login", json={"username": "probe-secure-admin", "password": "probe-pass-123"},
                               headers=h).status_code == 200
            r = client.put("/api/admin/settings", json={"cookie_secure": True}, headers=h)
            assert r.status_code == 400 and r.json()["detail"] == COOKIE_SECURE_NEEDS_HTTPS
            r = client.put("/api/admin/settings", json={"cookie_secure": True}, headers=h | {"X-Forwarded-Proto": "https"})
            assert r.status_code == 200
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "cookie_secure", False)


def test_concurrent_finish_calls_are_serialized(tmp_path):
    """Regression: four Finish calls at once gave [200, 409, 409, 500]; now one wins and the others get 409."""
    out = run_fresh(tmp_path, FINISH + r'''
import time
from app.services import setup as S
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
real = S.make_folders
def slow(*a, **kw):
    time.sleep(0.3)  # widens the window between the checks and the commit
    return real(*a, **kw)
S.make_folders = slow
codes = []
def go():
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "password123"}, headers=H)
        codes.append(c.post("/api/setup/finish", json=finish_body(), headers=H).status_code)
threads = [threading.Thread(target=go) for _ in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
result["codes"] = sorted(codes)
result["libraries"] = libraries()
''')
    assert out["codes"] == [200, 409, 409, 409]
    assert len(out["libraries"]) == 3


def test_failed_commit_leaves_setup_pending_and_nothing_made(tmp_path):
    """Regression: the memory flag said "done" before the commit; a failing commit left memory done and the database
    pending. Now memory follows the commit, and the folders of the failed try go again."""
    out = run_fresh(tmp_path, FINISH + r'''
from sqlalchemy.orm import Session as S_
from app.services import setup as S
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
real_commit = S_.commit
state = {"fail": False}
def commit(self):
    if state["fail"]:
        state["fail"] = False
        raise RuntimeError("disk full")
    return real_commit(self)
S_.commit = commit
real_mf = S.make_folders
def mf(*a, **kw):
    out = real_mf(*a, **kw)
    state["fail"] = True  # the Finish's own commit, right after the folders, fails
    return out
S.make_folders = mf
try:
    client.post("/api/setup/finish", json=finish_body(), headers=H)
    result["raised"] = False
except RuntimeError:
    result["raised"] = True
S_.commit = real_commit
S.make_folders = real_mf
result["pending"] = setup_state.pending()
result["libraries"] = libraries()
result["folders"] = sorted(p.name for p in LIB.iterdir()) if LIB.exists() else []
with session_scope() as db:
    result["done"] = settings_store.get_setting(db, "_setup_done")
    result["registration_stored"] = settings_store.is_stored(db, "allow_registration")
result["status"] = client.get("/api/setup/status").json()["done"]
r = client.post("/api/setup/finish", json=finish_body(), headers=H)
result["retry"] = r.status_code
''')
    assert out["raised"] is True
    assert out["pending"] is True and out["done"] is False and out["status"] is False
    assert out["libraries"] == [] and out["folders"] == []
    assert out["registration_stored"] is False  # registration not opened by a half-finished Finish
    assert out["retry"] == 200


def test_finish_flag_in_memory_waits_for_the_commit(monkeypatch):
    from app import setup_state

    monkeypatch.setattr(setup_state, "_pending", True)
    stored = {}
    monkeypatch.setattr("app.settings_store.set_setting", lambda db, k, v: stored.update({k: v}))
    setup_state.finish(object())
    assert stored == {"_setup_done": True} and setup_state.pending() is True


def test_fresh_install_logs_no_queued_pass(tmp_path):
    """Regression: "the one-time pass is queued" was logged on a fresh instance, where nothing is queued."""
    seed = r'''
import logging
lines = []
class Keep(logging.Handler):
    def emit(self, record):
        lines.append(record.getMessage())
logging.getLogger("reallibrary").addHandler(Keep())
'''
    out = run_fresh(tmp_path, 'result["lines"] = lines', seed)
    assert out["lines"], "no log line kept"
    assert not [x for x in out["lines"] if "queued (job" in x or "again once with the current rules" in x]


def test_check_path_problems(tmp_path):
    a_file = tmp_path / "a-file"
    a_file.write_text("x")
    out = svc.check_path(str(a_file))
    assert out["ok"] is False and out["problem"] == svc.NOT_A_FOLDER == "This is a file, not a folder"
    out = svc.check_path(str(a_file / "below"))
    assert out["ok"] is False and out["problem"] == svc.CANNOT_CREATE
    assert svc.check_path(str(tmp_path / "new" / "deeper"))["ok"] is True  # creatable: fine
    assert svc.check_path(str(tmp_path))["ok"] is True
    assert svc.check_path("/a\x00b") == {"ok": False, "problem": svc.BAD_CHARACTER}
    assert svc.check_path("~nosuchuser-rl-probe/x") == {"ok": False, "problem": svc.ABSOLUTE_PATH}
    assert svc.check_path(str(tmp_path), "/x\x00y")["same_fs"] is None
    assert svc.check_path(str(tmp_path), "~nosuchuser-rl-probe")["same_fs"] is None
    if os.geteuid() != 0:  # root may write anywhere
        locked = tmp_path / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            out = svc.check_path(str(locked / "Comics"))
            assert out["ok"] is False and out["problem"] == svc.CANNOT_CREATE
            assert out["exists"] is False and out["writable"] is False  # the rest of the shape stays
            locked.chmod(0o000)  # not even readable: exists() raised PermissionError (a 500)
            out = svc.check_path(str(locked / "inner" / "Comics"))
            assert out["ok"] is False and out["problem"] == svc.CANNOT_CREATE
        finally:
            locked.chmod(0o700)


def test_plan_libraries_bad_paths_are_setup_errors():
    good = [{"kind": "comic", "name": "Comics", "path": "/c/Comics"}]
    with pytest.raises(svc.SetupError, match="character"):
        svc.plan_libraries(good, "/c/Du\x00mp", "/c/_Trash", [])
    with pytest.raises(svc.SetupError, match="absolute"):
        svc.plan_libraries(good, "/c/Dump", "~nosuchuser-rl-probe/_Trash", [])
    with pytest.raises(svc.SetupError, match="character"):
        svc.plan_libraries([{"kind": "comic", "name": "C", "path": "/c/\x00"}], "/c/Dump", "/c/_Trash", [])


def test_ai_provider_kind_must_be_text():
    from app import settings_store
    from app.db import session_scope

    with session_scope() as db:
        for bad in (["x"], {"a": 1}, 3, None):
            with pytest.raises(ValueError, match="Unknown AI provider"):
                settings_store.checked_ai_providers(db, [{"kind": bad}])
        with pytest.raises(ValueError):
            settings_store.save_ai_providers(db, [{"kind": ["x"]}])


def test_trash_path_problem_bad_paths():
    from app import settings_store
    from app.db import session_scope

    with session_scope() as db:
        assert "absolute" in settings_store.trash_path_problem(db, "/x\x00y")
        assert "absolute" in settings_store.trash_path_problem(db, "~nosuchuser-rl-probe/_Trash")


def test_ocr_languages_are_asked_once(monkeypatch):
    import subprocess

    calls = []

    class Proc:
        stdout = "List of available languages (2):\neng\npol\n"

    def fake_run(*a, **kw):
        calls.append(a)
        return Proc()

    monkeypatch.setattr(svc, "_ocr_cache", None)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert svc.ocr_languages() == ["eng", "pol"]
    assert svc.ocr_languages() == ["eng", "pol"]
    assert len(calls) == 1
    assert svc.ocr_languages(run=fake_run) == ["eng", "pol"] and len(calls) == 2  # tests' own run: not cached


def test_ollama_pull_stall_ends_in_an_error(monkeypatch):
    """Regression: no timeout, so a dead connection stayed "running" for ever."""
    import time
    from http.server import ThreadingHTTPServer

    class Stall(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            self.wfile.write(b'{"status": "pulling manifest"}\n')
            self.wfile.flush()
            time.sleep(3)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stall)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(svc, "PULL_READ_TIMEOUT", 0.5)
    try:
        started = time.monotonic()
        out = svc.pull_model(f"http://127.0.0.1:{server.server_port}", "gemma3:4b")
        assert out["state"] == "error" and time.monotonic() - started < 2.5
    finally:
        server.shutdown()


def test_start_pull_of_another_model_while_one_runs(monkeypatch):
    monkeypatch.setattr(svc, "_pull", {"state": "running", "model": "gemma3:4b", "url": "http://o:11434",
                                       "status": "pulling", "completed": 1, "total": 2, "error": None})
    assert svc.start_pull("http://o:11434/v1", "gemma3:4b")["completed"] == 1  # the same one: its state
    with pytest.raises(svc.PullBusy, match="Another model"):
        svc.start_pull("http://o:11434", "qwen2.5vl:7b")
    with pytest.raises(svc.PullBusy):
        svc.start_pull("http://other:11434", "gemma3:4b")
    assert svc.pull_state()["model"] == "gemma3:4b"


def test_openai_compatible_402_moves_to_the_next_provider(fake_server):
    from app.services import ai

    handler, url = fake_server
    handler.routes[("POST", "/api/v1/chat/completions")] = (402, '{"error": {"message": "Insufficient credits"}}',
                                                           "application/json")
    with pytest.raises(ai.ProviderUnavailable, match="not enough credits"):
        ai._openai_compatible(_or_settings(url), "prompt", None, local=False)
    handler.routes[("POST", "/v1/chat/completions")] = (402, "{}", "application/json")
    with pytest.raises(ai.ProviderUnavailable, match="402"):
        ai._openai_compatible({"ai_provider": "openai", "ai_base_url": url + "/v1", "ai_api_key": "k", "ai_model": "m"},
                              "prompt", None, local=False)


def test_openrouter_model_list_odd_entries(fake_server):
    from app.services import ai

    handler, url = fake_server
    data = {"data": [
        {"id": "openrouter/auto", "name": "Auto Router", "pricing": {"prompt": "-1", "completion": "-1"}},
        {"id": 12345, "name": "a number id: skipped"},
        {"id": "x/nan", "pricing": {"prompt": "NaN", "completion": "inf", "web_search": "-1"},
         "architecture": {"input_modalities": "image"}},
        {"id": "x/free:free", "pricing": {"prompt": "0", "completion": "0"}},
    ]}
    handler.routes[("GET", "/api/v1/models")] = (200, json.dumps(data), "application/json")
    models = {m["id"]: m for m in ai.openrouter_models(_or_settings(url, ai_api_key=""))}
    assert sorted(models) == ["openrouter/auto", "x/free:free", "x/nan"]
    auto = models["openrouter/auto"]
    assert auto["input_per_m"] is None and auto["output_per_m"] is None and auto["free"] is False
    assert models["x/nan"]["input_per_m"] is None and models["x/nan"]["web_search_price"] is None
    assert models["x/nan"]["image"] is False  # not a list: no image input claimed
    assert models["x/free:free"]["free"] is True
    for body in ("[1, 2]", '"text"', "null"):
        handler.routes[("GET", "/api/v1/models")] = (200, body, "application/json")
        with pytest.raises(ai.AIError, match="model list"):
            ai.openrouter_models(_or_settings(url, ai_api_key=""))


def test_openrouter_migration_compares_the_host():
    from app import settings_store

    assert settings_store._openrouter_host("https://openrouter.ai/api/v1")
    assert settings_store._openrouter_host("https://EU.openrouter.ai/api/v1/")
    assert settings_store._openrouter_host("openrouter.ai/api/v1")
    assert not settings_store._openrouter_host("https://my-proxy.example/openrouter.ai/v1")
    assert not settings_store._openrouter_host("https://openrouter.ai.evil.example/v1")
    assert not settings_store._openrouter_host("https://notopenrouter.ai/v1")
    assert not settings_store._openrouter_host("")
    assert not settings_store._openrouter_host("http://[::1")  # not an address at all


def test_public_http_port_falls_back_to_rc_port(monkeypatch):
    from app import env_values

    for name in ("RC_PUBLIC_HTTP_PORT", "RC_HTTP_PORT", "RC_PORT", "RC_PUBLIC_HTTPS_PORT", "RC_HTTPS_PORT"):
        monkeypatch.delenv(name, raising=False)
    assert env_values.public_ports() == (8080, 8443)
    monkeypatch.setenv("RC_PORT", "9000")
    assert env_values.public_ports() == (9000, 8443)
    monkeypatch.setenv("RC_PUBLIC_HTTP_PORT", "")  # an empty .env line: not set
    assert env_values.public_ports() == (9000, 8443)
    monkeypatch.setenv("RC_HTTP_PORT", "9080")
    assert env_values.public_ports() == (9080, 8443)
    monkeypatch.setenv("RC_PUBLIC_HTTP_PORT", "80")
    monkeypatch.setenv("RC_HTTPS_PORT", "9443")
    assert env_values.public_ports() == (80, 9443)


def test_admin_library_path_with_unknown_user_or_nul_is_refused():
    """Admin -> Libraries: "~nosuchuser/x" (RuntimeError) and a NUL byte were error pages."""
    import pytest
    from fastapi import HTTPException

    from app.api import admin

    for bad in ("~no-such-user-probe/x", "/library/a\x00b", "relative/x"):
        with pytest.raises(HTTPException) as exc:
            admin._check_path(None, bad)
        assert exc.value.status_code == 400


def test_finish_without_ai_switches_the_automatic_ai_work_off(tmp_path):
    """"No AI" + "No ComicVine": the stored switches match a named choice of Admin -> Settings (the frontend's
    settingsPresets: "isbn" with the ISBN lookup, "off" without), not "Custom"; with a provider the defaults stay."""
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
r = client.post("/api/setup/finish", json=finish_body(ai_providers=[], sources={"comicvine_auto": False,
                "isbn_lookup_auto": True, "audiobook_web_covers": False}), headers=H)
result["finish"] = r.status_code
with session_scope() as db:
    result["settings"] = {k: settings_store.get_setting(db, k) for k in ("auto_ai_fill", "auto_ai_publishers",
        "auto_ai_run_check", "comicvine_auto", "isbn_lookup_auto", "ai_kind_vote")}
''')
    assert out["finish"] == 200
    assert out["settings"] == {"auto_ai_fill": False, "auto_ai_publishers": False, "auto_ai_run_check": False,
                               "comicvine_auto": False, "isbn_lookup_auto": True, "ai_kind_vote": "off"}


def test_finish_with_an_ai_keeps_the_automatic_ai_work_on(tmp_path):
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
provider = {"kind": "local", "label": "Local model", "model": "zz-model", "base_url": "http://127.0.0.1:9/v1",
            "enabled": True}
sources = {"comicvine_auto": False, "isbn_lookup_auto": False, "audiobook_web_covers": True}
r = client.post("/api/setup/finish", json=finish_body(ai_providers=[provider],
                sources=sources | {"ai_kind_vote": "sometimes"}), headers=H)
result["bad_kind_vote"] = r.status_code
with session_scope() as db:
    result["default_kind_vote"] = settings_store.get_setting(db, "ai_kind_vote")
r = client.post("/api/setup/finish", json=finish_body(ai_providers=[provider],
                sources=sources | {"auto_ai_fill": "yes"}), headers=H)
result["bad_fill"] = r.status_code
r = client.post("/api/setup/finish", json=finish_body(ai_providers=[provider],
                sources=sources | {"ai_kind_vote": "click"}), headers=H)
result["finish"] = [r.status_code, r.text[:300]]
with session_scope() as db:
    result["settings"] = {k: settings_store.get_setting(db, k) for k in ("auto_ai_fill", "auto_ai_publishers",
        "auto_ai_run_check", "ai_kind_vote")}
''')
    assert out["bad_fill"] == 400
    assert out["bad_kind_vote"] == 400 and out["default_kind_vote"] == "unsure"  # 1.4: "when unsure" by default
    assert out["finish"][0] == 200, out["finish"]
    assert out["settings"] == {"auto_ai_fill": True, "auto_ai_publishers": True, "auto_ai_run_check": True,
                               "ai_kind_vote": "click"}



def test_the_ai_fills_new_items_only_as_the_wizard_was_told(tmp_path):
    """The tick "Fill in what is missing in new items by itself"; the AI's proposals (publishers and runs in the Dump)
    are not part of it. Without a provider the answer does not count: the automatic work is off."""
    for provided, answer, stored in ((True, False, False), (True, True, True), (False, True, False)):
        out = run_fresh(tmp_path / f"{provided}-{answer}", FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
provider = {"kind": "local", "label": "Local model", "model": "zz-model", "base_url": "http://127.0.0.1:9/v1",
            "enabled": True}
r = client.post("/api/setup/finish", json=finish_body(ai_providers=[provider] if PROVIDED else [],
                sources={"comicvine_auto": False, "auto_ai_fill": ANSWER}), headers=H)
result["finish"] = [r.status_code, r.text[:300]]
with session_scope() as db:
    result["settings"] = [settings_store.get_setting(db, k) for k in ("auto_ai_fill", "auto_ai_publishers")]
'''.replace("PROVIDED", str(provided)).replace("ANSWER", str(answer)))
        assert out["finish"][0] == 200, out["finish"]
        assert out["settings"] == [stored, provided]


def test_refused_finish_keeps_dangling_link(tmp_path):
    link = tmp_path / "Offline"
    link.symlink_to(tmp_path / "missing", target_is_directory=True)
    assert not svc.check_path(str(link))["ok"]
    plan = svc.plan_libraries([dict(kind="comic", name="Mine", path=str(link))],
                              str(tmp_path / "Dump"), str(tmp_path / "Trash"), [])
    with pytest.raises(svc.SetupError):
        svc.make_folders(plan)
    assert link.is_symlink()


def test_finish_does_not_remove_replacement(tmp_path):
    created = []
    folder = tmp_path / "parent" / "created"
    svc._mkdirs(folder, created)
    folder.rename(tmp_path / "moved")
    folder.write_text("not ours")
    svc.remove_created(created)
    assert folder.read_text() == "not ours"


def test_restart_respects_first_night(tmp_path):
    run_fresh(tmp_path, FINISH + '''
client.post("/api/setup/account", json={"username":"admin","password":"password123"}, headers=H)
assert client.post("/api/setup/finish", json=finish_body(scan_now=False), headers=H).status_code == 200
with session_scope() as db:
    settings_store.set_setting(db, "watch_enabled", True)
''')
    seed = 'jobs.start = lambda initial_scan: result.update(scan=initial_scan)'
    assert run_fresh(tmp_path, '''
with session_scope() as db:
    assert settings_store.get_setting(db, jobs.SCAN_TONIGHT)
    settings_store.set_setting(db, jobs.SCAN_TONIGHT, None)
''', seed=seed)["scan"] is False
    assert run_fresh(tmp_path, 'pass', seed=seed)["scan"] is True
