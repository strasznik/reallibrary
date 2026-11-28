"""``/api/now-reading``: what is read now and how far, for Home Assistant or an e-paper screen (device key)."""

import io
import logging
from datetime import timedelta

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.logs import RedactFilter
from app.main import app
from app.models import ReadProgress, User, utcnow
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


def _device(client, name="reader-display"):
    from tests.test_regressions_0_04 import _user

    _user(name, "secret123")  # 0.74: registration is closed once an account exists
    client.post("/api/auth/login", json={"username": name, "password": "secret123"}, headers=H)
    key = client.post("/api/keys", json={"name": "status screen"}, headers=H).json()["key"]
    client.cookies.clear()
    return key


def test_now_reading_lists_progress_and_serves_covers(libs):  # noqa: F811
    folder = libs / "Comics" / "NowRead" / "Now Read"
    paths = [make_cbz(folder / f"Now Read {n:03d} (2020).cbz", pages=10) for n in (1, 2, 3)]
    with TestClient(app) as client:
        key = _device(client)
        with session_scope() as db:
            user = db.scalar(select(User).where(User.username == "reader-display"))
            c1, c2, c3 = (import_file(db, p) for p in paths)
            now = utcnow()
            db.add_all([
                ReadProgress(user_id=user.id, comic_id=c1.id, page=9, completed=True, completed_at=now,
                             updated_at=now - timedelta(days=2)),
                ReadProgress(user_id=user.id, comic_id=c2.id, page=4, completed=False, updated_at=now - timedelta(hours=1)),
            ])
            ids = (c1.id, c2.id, c3.id)

        assert client.get("/api/now-reading").status_code == 401
        assert client.get("/api/now-reading?key=rc_wrong").status_code == 401
        data = client.get(f"/api/now-reading?key={key}").json()
        cur = data["current"]
        assert cur["id"] == ids[1] and cur["page"] == 5 and cur["page_count"] == 10 and cur["percent"] == 50
        assert cur["completed"] is False and cur["last_read_at"].endswith("Z")
        assert cur["series_progress"] == {"read": 1, "total": 3}
        assert cur["cover_url"].endswith(f"/api/now-reading/cover/{ids[1]}?key={key}")
        assert [i["id"] for i in data["reading"]] == [ids[1]]  # the finished #1 is not "in progress"

        by_header = client.get("/api/now-reading", headers={"X-Api-Key": key}).json()
        assert by_header["current"]["id"] == ids[1] and "key=" not in by_header["current"]["cover_url"]
        assert client.get("/api/now-reading", headers={"Authorization": f"Bearer {key}"}).status_code == 200

        img = client.get(f"/api/now-reading/cover?key={key}&width=200&gray=1&format=png")
        assert img.status_code == 200 and img.headers["content-type"] == "image/png"
        pic = Image.open(io.BytesIO(img.content))
        assert pic.width == 200 and pic.mode == "L"
        one = client.get(f"/api/now-reading/cover/{ids[0]}", headers={"X-Api-Key": key})
        assert one.status_code == 200 and one.headers["content-type"] == "image/jpeg"
        assert client.get(f"/api/now-reading/cover/{ids[0]}?key={key}&format=gif").status_code == 400
        assert client.get(f"/api/now-reading/cover/999999?key={key}").status_code == 404


def test_nothing_read_yet(libs):  # noqa: F811
    with TestClient(app) as client:
        key = _device(client, "empty-display")
        assert client.get(f"/api/now-reading?key={key}").json() == {"user": "empty-display", "current": None,
                                                                     "reading": []}
        assert client.get(f"/api/now-reading/cover?key={key}").status_code == 404


def test_device_keys_are_masked_in_logs():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "GET %s HTTP/1.1" 200', (
        "10.0.0.5", "/api/now-reading/cover?key=rc_SECRET123&width=200"), None)
    RedactFilter().filter(record)
    assert "rc_SECRET123" not in record.getMessage() and "width=200" in record.getMessage()
