"""``GET /series`` loads the card's columns as plain rows (``_series_card_comics``) and the
series with ``load_only``, instead of whole ORM rows (slow for thousands of series). The answer must be the same as the
old implementation's (``_list_series(light=False)``) for every filter, sort and user."""

import json
import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app.api.library import _list_series, list_series
from app.db import session_scope
from app.models import Comic, Library, Publisher, ReadProgress, Series, User


def _fixture(db) -> tuple[list[User], list[int], int]:
    rnd = random.Random(2026)
    libs = []
    for name, kind, enabled in (("RelComics", "comic", True), ("RelManga", "manga", True),
                                ("RelBooks", "book", True), ("RelOff", "comic", False)):
        lib = Library(name=name, kind=kind, path=f"/rel-series/{name}", enabled=enabled)
        db.add(lib)
        libs.append(lib)
    pubs = [Publisher(name=f"Rel Pub {i}") for i in range(4)]
    db.add_all(pubs)
    users = [User(username=f"rel-reader-{i}", password_hash="x", is_admin=i == 0) for i in range(2)]
    db.add_all(users)
    db.flush()
    base = datetime(2026, 11, 1)
    comics: list[Comic] = []
    n = 0
    for lib in libs:
        for i in range(25):
            # two series share a "Name (year)" (same_label), some have no publisher or year
            name = "Rel Twin" if i in (0, 1) else f"Rel {lib.kind} {i:02d}"
            s = Series(library_id=lib.id, key=f"rel {lib.name} {i}", name=name,
                       publisher_id=rnd.choice([None, *[p.id for p in pubs]]),
                       year=2001 if i in (0, 1) else rnd.choice([None, 1963, 1990, 2018]),
                       description="long text " * 50, releases_json="[]")
            db.add(s)
            db.flush()
            for _ in range(rnd.randint(0, 7)):
                n += 1
                fmt = rnd.choice(["manga", "issue"]) if lib.kind == "manga" else "book" if lib.kind == "book" else \
                    rnd.choice(["issue", "issue", "tpb", "omnibus", "story_arc", "one_shot"])
                c = Comic(path=f"/rel-series/{lib.name}/{n}.cbz", library_id=lib.id, series_id=s.id,
                          file_name=f"{name} {rnd.randint(1, 9):03d} {n}.cbz", file_ext="cbz",
                          file_mtime=1.7e9 + n, series_name=name, number=str(rnd.randint(1, 9)),
                          number_value=rnd.choice([None, *map(float, range(1, 10))]), volume=rnd.choice([None, 1, 2]),
                          year=rnd.choice([None, 1963, 1990, 2018, 2024]), month=rnd.choice([None, 1, 6, 12]),
                          format=fmt, language=rnd.choice(["en", "en", "pl", None]),
                          creators_json=json.dumps({"writer": rnd.sample(["W A", "W B", "W C"], rnd.randint(0, 2)),
                                                    "author": ["Au X"] if rnd.random() < 0.2 else []}),
                          cover_page=rnd.choice([0, 1]), cv_volume_id=rnd.choice([None, 10, 11]),
                          cover_source=rnd.choice([None, None, "openlibrary", "file"]),
                          added_at=base + timedelta(hours=rnd.randint(0, 500)), missing=rnd.random() < 0.08,
                          trashed=rnd.random() < 0.05)
                db.add(c)
                db.flush()
                comics.append(c)
                if rnd.random() < 0.1:  # another format of the same book: listed with it, never on its own
                    n += 1
                    db.add(Comic(path=f"/rel-series/{lib.name}/{n}.epub", library_id=lib.id, series_id=s.id,
                                 file_name=f"{n}.epub", file_ext="epub", book_id=c.id, format="book",
                                 added_at=base + timedelta(days=40)))
    for user in users:
        for c in rnd.sample(comics, len(comics) // 3):
            done = rnd.random() < 0.6
            db.add(ReadProgress(user_id=user.id, comic_id=c.id, page=rnd.choice([0, 0, 4]), completed=done,
                                updated_at=base + timedelta(hours=rnd.randint(0, 600)),
                                completed_at=(base + timedelta(hours=rnd.randint(0, 400))) if done else None))
    db.commit()
    return users, [lib.id for lib in libs], pubs[0].id


@pytest.fixture
def made():
    """The fixture's rows, removed afterwards (other test files expect the shared database without them)."""
    with session_scope() as db:
        users, lib_ids, pub_id = _fixture(db)
        user_ids = [u.id for u in users]
    yield user_ids, lib_ids, pub_id
    with session_scope() as db:
        comic_ids = select(Comic.id).where(Comic.library_id.in_(lib_ids))
        db.execute(delete(ReadProgress).where(ReadProgress.comic_id.in_(comic_ids)))
        db.execute(delete(Comic).where(Comic.library_id.in_(lib_ids), Comic.book_id.is_not(None)))
        db.execute(delete(Comic).where(Comic.library_id.in_(lib_ids)))
        db.execute(delete(Series).where(Series.library_id.in_(lib_ids)))
        db.execute(delete(Library).where(Library.id.in_(lib_ids)))
        db.execute(delete(Publisher).where(Publisher.name.like("Rel Pub %")))
        db.execute(delete(User).where(User.id.in_(user_ids)))


def test_series_list_equals_the_old_implementation(made):
    user_ids, lib_ids, pub_id = made
    cases = [{}]
    cases += [{"library_id": lib} for lib in lib_ids]
    cases += [{"library_id": lib_ids[0], "sort": sort} for sort in
              ("name", "year_desc", "year_asc", "added_desc", "read_desc", "bogus")]
    cases += [{"library_id": lib_ids[0], "status": st} for st in ("unread", "reading", "read")]
    cases += [{"library_id": lib_ids[0], "format": "omnibus,story_arc", "status": st} for st in ("unread", "read")]
    cases += [{"format": "tpb"}, {"q": "twin"}, {"q": "rel manga"}, {"publisher_id": 0},
              {"publisher_id": pub_id, "sort": "added_desc"}, {"language": "pl", "status": "unread"},
              {"language": "unknown", "format": "tpb", "status": "read"}, {"tag": "Rel Twin"}]
    compared = 0
    for user_id in user_ids:
        for case in cases:
            with session_scope() as db:
                user = db.get(User, user_id)
                old = _list_series(db, user, light=False, **case)
            with session_scope() as db:
                user = db.get(User, user_id)
                new = _list_series(db, user, **case)
                # the route itself (FastAPI's defaults spelled out)
                route = list_series(**{"library_id": None, "publisher_id": None, "q": None, "sort": "name",
                                       "status": None, "book_type": None, "author_id": None, "shelf": None,
                                       "format": None, **case}, db=db, user=user)
            assert json.dumps(new) == json.dumps(old), case
            assert route == new
            compared += len(old)
    assert compared > 500  # the fixture is not trivial: hundreds of cards compared


def test_series_list_reads_no_whole_comic_rows(made):
    """The light path loads no ``Comic`` ORM objects (the slow part) and still names the cover by its content."""
    from sqlalchemy import event

    with session_scope() as db:
        user = db.get(User, made[0][0])
        loaded = []

        @event.listens_for(db, "loaded_as_persistent")
        def _loaded(_session, instance):
            loaded.append(type(instance).__name__)

        items = _list_series(db, user)
        event.remove(db, "loaded_as_persistent", _loaded)
    assert items and "Comic" not in loaded
    assert all(s["cover_url"].startswith("/api/comics/") and "?v=" in s["cover_url"] for s in items)
