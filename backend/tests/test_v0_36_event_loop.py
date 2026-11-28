"""0.36 (A7): no endpoint does database writes or file work on the event loop. A held SQLite write lock (another
writer, busy_timeout 30 s) or a sleeping library disk used to freeze every request while one OPDS page waited
for it; now the waiting request sits in a worker thread and the others are served."""

import ast
import asyncio
import sqlite3
import time
from pathlib import Path

import httpx
from sqlalchemy import select

from app.api.opds import hash_key
from app.db import get_engine, session_scope
from app.main import app
from app.models import ApiKey, User, utcnow
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

API = Path(__file__).resolve().parents[1] / "app" / "api"
# async endpoints that stream an upload body; every other endpoint is a plain def (FastAPI runs it in a thread)
STREAMING = {"upload_backup", "replace_upload", "upload_to_series", "upload_to_book", "upload",
             "upload_attachment",  # a file dropped on a video course (api/videos)
             "upload_episode"}  # an episode dropped on a podcast (api/podcasts)


def test_only_upload_endpoints_are_async():
    found = set()
    for path in API.glob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.AsyncFunctionDef) and any(
                    isinstance(d, ast.Call) and getattr(d.func, "attr", "") in ("get", "post", "put", "patch", "delete")
                    for d in node.decorator_list):
                found.add(node.name)
    assert found == STREAMING


def test_uploads_do_no_blocking_file_call_on_the_loop():
    """In the streaming endpoints, file and database steps go through run_in_threadpool (or the upload_guard
    helpers that do): no bare open(), os.replace, unlink, mkdir or commit in the async body itself."""
    blocking = {"open", "replace", "unlink", "mkdir", "commit", "rollback", "UploadGuard", "keep_original_date",
                "publish_upload", "enqueue", "replace_file"}
    for path in API.glob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if not (isinstance(node, ast.AsyncFunctionDef) and node.name in STREAMING):
                continue
            nested = {id(n) for f in ast.walk(node) if isinstance(f, ast.FunctionDef) for n in ast.walk(f)}
            for call in ast.walk(node):
                if not isinstance(call, ast.Call) or id(call) in nested:
                    continue
                name = getattr(call.func, "attr", None) or getattr(call.func, "id", None)
                assert name not in blocking, f"{path.name}:{call.lineno} {node.name} calls {name} on the event loop"


def _key(db, username: str) -> str:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(username=username, password_hash="x")
        db.add(user)
        db.flush()
    key = f"rc_loopcheck_{username}"
    if db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(key))) is None:
        # used just now: the key check writes nothing (one write per quarter hour)
        db.add(ApiKey(user_id=user.id, name="loop", key_hash=hash_key(key), prefix=key[:8], last_used_at=utcnow()))
    return key


def test_a_held_write_lock_during_an_opds_page_does_not_stop_other_requests(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Loopcheck" / "Loopcheck 001.cbz", pages=3))
        key = _key(db, "loopcheck-reader")
        comic_id = comic.id
    # another writer holds the database (a long job's transaction): the page's progress write has to wait
    holder = sqlite3.connect(get_engine().url.database, timeout=1, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # the write lock, until ROLLBACK

    async def scenario() -> tuple[float, float, int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            started = time.monotonic()
            page = asyncio.create_task(client.get(f"/opds/key/{key}/comics/{comic_id}/page/1"))
            await asyncio.sleep(0.8)  # the page is read and now waits for the write lock
            assert not page.done()
            health = await asyncio.wait_for(client.get("/api/health"), timeout=5)
            served_after = time.monotonic() - started
            assert not page.done()  # still waiting for the lock: the other request did not wait for it
            holder.execute("ROLLBACK")
            res = await asyncio.wait_for(page, timeout=30)
            return served_after, time.monotonic() - started, health.status_code, res.status_code

    try:
        served_after, page_after, health_status, page_status = asyncio.run(scenario())
    finally:
        if holder.in_transaction:
            holder.execute("ROLLBACK")
        holder.close()
    assert health_status == 200 and page_status == 200
    assert served_after < 3 and page_after >= served_after
