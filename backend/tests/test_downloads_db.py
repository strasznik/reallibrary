"""An answer holds no database connection while its bytes go out: a few downloads over a slow line never keep the app
from answering anybody else. Every route that sends a file is asked the same way. Made-up names only."""

import asyncio
import base64
import zipfile

import pytest
from sqlalchemy import select

from app.db import get_engine, session_scope
from app.models import Audiobook, Comic, VideoCourse
from tests.test_duplicates_bulk import _client
from tests.test_epub_creator_roles import _epub
from tests.test_file_safety_0_26 import H
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _course


class Download:
    """One GET whose reader takes no byte of the body until ``go`` is set."""

    def __init__(self, app, path: str, headers: dict[str, str]):
        self.path, self.status, self.held = path, None, None
        self.started, self.go = asyncio.Event(), asyncio.Event()
        plain, _, query = path.partition("?")
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": plain, "raw_path": plain.encode(), "query_string": query.encode(), "root_path": "",
                 "headers": [(b"host", b"testserver"), *((k.lower().encode(), v.encode()) for k, v in headers.items())],
                 "client": ("testclient", 50000), "server": ("testserver", 80)}
        self.task = asyncio.create_task(app(scope, self.receive, self.send))

    async def receive(self):
        await asyncio.Event().wait()  # the client stays connected and sends nothing more

    async def send(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif not self.started.is_set():
            self.held = get_engine().pool.checkedout()
            self.started.set()
            await self.go.wait()


@pytest.fixture
def reader():
    """(the app, a signed-in client, the headers of its own requests: the session and a device key)."""
    from app.main import app

    client = _client(app, "slow-line", admin=True)
    key = client.post("/api/keys", json={"name": "slow line"}, headers=H).json()["key"]
    basic = base64.b64encode(f"slow-line:{key}".encode()).decode()
    yield app, client, {"Cookie": "; ".join(f"{k}={v}" for k, v in client.cookies.items()),
                        "Authorization": f"Basic {basic}"}
    client.__exit__(None, None, None)


def _id(model, shelf_) -> int:  # noqa: ANN001
    with session_scope() as db:
        return db.scalar(select(model.id).where(model.library_id == shelf_.id, model.missing.is_(False)))


def test_more_downloads_than_connections(shelf, reader):  # noqa: F811
    comic_id = _id(Comic, shelf("Slow line", files=1))
    app, _client_, headers = reader
    pool = get_engine().pool
    many = pool.size() + pool._max_overflow + 5

    async def run():
        slow = [Download(app, f"/api/comics/{comic_id}/file", headers) for _ in range(many)]
        await asyncio.wait_for(asyncio.gather(*(d.started.wait() for d in slow)), 25)
        assert {d.status for d in slow} == {200} and pool.checkedout() == 0
        other = Download(app, "/api/jobs?limit=1", headers)
        await asyncio.wait_for(other.started.wait(), 10)
        assert other.status == 200
        for d in [*slow, other]:
            d.go.set()
        await asyncio.gather(*(d.task for d in [*slow, other]))

    asyncio.run(run())


def test_every_kind_of_file(shelf, reader):  # noqa: F811
    comics, books = shelf("Slow comics", files=1), shelf("Slow books", kind="book", files=0)
    (books.root / "Pub").mkdir()
    _epub(books.root / "Pub" / "Slow Tide.epub", "<dc:creator>Ada Zorn</dc:creator>")
    audio, videos = shelf("Slow audio", kind="audiobook", files=0), shelf("Slow videos", kind="video", files=0)
    folder = audio.root / "Ada Zorn" / "Slow Tide"
    folder.mkdir(parents=True)
    (folder / "01.mp3").write_bytes(b"ID3" + bytes(2000))
    with zipfile.ZipFile(_course(videos.root, "Ada Zorn", "Slow Course") / "extra.zip", "w") as zf:
        zf.writestr("notes.txt", "x" * 2000)
    for s in (books, audio, videos):
        s.scan()
    app, client, headers = reader
    comic, book, course = _id(Comic, comics), _id(Comic, books), _id(VideoCourse, videos)
    audiobook, files = _id(Audiobook, audio), client.get(f"/api/videos/{course}").json()["files_base"]
    paths = [
        f"/api/comics/{comic}/file", f"/api/comics/{comic}/offline/file", f"/api/comics/{comic}/pages/0",
        f"/api/comics/{comic}/cover", f"/api/comics/{book}/file", "/api/books/export.zip",
        f"/opds/comics/{comic}/file", f"/opds/comics/{comic}/page/0", f"/opds/comics/{comic}/cover.jpg",
        f"/api/audiobooks/{audiobook}/tracks/0", f"/api/videos/{course}/lessons/0",
        f"{files}extra.zip", f"{files}extra.zip?member=notes.txt",
    ]

    async def ask(path: str) -> tuple[int, int]:
        d = Download(app, path, headers)
        await asyncio.wait_for(d.started.wait(), 20)
        d.go.set()
        await d.task
        return d.status, d.held

    async def run():
        return {path: await ask(path) for path in paths}

    assert asyncio.run(run()) == {path: (200, 0) for path in paths}  # (status, connections held at the first byte)
