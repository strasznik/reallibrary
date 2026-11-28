"""Admin -> Libraries counts every library kind the way the sidebar does: audiobooks, video courses and podcasts
are rows of their own (never ``comics`` rows), magazines and books count their items once."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook, Comic, Library, Podcast, VideoCourse
from tests.test_duplicates_bulk import _client
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _admin():
    from app.main import app

    return _client(app, "library-counts-admin", admin=True)


_MADE: list[int] = []


@pytest.fixture(autouse=True)
def _drop_made_libraries():
    """The shared test database keeps rows: the libraries made here go again, or other tests would pick them."""
    yield
    with session_scope() as db:
        for lib_id in _MADE:
            for model in (Audiobook, VideoCourse, Podcast, Comic):
                for row in db.scalars(select(model).where(model.library_id == lib_id)):
                    db.delete(row)
            if (lib := db.get(Library, lib_id)) is not None:
                db.delete(lib)
        db.commit()
    _MADE.clear()


def _library(db, libs, kind: str, name: str) -> Library:  # noqa: F811
    lib = Library(name=name, path=str(libs / name), kind=kind, sort_order=40)
    db.add(lib)
    db.flush()
    _MADE.append(lib.id)
    return lib


@pytest.mark.parametrize("kind, model", [("audiobook", Audiobook), ("video", VideoCourse), ("podcast", Podcast)])
def test_rows_of_their_own_are_counted(libs, kind, model):  # noqa: F811
    with session_scope() as db:
        lib = _library(db, libs, kind, f"Zz Count {kind}")
        for i in range(3):
            db.add(model(library_id=lib.id, path=f"{lib.path}/item {i}", title=f"Item {i}"))
        db.add(model(library_id=lib.id, path=f"{lib.path}/gone", title="Gone", missing=True))
        db.add(model(library_id=lib.id, path=f"{lib.path}/trashed", title="Trashed", trashed=True))
        db.commit()
        lib_id = lib.id
    admin = _admin()
    row = next(x for x in admin.get("/api/admin/libraries").json() if x["id"] == lib_id)
    side = next(x for x in admin.get("/api/libraries").json() if x["id"] == lib_id)
    assert row["comic_count"] == side["comic_count"] == 3


def _comic(lib: Library, name: str, **kw) -> Comic:
    return Comic(library_id=lib.id, path=f"{lib.path}/{name}", file_name=name, file_ext="." + name.rsplit(".", 1)[1],
                 file_size=1, file_mtime=0.0, series_name="Zz", **kw)


@pytest.mark.parametrize("kind", ["magazine", "book", "comic"])
def test_comics_rows_count_like_the_sidebar(libs, kind):  # noqa: F811
    with session_scope() as db:
        lib = _library(db, libs, kind, f"Zz Count {kind}")
        main = _comic(lib, "a.pdf")
        db.add(main)
        db.flush()
        db.add(_comic(lib, "b.pdf"))
        # another format of the first item counts with it; a missing file is not counted
        db.add(_comic(lib, "a.epub", book_id=main.id))
        db.add(_comic(lib, "c.pdf", missing=True))
        db.commit()
        lib_id = lib.id
    admin = _admin()
    row = next(x for x in admin.get("/api/admin/libraries").json() if x["id"] == lib_id)
    side = next(x for x in admin.get("/api/libraries").json() if x["id"] == lib_id)
    assert row["comic_count"] == side["comic_count"] == 2


def test_a_switched_off_library_still_shows_its_count(libs):  # noqa: F811
    with session_scope() as db:
        lib = _library(db, libs, "audiobook", "Zz Count off")
        db.add(Audiobook(library_id=lib.id, path=f"{lib.path}/one", title="One"))
        lib.enabled = False
        db.commit()
        lib_id = lib.id
    row = next(x for x in _admin().get("/api/admin/libraries").json() if x["id"] == lib_id)
    assert row["comic_count"] == 1
