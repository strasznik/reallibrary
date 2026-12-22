"""Writing ComicInfo.xml makes a new file: it keeps the permissions, the group and the owner of the archive it
replaces, so other users of a shared folder keep their access. Made-up names only."""

import os
import stat

import pytest

from app.db import session_scope
from app.services import comicinfo_writer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.mark.parametrize("mode", [0o664, 0o666, 0o640])
def test_a_rewritten_archive_keeps_its_permissions(libs, mode):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Modepub" / f"Modeseries {mode:o}" / "Modeseries 001.cbz")
    path.chmod(mode)
    with session_scope() as db:
        assert comicinfo_writer.write_into_cbz(import_file(db, path)) == "written"
    assert stat.S_IMODE(path.stat().st_mode) == mode


def test_the_group_is_kept_when_the_owner_cannot_be(tmp_path, monkeypatch):
    path = tmp_path / "a.cbz"
    path.write_bytes(b"x")
    calls = []

    def chown(_path, uid, gid):
        calls.append((uid, gid))
        if uid != -1:
            raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chown", chown)
    before = path.stat()
    comicinfo_writer._keep_owner_and_mode(path, before)
    assert calls == [(before.st_uid, before.st_gid), (-1, before.st_gid)]


def test_a_share_that_refuses_permissions_does_not_stop_the_write(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Modepub" / "Moderefused" / "Moderefused 001.cbz")

    def refused(*_a, **_kw):
        raise PermissionError(1, "Operation not permitted")

    with session_scope() as db:
        comic = import_file(db, path)
        monkeypatch.setattr(os, "chown", refused)
        monkeypatch.setattr(os, "chmod", refused)
        assert comicinfo_writer.write_into_cbz(comic) == "written"
