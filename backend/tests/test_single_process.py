"""Exactly one RealLibrary process per data folder. uvicorn always gets ``--workers 1``
(it took WEB_CONCURRENCY from the environment), and the app holds an exclusive flock on <data>/reallibrary.lock:
a second process on the same data folder stops with a clear error."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import serve, single_instance

BACKEND = Path(__file__).resolve().parents[1]


def _holder(data_dir: Path) -> subprocess.Popen:
    """Another process holding the lock, as a second container on the same data folder would."""
    code = ("import sys, time; from pathlib import Path; from app import single_instance; "
            "single_instance.acquire(Path(sys.argv[1])); print('held', flush=True); time.sleep(60)")
    proc = subprocess.Popen([sys.executable, "-c", code, str(data_dir)], cwd=BACKEND, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    return proc


def test_a_second_process_on_the_same_data_folder_is_refused(tmp_path):
    proc = _holder(tmp_path)
    try:
        with pytest.raises(single_instance.AlreadyRunning, match="Another RealLibrary process"):
            single_instance.acquire(tmp_path)
        with pytest.raises(single_instance.AlreadyRunning):
            single_instance.check(tmp_path)
    finally:
        proc.kill()
        proc.wait()
    single_instance.acquire(tmp_path)  # the lock went with the process: free again
    single_instance.acquire(tmp_path)  # this process again: a no-op
    single_instance.release(tmp_path)


def test_another_data_folder_is_independent(tmp_path):
    proc = _holder(tmp_path / "one")
    try:
        single_instance.acquire(tmp_path / "two")
        single_instance.release(tmp_path / "two")
    finally:
        proc.kill()
        proc.wait()


def test_the_supervisor_exits_with_a_clear_error_when_the_folder_is_taken(tmp_path):
    proc = _holder(tmp_path)
    try:
        env = {"RC_DATA_DIR": str(tmp_path), "RC_LIBRARY_DIR": str(tmp_path / "library"), "PATH": "/usr/bin:/bin",
               "RC_HTTP_LISTEN_PORT": "18799"}
        started = time.monotonic()
        out = subprocess.run([sys.executable, "-m", "app.serve"], cwd=BACKEND, env=env, capture_output=True,
                             text=True, timeout=60)
        assert out.returncode == 3 and "Another RealLibrary process" in out.stderr
        assert time.monotonic() - started < 30  # refused before any server started
    finally:
        proc.kill()
        proc.wait()


def test_uvicorn_always_runs_one_worker(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    for https in (False, True):
        cmd = serve._uvicorn_cmd(https)
        assert cmd[cmd.index("--workers") + 1] == "1"
