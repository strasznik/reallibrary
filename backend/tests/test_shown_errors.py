"""A file that cannot be read: the reason is shown, the folders of the server are not (an administrator finds the path
in the item's details and in the log)."""

import logging
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.db import session_scope
from app.services import pages
from app.services.archive import ArchiveError
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.mark.parametrize("error,shown", [
    (FileNotFoundError(2, "No such file or directory", "/data/Some Library/Lanterns 01.cbz"), "No such file or directory"),
    (OSError("/data/Some Library/Lanterns 01.cbz"), "The file could not be read."),
    (OSError(28, "RAR extraction failed: Cannot create /data/cache/x/01.jpg"), "RAR extraction failed: Cannot create"),
    (ArchiveError("Cannot open RAR: [Errno 13] Permission denied: '/data/Some Library/Lanterns 01.cbr'"),
     "Cannot open RAR: [Errno 13] Permission denied"),
    (ArchiveError("Missing member scans/001.jpg"), "Missing member scans/001.jpg"),
])
def test_the_reason_without_the_folders(error, shown, caplog):
    with caplog.at_level(logging.WARNING):
        assert pages.shown_error(SimpleNamespace(id=7), error) == shown
    assert str(error) in caplog.text


def test_a_page_of_a_file_that_is_gone(libs):  # noqa: F811
    from app.main import app

    path = make_cbz(libs / "Comics" / "Gone" / "Lanterns Gone 01.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    path.unlink()
    _user("gone-reader", "gone-reader-pass-1")
    with TestClient(app) as client:
        _signed_in(client, "gone-reader", "gone-reader-pass-1")
        key = client.post("/api/keys", json={"name": "reader"}, headers=H).json()["key"]
        answers = [client.get(f"/api/comics/{comic_id}/{address}") for address in ("pages/0", "thumbs/0")]
        answers.append(client.get(f"/opds/comics/{comic_id}/page/0?key={key}"))
        assert [r.status_code for r in answers] == [500] * 3
        for _ in range(50):
            answers.append(client.get(f"/api/comics/{comic_id}/prepare"))
            if answers[-1].json()["state"] == "error":
                break
            time.sleep(0.1)
        assert answers[-1].json()["error"] == "No such file or directory"
    for answer in answers:
        assert str(libs) not in answer.text and "Lanterns" not in answer.text, answer.text


def test_a_failed_preparation_is_told_before_it_starts_again(libs, monkeypatch):  # noqa: F811
    """The reader asks every 400 ms how far it is: it never started the same failing extraction again and again."""
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Damaged" / "Lanterns Damaged 01.cbz"))
        comic = SimpleNamespace(id=comic.id, path=comic.path, file_ext=comic.file_ext, file_mtime=comic.file_mtime,
                                pages_json=comic.pages_json, page_count=comic.page_count)
    started, go_on = [], threading.Event()

    def fails(*_a, **_kw):
        started.append(1)
        go_on.wait(10)
        raise ArchiveError("Cannot open RAR: damaged")

    monkeypatch.setattr(pages, "_ensure_local", fails)

    def ended():
        for _ in range(500):
            if pages._PREPARE[comic.id]["state"] == "error":
                return
            time.sleep(0.01)
        raise AssertionError("still running")

    assert [pages.prepare(comic)["state"] for _ in range(3)] == ["extracting"] * 3
    go_on.set()
    ended()
    answer = pages.prepare(comic)
    assert answer["state"] == "error" and answer["error"] == "Cannot open RAR: damaged"
    assert not {"told", "failed_at"} & set(answer) and len(started) == 1
    go_on.clear()
    assert pages.prepare(comic)["state"] == "extracting"  # tried again by the user
    go_on.set()
    ended()
    monkeypatch.setattr(pages, "ERROR_KEPT", -1)  # nobody asked for long: a reader that opens it now starts anew
    go_on.clear()
    assert pages.prepare(comic)["state"] == "extracting" and len(started) == 3
    go_on.set()
    ended()
