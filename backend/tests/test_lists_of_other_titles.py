"""A collected list names more than the series the book is in: annuals are numbered on their own, and a longer title that
is another series of the library is that series (``coverage._belongs``)."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series, User
from app.services.coverage import _belongs, other_titles, series_coverage
from app.services.library import _reprinted_run
from app.services.missing import missing_numbers
from tests.test_coverage import comic, rng
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.mark.parametrize("title, series, others, own", [
    ("Example Hero", "Example Hero", (), True),
    ("Example Hero", "Example Hero Epic Collection", (), True),
    ("The Example Hero: Winter", "Example Hero", (), True),
    ("Example Hero Annual", "Example Hero", (), False),
    ("Example Hero", "Example Hero Annual", (), False),
    ("Example Hero Annual", "Example Hero Annual", ("exampleheroannual",), True),
    ("Example Hero Annuals", "Example Hero Annual", (), True),
    ("Example Hero Adventures", "Example Hero", ("exampleheroadventures",), False),
    ("Example Hero Adventures", "Example Hero", ("another",), True),
    ("Example Hero", "Example Hero by Ann Writer", ("examplehero",), True),  # the line's books hold the run's issues
])
def test_the_title_of_a_list_and_the_series(title, series, others, own):
    assert _belongs(title, series, others=others) is own


def test_an_annual_of_a_list_is_no_regular_issue():
    issues = [comic(1, "issue", "3"), comic(2, "issue", "7")]
    book = comic(3, "tpb", "1", [rng(4, 6, "Example Hero"), rng(1, 2, "Example Hero Annual")])
    cov = series_coverage("Example Hero", [*issues, book])
    assert {e["n"]: e["status"] for e in cov["numbers"]} == {
        "1": "missing", "2": "missing", "3": "issue", "4": "collected", "5": "collected", "6": "collected", "7": "issue"}
    assert cov["editions"][0]["other_ranges"] == ["Example Hero Annual #1–2"]
    annuals = series_coverage("Example Hero Annual", [comic(4, "annual", "3"), book])
    assert [(e["n"], e["status"]) for e in annuals["numbers"]] == [("1", "collected"), ("2", "collected"), ("3", "issue")]


def _add(db, series, number, fmt="issue", ranges=None, **values):
    c = Comic(path=f"/none/{series.key} {fmt} {number}.cbz", library_id=series.library_id, file_ext=".cbz", format=fmt,
              file_name=f"{series.name} {number}.cbz", series_name=series.name, series_id=series.id, number=str(number),
              number_value=float(number), year=2011, collected_json=json.dumps(ranges) if ranges else None,
              collected_status="found" if ranges else "na", **values)
    db.add(c)
    db.flush()
    return c


def test_another_series_of_the_library_on_the_page_on_home_and_for_a_new_book(libs):  # noqa: F811
    from app.api.library import finish_shelf, get_series

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        hero = Series(library_id=lib.id, key="listhero", name="List Hero", year=2011)
        other = Series(library_id=lib.id, key="listheroadventures@2011", name="List Hero Adventures", year=2011)
        db.add_all([hero, other])
        db.flush()
        for n in (1, 2, 4):
            _add(db, hero, n)
        book = _add(db, hero, 1, "tpb", [rng(1, 2, "List Hero"), rng(3, None, "List Hero Adventures")])
        assert other_titles(db, lib.id, hero.name) == {"listheroadventures"}
        user = User(username="list-reader", password_hash="x")
        db.add(user)
        db.flush()
        page = get_series(hero.id, db=db, user=user)
        assert [(m["label"], "in_comic" in m) for m in page["missing"]] == [("#3", False)]
        assert {e["n"]: e["status"] for e in page["coverage"]["numbers"]}["3"] == "missing"
        assert [x["status"] for x in finish_shelf(db, user) if x["id"] == hero.id] == ["one_gap"]
        # a new book of the title that lists both: the other title's numbers are no evidence for a run
        second = Series(library_id=lib.id, key="listhero@2015", name="List Hero", year=2015)
        db.add(second)
        db.flush()
        for n in (31, 32, 33):
            _add(db, second, n)
        new = SimpleNamespace(id=None, series_name="List Hero", year=2016, volume=None, special=False, file_name="x.cbz",
                              title=None, format="tpb", collected_json=json.dumps([
                                  rng(1, 2, "List Hero"), rng(31, 33, "List Hero Adventures")]))
        assert _reprinted_run(db, new, [hero, second]) is hero
        assert missing_numbers(hero, [book], frozenset()) == []
        db.rollback()
