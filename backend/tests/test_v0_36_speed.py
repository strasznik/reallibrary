"""0.36 speed fixes: list queries load summary columns only (A2) and the Home page is kept between requests until
something it reads changes (A1). Behaviour stays the same: these tests check the answers and that the speed-ups
cannot leave a stale or another user's page behind."""

import json
import re
import sqlite3
from contextlib import contextmanager

import pytest
from sqlalchemy import event, select, text, update

from app.api import library as api
from app.db import get_engine, session_scope
from app.models import Comic, Library, ReadProgress, Series, Tag, User, utcnow
from app.services import home_cache
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.query_threads import foreground

HEAVY = ("pages_json", "summary", "collected_raw", "content_extras_json", "preview_json")


@contextmanager
def statements():
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_a):
        if foreground():
            seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _make_series(db, name: str, n: int, start: int = 1) -> Series:
    lib = db.scalar(select(Library).where(Library.name == "Comics"))
    series = db.scalar(select(Series).where(Series.key == name.lower()))
    if series is None:
        series = Series(library_id=lib.id, name=name, key=name.lower(), year=2001)
        db.add(series)
        db.flush()
    tag = db.scalar(select(Tag).where(Tag.name == f"{name} hero")) or Tag(kind="character", name=f"{name} hero")
    for i in range(start, start + n):
        c = Comic(path=f"{lib.path}/{name}/{name} {i:03}.cbz", library_id=lib.id, series_id=series.id,
                  file_name=f"{name} {i:03}.cbz", file_ext=".cbz", series_name=name, number=str(i),
                  number_value=float(i), year=2001, format="issue", page_count=20,
                  pages_json=json.dumps([f"p{p}.jpg" for p in range(20)]), summary="text " * 50,
                  creators_json=json.dumps({"writer": [f"{name} Writer"]}), language="en")
        c.tags = [tag]
        db.add(c)
    db.flush()
    return series


def _user(db, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    if user is None:
        user = User(username=name, password_hash="x")
        db.add(user)
        db.flush()
    return user


# --- list endpoints load summary columns only, and never one query per comic ------------------------------

def _list_calls(series_id: int, user_id: int) -> dict:
    out = {}
    for name, fn in (
        ("series", lambda db, u: api.list_series(db=db, user=u)),
        ("comics", lambda db, u: api.list_comics(series_id=series_id, limit=500, db=db, user=u)),
        ("home", lambda db, u: api.build_home(db, u)),
        ("finish", lambda db, u: api.finish_shelf(db, u)),
        ("series_page", lambda db, u: api.get_series(series_id, db=db, user=u)),
    ):
        with session_scope() as db:
            user = db.get(User, user_id)
            with statements() as seen:
                fn(db, user)
            out[name] = list(seen)
    return out


def _by_shape(calls: list[str]) -> tuple[int, int]:
    """How many statements read one row or no list of ids, and how many ask for a list of ids ("IN (?, ...")."""
    lists = sum(1 for s in calls if " IN (?" in s)
    return len(calls) - lists, lists


def test_list_endpoints_load_no_heavy_column_and_no_query_per_comic(libs):  # noqa: F811
    with session_scope() as db:
        series = _make_series(db, "Lightload", 4)
        user = _user(db, "lightload-reader")
        first = db.scalar(select(Comic.id).where(Comic.series_id == series.id).order_by(Comic.id))
        db.add(ReadProgress(user_id=user.id, comic_id=first, page=3))  # "Continue" and "Next up" have something
        series_id, user_id = series.id, user.id
    small = _list_calls(series_id, user_id)
    with session_scope() as db:
        _make_series(db, "Lightload", 12, start=5)  # three times the comics in the same series
    large = _list_calls(series_id, user_id)
    per_comic = re.compile(r"WHERE comics\.id = \?|= comic_tags\.comic_id")  # a deferred column, a tag list
    for name in small:
        assert not [s for s in large[name] if per_comic.search(s)], name
        if name != "home":  # Home's shelves pick other comics (and so other series) when there are more
            # a lazily loaded column or tag list would add one statement per comic
            after, before = _by_shape(large[name]), _by_shape(small[name])
            assert after[0] == before[0], (name, before[0], after[0])
            # lists of ids go in portions (900 in progress_map): the 12 new comics may start one more portion of a
            # shared test database, never one statement each
            assert after[1] - before[1] < 12, (name, before[1], after[1])
    for name in ("series", "comics", "home", "finish"):
        # rows actually loaded (a count over a subquery names every column, SQLite reads none of them)
        selects = [s for s in large[name] if "FROM comics" in s and not s.startswith("SELECT count(")]
        assert selects, name
        for s in selects:
            for col in HEAVY:
                assert f"comics.{col}" not in s, (name, col, s[:200])
    # the series page keeps descriptions and previews (it shows them), not the page lists or OCR text
    page_selects = [s for s in large["series_page"] if "FROM comics" in s]
    assert any("comics.summary" in s for s in page_selects)
    assert not any("comics.pages_json" in s or "comics.collected_raw" in s for s in page_selects)


def test_list_answers_unchanged(libs):  # noqa: F811
    """Partial rows give the same cards as whole rows."""
    with session_scope() as db:
        series = _make_series(db, "Samecards", 3)
        user = _user(db, "samecards-reader")
        series_id, user_id = series.id, user.id
    with session_scope() as db:
        user = db.get(User, user_id)
        light = api.list_comics(series_id=series_id, limit=60, db=db, user=user)["items"]
        # 0.90: the user's notes marker comes from own_places, not from the comic row
        light = [{k: v for k, v in i.items() if k != "has_notes"} for i in light]
    with session_scope() as db:
        from app.api.common import comic_summary

        whole = [comic_summary(c) for c in db.scalars(select(Comic).where(Comic.series_id == series_id))]
    key = lambda i: i["id"]  # noqa: E731
    assert sorted(light, key=key) == sorted(whole, key=key)


def test_partial_rows_still_read_every_column_on_access(libs):  # noqa: F811
    with session_scope() as db:
        series = _make_series(db, "Ondemand", 1)
        sid = series.id
    with session_scope() as db:
        from app.models import list_load

        c = db.scalar(select(Comic).options(*list_load()).where(Comic.series_id == sid))
        assert "pages_json" not in c.__dict__ and "tags" not in c.__dict__  # not loaded with the list
        assert len(json.loads(c.pages_json)) == 20  # loaded on access, as before
        assert [t.name for t in c.tags] == ["Ondemand hero"]


# --- the Home page cache ------------------------------------------------------------------------------------

def _home(user_id: int) -> dict:
    with session_scope() as db:
        return api.home(db=db, user=db.get(User, user_id))


def _ids(shelf) -> set[int]:
    return {i["id"] for i in shelf}


@pytest.fixture
def home_setup(libs):  # noqa: F811
    with session_scope() as db:
        series = db.scalar(select(Series).where(Series.key == "homecache")) or _make_series(db, "Homecache", 3)
        a, b = _user(db, "homecache-a"), _user(db, "homecache-b")
        comics = list(db.scalars(select(Comic.id).where(Comic.series_id == series.id).order_by(Comic.id)))
        return {"series": series.id, "a": a.id, "b": b.id, "comics": comics}


def test_home_is_kept_and_equal_to_a_fresh_build(home_setup):
    home_cache.invalidate("test")
    first = _home(home_setup["a"])
    hits = home_cache.stats["hits"]
    second = _home(home_setup["a"])
    assert home_cache.stats["hits"] == hits + 1
    assert second == first
    with session_scope() as db:
        assert api.build_home(db, db.get(User, home_setup["a"])) == first


def test_progress_shows_at_once_and_only_for_its_user(home_setup):
    a, b, c1 = home_setup["a"], home_setup["b"], home_setup["comics"][0]
    _home(a), _home(b)
    with session_scope() as db:
        db.merge(ReadProgress(user_id=a, comic_id=c1, page=5, updated_at=utcnow()))
    assert c1 in _ids(_home(a)["continue"])
    assert c1 not in _ids(_home(b)["continue"])  # read progress is per user
    with session_scope() as db:
        p = db.get(ReadProgress, (a, c1))
        p.completed, p.completed_at = True, utcnow()
    page = _home(a)
    assert c1 not in _ids(page["continue"]) and c1 in _ids(page["recently_read"])


def test_comic_edit_drops_the_page_but_bookkeeping_does_not(home_setup):
    a, c1 = home_setup["a"], home_setup["comics"][2]
    with session_scope() as db:
        db.merge(ReadProgress(user_id=a, comic_id=c1, page=2, completed=False, updated_at=utcnow()))
    _home(a)
    v = home_cache.version()
    with session_scope() as db:
        db.get(Comic, c1).quick_hash = "abc"  # a hash job: nothing Home shows
    assert home_cache.version() == v
    with session_scope() as db:
        db.get(Comic, c1).title = "A new title"
    assert home_cache.version() > v
    assert {i["title"] for i in _home(a)["continue"] if i["id"] == c1} == {"A new title"}


def test_bulk_and_text_writes_drop_the_page(home_setup):
    a, c1 = home_setup["a"], home_setup["comics"][0]
    for write in (lambda db: db.execute(update(Comic).where(Comic.id == c1).values(title="Bulk")),
                  lambda db: db.execute(text("UPDATE comics SET title = 'Text' WHERE id = :i"), {"i": c1}),
                  lambda db: db.execute(text("DELETE FROM read_progress WHERE user_id = -1"))):
        _home(a)
        v = home_cache.version()
        with session_scope() as db:
            write(db)
        assert home_cache.version() > v


def test_write_outside_the_app_is_seen_by_the_fingerprint(home_setup):
    a, c2 = home_setup["a"], home_setup["comics"][1]
    _home(a)
    path = get_engine().url.database
    raw = sqlite3.connect(path)  # another process: no session events
    raw.execute("INSERT OR REPLACE INTO read_progress (user_id, comic_id, page, completed, updated_at) "
                "VALUES (?, ?, 4, 0, ?)", (a, c2, utcnow().isoformat(sep=" ")))
    raw.commit()
    raw.close()
    assert c2 in _ids(_home(a)["continue"])


def test_own_uncommitted_changes_are_not_kept(home_setup):
    a, c1 = home_setup["a"], home_setup["comics"][0]
    home_cache.invalidate("test")
    with session_scope() as db:
        user = db.get(User, a)
        db.get(Comic, c1).title = "Pending title"
        api.home(db=db, user=user)  # built in this session (sees its own change), not stored
        db.rollback()
    assert not home_cache._pages
