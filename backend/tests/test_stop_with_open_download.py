"""A stop with a download open: the web server waited for the last byte of every open request before it ended the app,
so with a slow download (or an audio book being played) the running jobs were never told to step aside and Docker
killed the process. Open requests now get a few seconds."""

import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path

from app import jobs, serve

APP = '''
import asyncio, contextlib, pathlib
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Route


async def endless():
    while True:
        yield b"x" * 1000
        await asyncio.sleep(0.05)


@contextlib.asynccontextmanager
async def lifespan(app):
    yield
    pathlib.Path("stopped").write_text("the jobs were told")


app = Starlette(routes=[Route("/", lambda request: StreamingResponse(endless()))], lifespan=lifespan)
'''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_an_open_download_does_not_keep_the_app_from_stopping(tmp_path, monkeypatch):
    (tmp_path / "slowapp.py").write_text(APP)
    port = _free_port()
    monkeypatch.setattr(serve, "HTTP_PORT", port)
    monkeypatch.setattr(serve, "STOP_REQUESTS", 1, raising=False)
    cmd = ["slowapp:app" if part == "app.main:app" else part for part in serve._uvicorn_cmd(False)]
    server = subprocess.Popen(cmd, cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path)},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        client = None
        for _ in range(100):
            try:
                client = socket.create_connection(("127.0.0.1", port), timeout=5)
                break
            except OSError:
                time.sleep(0.1)
        assert client is not None
        with client:
            client.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            assert client.recv(100)
            server.send_signal(signal.SIGTERM)
            server.wait(10)  # the download is still open
        assert (tmp_path / "stopped").exists()
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()


def test_the_whole_stop_fits_into_dockers_time():
    compose = (Path(__file__).parents[2] / "docker-compose.yml").read_text()
    grace = int(re.search(r"stop_grace_period: (\d+)s", compose)[1])
    assert serve.STOP_REQUESTS + 3 + jobs.STOP_WAIT < grace  # 3 s: unreadable.flush at the end of the lifespan
