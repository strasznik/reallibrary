"""Home's search results by library kind (api/library.py ``kind`` and ``per_library``): comics and manga are listed
apart from the other kinds, as series or as volumes, narrowed by format, with the number of matching items per
library for the "Open in" buttons. The Dump and switched-off libraries stay out. Database only."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, or_, select

from app.db import session_scope
from app.models import Comic, Library, ReadProgress, Series
from app.services.library import assign_series
from tests.test_fast_accept import H, _admin_client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

NAME = "Glimmerfang"


@pytest.fixture(autouse=True, scope="module")
def _remove_afterwards():
    """The rows, libraries and files made here go again: later tests count libraries and scan the folders."""
    yield
    import shutil

    from app.config import get_config

    root = get_config().library_dir
    with session_scope() as db:
        made = list(db.scalars(select(Library.id).where(Library.name.in_(("Search Manga", "Search Off")))))
        ids = list(db.scalars(select(Comic.id).where(or_(Comic.file_name.like(f"{NAME}%"), Comic.library_id.in_(made)))))
        db.execute(delete(ReadProgress).where(ReadProgress.comic_id.in_(ids)))
        db.execute(delete(Comic).where(Comic.id.in_(ids)))
        db.execute(delete(Series).where(or_(Series.name.like(f"{NAME}%"), Series.library_id.in_(made))))
        db.execute(delete(Library).where(Library.id.in_(made)))
    for path in (*root.glob(f"Comics/Pub/{NAME}*"), root / "Search Manga", root / "Search Off"):
        shutil.rmtree(path, ignore_errors=True)
    for path in (*root.glob(f"Dump/{NAME}*"), *root.glob(f"*/Some Author/{NAME}*")):
        path.unlink(missing_ok=True)


def _library(db, libs, name: str, kind: str, enabled: bool = True) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.name == name))
    if lib is None:
        lib = Library(name=name, path=str(libs / name), kind=kind, sort_order=5, enabled=enabled)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


@pytest.fixture
def shelves(libs):  # noqa: F811
    """A comic series (issues, a TPB, an omnibus), a manga series, a book of the same name, an item in the Dump and
    one in a switched-off comic library."""
    from bookfiles import make_epub

    with session_scope() as db:
        comics = db.scalar(select(Library).where(Library.name == "Comics"))
        manga = _library(db, libs, "Search Manga", "manga")
        off = _library(db, libs, "Search Off", "comic", enabled=False)
        books = _books_lib(db, libs)
        ids: dict[str, int] = {}
        if db.scalar(select(Comic.id).where(Comic.file_name.like(f"{NAME}%"))) is None:
            def add(lib, rel, fmt, year):
                c = import_file(db, make_cbz(Path(lib.path) / rel))
                assign_series(db, c, lib)
                c.format, c.year = fmt, year
                db.flush()
                return c

            add(comics, f"Pub/{NAME}/{NAME} 001 (1990).cbz", "issue", 1990)
            add(comics, f"Pub/{NAME}/{NAME} 002 (1990).cbz", "issue", 1990)
            add(comics, f"Pub/{NAME}/{NAME} v01 (1995).cbz", "tpb", 1995)
            add(comics, f"Pub/{NAME} Saga/{NAME} Saga v01 (2010).cbz", "omnibus", 2010)
            add(manga, f"{NAME} Blade/{NAME} Blade v01 (2001).cbz", "manga", 2001)
            add(off, f"{NAME} Hidden/{NAME} Hidden 001 (2000).cbz", "issue", 2000)
            import_file(db, make_cbz(libs / "Dump" / f"{NAME} Loose 001.cbz"))
            book = import_file(db, make_epub(Path(books.path) / "Some Author" / f"{NAME} Novel.epub",
                                             f"{NAME} Novel", ["Some Author"]))
            assign_series(db, book, books)
        ids.update(comics=comics.id, manga=manga.id, off=off.id, books=books.id)
        return ids


def _comics(client, **params):
    res = client.get("/api/comics", params={"q": NAME, "limit": 100, **params}, headers=H)
    assert res.status_code == 200, res.text
    return res.json()


def _series(client, **params):
    res = client.get("/api/series", params={"q": NAME, **params}, headers=H)
    assert res.status_code == 200, res.text
    return res.json()


def test_comics_and_manga_apart_from_the_other_kinds(shelves):
    from app.main import app

    client = _admin_client(app)
    every = _comics(client)
    comic_manga = _comics(client, kind="comic,manga")
    other = _comics(client, kind="book")
    names = {c["file_name"] for c in comic_manga["items"]}
    assert {f"{NAME} 001 (1990).cbz", f"{NAME} Blade v01 (2001).cbz"} <= names
    assert not any("Novel" in n or "Loose" in n or "Hidden" in n for n in names)  # no book, Dump or switched-off item
    assert [c["file_name"] for c in other["items"]] == [f"{NAME} Novel.epub"]
    assert comic_manga["total"] + other["total"] == every["total"]  # nothing lost, nothing twice
    assert "libraries" not in every  # only when asked

    series = _series(client, kind="comic,manga")
    assert {s["name"] for s in series} >= {NAME, f"{NAME} Saga", f"{NAME} Blade"}
    assert all(s["library_id"] in (shelves["comics"], shelves["manga"]) for s in series)
    assert [s["name"] for s in _series(client, kind="book")] == [f"{NAME} Novel"]
    assert _series(client, kind="manga")[0]["library_id"] == shelves["manga"]


def test_volumes_and_series_narrowed_by_formats(shelves):
    from app.main import app

    client = _admin_client(app)
    vols = _comics(client, kind="comic,manga", format="tpb,omnibus", sort="release_asc")
    assert [(c["format"], c["year"]) for c in vols["items"]] == [("tpb", 1995), ("omnibus", 2010)]
    # the series that hold at least one item of a ticked format
    assert {s["name"] for s in _series(client, kind="comic,manga", format="omnibus")} == {f"{NAME} Saga"}
    assert {s["name"] for s in _series(client, kind="comic,manga", format="tpb,manga")} == {NAME, f"{NAME} Blade"}


def test_matching_items_counted_per_library(shelves):
    from app.main import app

    client = _admin_client(app)
    body = _comics(client, kind="comic,manga", per_library="true", limit=1)
    assert len(body["items"]) == 1 and body["total"] == 5
    assert body["libraries"] == [{"library_id": shelves["comics"], "count": 4},
                                 {"library_id": shelves["manga"], "count": 1}]
    body = _comics(client, kind="comic,manga", format="manga", per_library="true")
    assert body["libraries"] == [{"library_id": shelves["manga"], "count": 1}]
    assert _comics(client, q="nothing-like-this", per_library="true")["libraries"] == []


@pytest.mark.parametrize("bad", ["Comic", "comic;drop", "comic,,manga", "x" * 17, ",comic"])
def test_a_kind_list_is_checked(shelves, bad):
    from app.main import app

    client = _admin_client(app)
    assert client.get("/api/comics", params={"kind": bad}, headers=H).status_code == 400
    assert client.get("/api/series", params={"kind": bad}, headers=H).status_code == 400


def test_an_unknown_kind_matches_nothing(shelves):
    from app.main import app

    client = _admin_client(app)
    assert _comics(client, kind="spaceship")["total"] == 0
    assert _series(client, kind="spaceship") == []
    with session_scope() as db:  # the series of the book exists, only the kind filter left it out
        assert db.scalar(select(Series.id).where(Series.name == f"{NAME} Novel")) is not None
