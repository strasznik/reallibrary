"""``GET /admin/system`` walked every cache folder (a stat per file, tens of thousands of files) on every call, and the Admin page polls it every 10 s. The size is now kept for ``CACHE_SIZE_TTL`` and
forgotten by "Clear reader cache"."""

import os

import pytest

from app.api import admin
from app.config import get_config
from app.db import session_scope


@pytest.fixture
def walks(monkeypatch):
    admin.forget_cache_size()
    seen: list[str] = []
    real = os.walk

    def counting(root, *a, **kw):
        seen.append(str(root))
        return real(root, *a, **kw)

    monkeypatch.setattr(admin.os, "walk", counting)
    yield seen
    admin.forget_cache_size()


def _system() -> dict:
    with session_scope() as db:
        return admin.system_info(db=db, user=None)


def test_two_calls_in_a_row_walk_once(walks):
    cfg = get_config()
    f = cfg.reader_root / "extract" / "rel-size" / "page.jpg"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * 1234)
    first = _system()
    n = len(walks)
    assert n >= 1 and first["cache_bytes"] >= 1234
    assert _system()["cache_bytes"] == first["cache_bytes"]
    assert len(walks) == n  # the second call did not walk
    admin.clear_cache(user=None)  # "Clear reader cache": the next call shows the new size at once
    after = _system()
    assert len(walks) == 2 * n and after["cache_bytes"] <= first["cache_bytes"] - 1234
    assert not f.exists()


def test_the_size_is_walked_again_after_the_ttl(walks, monkeypatch):
    _system()
    n = len(walks)
    monkeypatch.setattr(admin, "CACHE_SIZE_TTL", 0.0)
    _system()
    assert len(walks) == 2 * n


def test_other_folders_are_walked_at_once(walks, tmp_path):
    assert admin.cache_size([tmp_path]) == 0
    (tmp_path / "a").write_bytes(b"12345")
    assert admin.cache_size([tmp_path]) == 0  # kept
    other = tmp_path / "moved"
    other.mkdir()
    (other / "b").write_bytes(b"123")
    assert admin.cache_size([other]) == 3  # a moved cache folder: no stale size
