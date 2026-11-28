"""The file's original date (Comic.original_mtime): kept on import and upload, never moved by the app's own
rewrites, shown to compare duplicates."""

import os
import time

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import jobs
from app.api.common import original_date
from app.db import get_engine, session_scope
from app.migrations import _original_mtime
from app.models import Comic
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

OLD = 1_500_000_000.0  # 2017-07-14


def test_import_keeps_the_file_date_and_a_rewrite_does_not_move_it(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Dated" / "Dated Saga 001 (2017).cbz")
    os.utime(path, (OLD, OLD))
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.original_mtime == OLD and original_date(comic) == "2017-07-14T02:40:00Z"
        os.utime(path, None)  # the app rewrote it (ComicInfo.xml): the file date is now
        comic.file_mtime = path.stat().st_mtime
        assert comic.original_mtime == OLD  # the original stays


def test_backfill_takes_the_date_of_files_never_rewritten(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Comics" / "Backfill" / "Backfill A 001.cbz"))
        b = import_file(db, make_cbz(libs / "Comics" / "Backfill" / "Backfill B 001.cbz"))
        db.flush()
        ids = (a.id, b.id)
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE comics SET original_mtime = NULL WHERE id IN (:a, :b)"), {"a": ids[0], "b": ids[1]})
        conn.execute(text("INSERT INTO comic_hashes (comic_id, kind, hash, origin, created_at) "
                          "VALUES (:b, 'sha256', 'x' || :b, 'before_write', CURRENT_TIMESTAMP)"), {"b": ids[1]})
        _original_mtime(conn)
    with session_scope() as db:
        assert db.get(Comic, ids[0]).original_mtime  # never rewritten: its date is the original one
        assert db.get(Comic, ids[1]).original_mtime is None  # rewritten by the app: unknown


def test_an_upload_keeps_the_browsers_file_date(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 1)
    _user("date-admin", "admin-pass-1", admin=True)
    with TestClient(app) as client:
        _signed_in(client, "date-admin", "admin-pass-1")
        res = client.put("/api/upload", params={"name": "dated-upload.cbz", "mtime": OLD}, content=b"PK x", headers=H)
        assert res.status_code == 200, res.text
        assert os.stat(res.json()["path"]).st_mtime == OLD
        res = client.put("/api/upload", params={"name": "nonsense-date.cbz", "mtime": 5}, content=b"PK y", headers=H)
        assert abs(os.stat(res.json()["path"]).st_mtime - time.time()) < 60  # not a date: left as written


def test_duplicates_and_dump_compare_show_the_dates(libs):  # noqa: F811
    from app.api.manage import _match_dict
    from app.services.organizer import LibraryMatch

    with session_scope() as db:
        older = import_file(db, make_cbz(libs / "Comics" / "Twins" / "Twin Saga 001.cbz"))
        newer = import_file(db, make_cbz(libs / "Dump" / "Twin Saga 001 (v2).cbz"))
        older.original_mtime, newer.original_mtime = OLD, OLD + 86400 * 400
        db.flush()
        d = _match_dict(newer, LibraryMatch(comic=older, kind="pages", origin=None))
        assert d["original_date"].startswith("2017-07-14")
        assert db.scalar(select(Comic.original_mtime).where(Comic.id == newer.id)) > OLD


def test_a_file_rewritten_after_import_has_no_known_original_date(libs):  # noqa: F811
    """0.10 copied the date of files the app had rewritten (ComicInfo.xml) as their original: 0.12 forgets it."""
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Rewritten" / "Rewritten Saga 001.cbz"))
        db.flush()
        cid = c.id
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM settings WHERE key = '_migration_original_mtime_v2'"))
        # as 0.10 left it: the file date (a rewrite an hour after the import) copied as the original
        conn.execute(text("UPDATE comics SET file_mtime = CAST(strftime('%s', added_at) AS REAL) + 3600,"
                          " original_mtime = CAST(strftime('%s', added_at) AS REAL) + 3600 WHERE id = :i"), {"i": cid})
        _original_mtime(conn)
        assert conn.execute(text("SELECT original_mtime FROM comics WHERE id = :i"), {"i": cid}).scalar() is None
        conn.execute(text("UPDATE comics SET original_mtime = NULL WHERE id = :i"), {"i": cid})
        _original_mtime(conn)  # the backfill does not take it again either
        assert conn.execute(text("SELECT original_mtime FROM comics WHERE id = :i"), {"i": cid}).scalar() is None
