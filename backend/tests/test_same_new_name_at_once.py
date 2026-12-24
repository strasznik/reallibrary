"""Two saves that bring the same new tag, publisher or series at one moment: the second waits for the first and uses
its row (services/library.py ``hold_writes``)."""

import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db import get_engine, session_scope
from app.models import Comic, Library, Publisher, Series, Tag
from app.services.library import assign_series, get_or_create_publisher, get_or_create_tag, hold_writes
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _both(work) -> list:
    """``work(db, i)`` in two sessions; the second starts while the first has written and not committed yet."""
    out: list = [None, None]
    written = threading.Event()

    def second():
        written.wait(10)
        try:
            with session_scope() as db:
                out[1] = work(db, 1)
        except Exception as exc:  # noqa: BLE001 - compared below
            out[1] = exc

    thread = threading.Thread(target=second)
    thread.start()
    with session_scope() as db:
        out[0] = work(db, 0)
        db.flush()
        written.set()
        time.sleep(0.7)  # the second has looked, found nothing and waits
    thread.join(30)
    return out


def test_one_tag_and_one_publisher(libs):  # noqa: F811
    first, second = _both(lambda db, i: get_or_create_tag(db, "character", "Marsh Heron", 40 + i).id)
    assert first == second
    first, second = _both(lambda db, i: get_or_create_publisher(db, ("Heron House", "Heron  house")[i]).id)
    assert first == second
    with session_scope() as db:
        assert db.scalar(select(Tag).where(Tag.name == "Marsh Heron")).cv_id == 40
        assert db.scalar(select(func.count()).select_from(Publisher).where(Publisher.name.ilike("heron%house"))) == 1


@pytest.mark.parametrize(("years", "numbers"), [((2004, 2004), (1, 2)), ((1961, 2004), (1, 1))])
def test_one_series_or_two_runs(libs, years, numbers):  # noqa: F811
    name = f"Reed Bank {years[0]}"
    with session_scope() as db:
        root = Path(db.scalar(select(Library.path).where(Library.name == "Comics")))
        ids = []
        for i, year in enumerate(years):
            c = import_file(db, make_cbz(root / name / f"{name} {i + 1:03d}.cbz"))
            c.series_name, c.format, c.year, c.series_id = name, "issue", year, None
            c.number, c.number_value = str(numbers[i]), float(numbers[i])
            ids.append(c.id)
        db.flush()
        for s in db.scalars(select(Series).where(Series.name == name)):
            db.delete(s)

    def file(db, i):
        comic = db.get(Comic, ids[i])
        assign_series(db, comic, comic.library)
        return comic.series_id

    first, second = _both(file)
    assert isinstance(first, int) and isinstance(second, int), (first, second)
    # what the run rule says when they come one after the other (a second #1, forty years later, is another run)
    assert (first == second) == (years[0] == years[1])


def test_the_lock_is_taken_and_nothing_is_written(libs):  # noqa: F811
    with session_scope() as db:
        before = db.scalar(select(func.count()).select_from(Tag))
        hold_writes(db)
        other = get_engine().raw_connection()
        try:
            other.execute("PRAGMA busy_timeout = 50")
            with pytest.raises(Exception, match="locked"):
                other.execute("INSERT INTO publishers (name) VALUES ('Never Kept')")
        finally:
            other.rollback()
            other.execute("PRAGMA busy_timeout = 30000")
            other.close()
        assert db.scalar(select(func.count()).select_from(Tag)) == before
