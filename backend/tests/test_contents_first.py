"""What an edition collects names its run (services/contents.py): a book called after its story goes to the run its
collected list says it reprints, in the series report and in the Dump, and never on a misread or a themed list."""

import dataclasses
import json
from collections import Counter

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Series
from app.services import contents, organizer, run_match, series_match as M, series_report
from app.services.library import assign_series
from tests.test_run_match import _edition, _run
from tests.test_series_report import _book, _groups
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib

KNOWN = ["Cfhero", "Cfhero Family", "Mighty Cfhero", "Cflong Name Of Heroes", "Cfother"]


@pytest.fixture(autouse=True)
def _fresh():
    run_match._titles.clear()
    yield
    run_match._titles.clear()


def _rec(name: str, *ranges, rid: int = 1, year: int | None = 2015, number=None, fmt: str = "tpb", writers=()) -> M.Rec:
    return M.Rec(id=rid, name=name, fmt=fmt, year=year, number=number, writers=frozenset(writers), ranges=tuple(
        {"title": t, "start": str(a), "end": str(b), "year": y} for t, a, b, y in ranges))


def _view(name: str, run: int, numbers=range(1, 13), sid: int = 7) -> M.SeriesView:
    return M.SeriesView(id=sid, name=name, run=run, exact=True, members=[
        M.Rec(id=1000 + n, name=name, fmt="issue", number=float(n), year=run + n // 12) for n in numbers])


def _ask(rec: M.Rec, *views: M.SeriesView, catalogue=None, listed=None):
    return contents.answer(rec, contents.Titles(KNOWN), lambda h: [v for v in views if M.line_of(v.name).head == h],
                           catalogue, listed=listed)


def test_a_book_named_after_its_story_is_its_runs():
    got = _ask(_rec("Cfhero: The Long Night", ("Cfhero", 7, 12, 2014)), _view("Cfhero", 2014))
    assert got.sure and got.decision.action == "join" and got.decision.series_id == 7
    assert got.reasons[0] == "it collects Cfhero #7-12 (2014)" and contents.IN_NAME in got.reasons
    # its own title is the matcher's question, not this one
    assert _ask(_rec("Cfhero", ("Cfhero", 7, 12, 2014)), _view("Cfhero", 2014)) is None
    assert _ask(_rec("Cfhero Epic Collection: The Long Night", ("Cfhero", 7, 12, 2014)), _view("Cfhero", 2014)) is None


def test_a_misread_title_is_a_known_one_or_nothing():
    titles = contents.Titles(KNOWN)
    assert titles.find("Cflong Nane Of Heroes") == "cflongnameofheroes"
    assert titles.find("Material from Cfhero") == "cfhero"
    assert titles.find("Cfhera") is None  # a short title is never corrected
    assert _ask(_rec("Unknown Tale", ("Never Heard Of It", 1, 6, None))) is None


def test_a_title_only_the_list_knows():
    # another name than the book's: a proposal; the book's own name spells it too: sure
    other = _ask(_rec("Unknown Tale", ("Never Heard Of It", 1, 6, 2014)))
    assert (other.main.name, other.main.known, other.decision.action, other.decision.run) == \
        ("Never Heard Of It", False, "new", 2014) and not other.sure
    own = _ask(_rec("Never Heard Of It: First Steps", ("Never Heard Of It", 1, 6, 2014)))
    assert own.sure and own.decision.run == 2014
    # the AI's list is a proposal, whatever it says
    guessed = dataclasses.replace(_rec("Never Heard Of It: First Steps", ("Never Heard Of It", 1, 6, 2014)), guessed=True)
    assert not _ask(guessed).sure
    # scraps of a page are no titles
    for scrap in ("written by the famous Ann", "Ne_er He@rd", "for the first time ever collected here"):
        assert _ask(_rec("Unknown Tale", (scrap, 1, 6, 2014))) is None, scrap


def test_its_own_title_in_the_list_keeps_a_book():
    rec = _rec("Cfhero Corps", ("Cfhero Corps", 4, 4, None), ("Cfhero", 337, 340, 1966))
    assert _ask(rec, _view("Cfhero", 1966)) is None


def test_numbers_beyond_the_start_of_the_next_run_are_not_sure():
    old, new = _view("Cfhero", 1996, range(1, 14), sid=8), _view("Cfhero", 1998, range(1, 30), sid=9)
    assert not _ask(_rec("Cfhero: Homecoming", ("Cfhero", 17, 24, 1996)), old, new).sure  # a misread 1998
    assert _ask(_rec("Cfhero: Homecoming", ("Cfhero", 7, 12, 1996)), old, new).sure


def test_a_damaged_title_takes_the_books_own_spelling():
    got = _ask(_rec("Nebula Centurion: The Return", ("Webula Centurion", 1, 6, 2014)))
    assert got.main.name == "Nebula Centurion" and got.sure
    assert contents._own_spelling("H-Treme 4-Force", ("X-Treme X-Force by Ann Writer",)) == "X-Treme X-Force"
    assert contents._own_spelling("Nebula: Centurion", ("Nebula - Centurion v01",)) == "Nebula: Centurion"
    assert contents._own_spelling("Nebula 2099", ("Nebula 2009",)) == "Nebula 2099"  # a number is part of the title
    assert contents._own_spelling("Hera", ("Hero",)) == "Hera"  # too short to tell


def test_a_list_cut_short_does_not_move_a_book_out_of_its_own_title():
    volumes = {1: {"name": "Mighty Cfhero", "start_year": 2014, "count_of_issues": 30, "publisher": None}}
    titles = contents.Titles([*KNOWN, "Mighty Cfhero"])
    rec = _rec("Mighty Cfhero by Ann Writer", ("Cfhero", 17, 21, 2014))
    assert contents.answer(rec, titles, lambda _h: [], volumes) is None


def test_a_run_year_nobody_else_knows_is_not_sure():
    late = _rec("Cfhero: The Long Night", ("Cfhero", 20, 25, 2014), year=2023)
    got = _ask(late)
    assert got is not None and not got.sure and got.decision.action == "new" and got.decision.run == 2014
    assert _ask(late, listed=Counter({("cfhero", 2014): 3})).sure  # two other books name that run
    # the first issues of a run, printed when they came out, confirm the year by themselves
    assert _ask(_rec("Cfhero: First Light", ("Cfhero", 1, 5, 2014), year=2015)).sure
    # ComicVine lists the title's runs, also later ones, and none of that year: a misread year
    cat = {1: {"name": "Cfhero", "start_year": 2001, "count_of_issues": 40, "publisher": None},
           2: {"name": "Cfhero", "start_year": 2018, "count_of_issues": 30, "publisher": None}}
    assert _ask(late, catalogue=cat) is None


def test_what_is_never_sure():
    run = _view("Cfhero", 2014)
    # the book's name begins with a longer title than the list's: a line cut short by the page reader
    got = _ask(_rec("Mighty Cfhero by Ann Writer", ("Cfhero", 7, 12, 2014)), run)
    assert got is not None and not got.sure
    # no year in the list
    got = _ask(_rec("Cfhero: The Long Night", ("Cfhero", 7, 12, None)), run)
    assert got is None or not got.sure
    # two years for one title are a question
    assert _ask(_rec("Cfhero: The Long Night", ("Cfhero", 7, 9, 2014), ("Cfhero", 1, 3, 2001)), run) is None
    assert _ask(_rec("Cfhero: The Long Night", ("Cfhero", 7, 9, 2014), ("Cfhero HI", 1, 3, 2001)), run) is None


def test_a_themed_book_or_a_crossover_has_no_run():
    run = _view("Cfhero", 2014, numbers=range(1, 60))
    picked = [("Cfhero", n, n, 2014) for n in (3, 19, 34, 51)]
    assert _ask(_rec("The Saga Of Somebody", *picked), run) is None  # single issues from many years
    assert _ask(_rec("Big Event", ("Cfhero", 7, 9, 2014), ("Cfother", 1, 3, 2014)), run) is None
    # nearly all of it in one stretch, under a name that is no title: offered, not sure
    got = _ask(_rec("The Secret Tale", ("Cfhero", 7, 12, 2014)), run)
    assert got is not None and not got.sure
    # a book whose own name is a known run's title is that title's, whatever one line of its list says
    assert _ask(_rec("Cfother", ("Cfhero", 7, 12, 2014)), run, _view("Cfother", 2010, sid=8)) is None


def test_the_volumes_of_a_line_are_asked_together():
    titles = contents.Titles(KNOWN)
    run, books = _view("Cfhero", 2014, numbers=range(1, 40)), [
        _rec("Cfhero: Long Line", ("Cfhero", 6 * n - 5, 6 * n, 2014), rid=n, number=float(n)) for n in (1, 2, 3)]
    unread = _rec("Cfhero: Long Line", rid=4, number=4.0)
    answers = {b.id: _ask(b, run) for b in books}
    split, follow = contents.lines([(5, b) for b in (*books, unread)], answers, titles, lambda r: False)
    assert not split and follow[4] in (1, 2, 3)  # the volume without a list goes with the others
    split, follow = contents.lines([(5, b) for b in (*books, unread)], answers, titles, lambda r: r.id == 4)
    assert split == {1, 2, 3} and not follow  # one of them stays: check first
    other = _rec("Cfhero: Long Line", ("Cfhero", 1, 6, 2020), rid=5, number=5.0, year=2021)
    answers[5] = _ask(other, _view("Cfhero", 2020, sid=9))
    split, _ = contents.lines([(5, b) for b in (*books, other)], answers, titles, lambda r: False)
    assert split == {1, 2, 3, 5}  # its volumes go to two runs


def test_report_files_story_books_into_their_run_and_undoes(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Cfrep", 2014, numbers=range(1, 13))
        books = [_book(db, "Cfrep - Long Line", f"v0{n}", str(n), 2015 + n, head="Cfrep", first=6 * n - 5, last=6 * n,
                       run_year=2014) for n in (1, 2)]
        story = _book(db, "Cfrep: The Early Story", "v01", "1", 2003, head="Cfrep", first=1, last=5, run_year=2002)
        assert run.id not in {b.series_id for b in (*books, story)}
        groups = _groups(db, "Cfrep")
        merge = next(g for g in groups if g["action"] == "merge")
        assert merge["target"]["series_id"] == run.id and merge["confidence"] == "high" and merge["count"] == 2
        new = next(g for g in groups if g["action"] == "new")
        assert new["target"]["name"] == "Cfrep" and new["target"]["run"] == 2002  # the run's title, not the book's
        old = [(b.series_id, b.series_name) for b in books]
        fix = series_report.apply(db, merge["id"])["fix_id"]
        assert {(b.series_id, b.series_name, b.edition_line) for b in books} == {(run.id, "Cfrep", "Cfrep - Long Line")}
        # a rescan reads the file's own name again: it stays in its run
        books[0].series_name = "Cfrep - Long Line"
        assign_series(db, books[0], _comics_lib(db))
        assert books[0].series_id == run.id and books[0].series_name == "Cfrep"
        assert not [g for g in _groups(db, "Cfrep") if g["action"] == "merge"]  # nothing left to propose
        series_report.undo(db, fix)
        db.flush()
        assert [(b.series_id, b.series_name) for b in books] == old


def test_report_keeps_unsure_books_out_of_the_certain_group(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Cfloose", 2014, numbers=range(1, 13))
        _book(db, "Cfloose by Ann Writer", "v01", "1", 2015, head="Cfloose", first=1, last=6, run_year=2014)
        _book(db, "A Tale Of Cfpeople", "v01", "1", 2016, head="Cfloose", first=7, last=12, run_year=2014)
        mine = [g for g in _groups(db, "Cfloose") if g["target"]["series_id"] == run.id]
        assert sorted((g["confidence"], g["count"]) for g in mine) == [("high", 1), ("medium", 1)]


def test_report_offers_strong_evidence_against_a_decision_by_hand(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Cfhand", 2014, numbers=range(1, 13))
        book = _book(db, "Cfhand: Pinned Line", "v01", "1", 2015, head="Cfhand", first=7, last=12, run_year=2014)
        mine = db.get(Series, book.series_id)
        mine.name_locked, mine.name_locked_by = True, "owner"
        db.flush()
        group = next(g for g in _groups(db, "Cfhand") if book.id in {i["id"] for i in g["items"]})
        assert group["by_hand"] and group["target"]["series_id"] == run.id
        assert group["notes"][0].startswith("includes your series Cfhand: Pinned Line")


def test_report_two_adjacent_runs_the_lists_know_stay_two(libs):  # noqa: F811
    with session_scope() as db:
        first = _run(db, "Cfnear", 2014, numbers=range(1, 13))
        for n in (1, 2):
            _book(db, "Cfnear by Ann Writer", f"v0{n}", str(n), 2015, head="Cfnear", first=6 * n - 5, last=6 * n,
                  run_year=2014)
        books = [_book(db, "Cfnear: Second Start", f"v0{n}", str(n), 2016, head="Cfnear", first=6 * n - 5, last=6 * n,
                       run_year=2015, writer="Bob Writer") for n in (1, 2)]
        group = next(g for g in _groups(db, "Cfnear") if books[0].id in {i["id"] for i in g["items"]})
        assert group["action"] == "new" and group["target"]["run"] == 2015 != first.run_start
        assert series_report.NEAR_NEW not in group["notes"]


def test_dump_files_a_story_book_into_its_run(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Cfdump", 2014, numbers=range(1, 13))
        item = _edition(db, libs, "Cfdump - Long Night", "v01", "1", 2015, first=7, last=12, run_year=2014,
                        head="Cfdump")
        card = run_match.card(db, item)
        assert card["target"]["series_id"] == run.id and card["target"]["name"] == "Cfdump" and not card["uncertain"]
        assert card["line"] == "Cfdump - Long Night" and card["contents"] is None
        assert "/Cfdump/" in item.dest_path
        organizer.apply_item(db, item, allow_duplicate=True)
        comic = db.get(Comic, item.comic_id)
        assert (comic.series_id, comic.series_name, comic.edition_line) == (run.id, "Cfdump", "Cfdump - Long Night")


def test_dump_starts_the_run_under_its_own_title(libs):  # noqa: F811
    with session_scope() as db:
        _run(db, "Cfstart", 1990, numbers=range(1, 5))  # the title is known, this run is not
        item = _edition(db, libs, "Cfstart - First Light", "v01", "1", 2015, first=1, last=5, run_year=2014,
                        head="Cfstart")
        card = run_match.card(db, item)
        assert card["target"] == {"series_id": None, "name": "Cfstart", "year": 2014, "count": 0, "new": True}
        organizer.apply_item(db, item, allow_duplicate=True)
        comic = db.get(Comic, item.comic_id)
        series = db.get(Series, comic.series_id)
        assert (series.name, series.year, series.run_start) == ("Cfstart", 2014, 2014)
        assert comic.edition_line == "Cfstart - First Light"


def test_dump_only_shows_what_is_not_sure_and_files_it_on_a_click(libs):  # noqa: F811
    with session_scope() as db:
        run = _run(db, "Cfclick", 2014, numbers=range(1, 13))
        item = _edition(db, libs, "Secret Tale Of Cfpeople", "v01", "1", 2015, first=7, last=12, run_year=2014,
                        head="Cfclick")
        card = run_match.card(db, item)
        assert card["target"] is None and not card["uncertain"]
        assert card["contents"]["series_id"] == run.id and card["contents"]["name"] == "Cfclick"
        organizer.update_item(db, item, {"run_choice": "c"}, propagate=False)
        card = run_match.card(db, item)
        assert card["choice"] == "c" and card["target"]["series_id"] == run.id and card["check"] is None
        organizer.apply_item(db, item, allow_duplicate=True)
        assert db.get(Comic, item.comic_id).series_id == run.id


def test_dump_leaves_a_name_the_user_typed_and_a_line_the_library_holds(libs):  # noqa: F811
    with session_scope() as db:
        _run(db, "Cfkeep", 2014, numbers=range(1, 13))
        item = _edition(db, libs, "Cfkeep - Typed Line", "v01", "1", 2015, first=7, last=12, run_year=2014,
                        head="Cfkeep")
        assert json.loads(item.match_json)["decision"]["title"] == "Cfkeep"
        organizer.update_item(db, item, {"series": "Cfkeep - My Line"}, propagate=False)
        card = run_match.card(db, item)
        assert card["target"] is None and card["contents"]["name"] == "Cfkeep"
        held = _book(db, "Cfkeep - Held Line", "v01", "1", 2015, head="Cfkeep", first=1, last=6, run_year=2014)
        item = _edition(db, libs, "Cfkeep - Held Line", "v02", "2", 2016, first=7, last=12, run_year=2014,
                        head="Cfkeep")
        organizer.apply_item(db, item, allow_duplicate=True)
        assert db.get(Comic, item.comic_id).series_id == held.series_id  # next to its first volume
        assert db.scalar(select(Series.key).where(Series.id == held.series_id)).startswith("cfkeepheldline")


@pytest.mark.parametrize(("bad", "least"), [(0.0, 1.0), (0.1, 0.97)])
def test_sure_answers_on_badly_read_lists(bad, least):
    """scripts/series_bench/contents_bench.py: synthetic libraries with a known answer."""
    import random
    import sys
    from pathlib import Path

    folder = Path(__file__).resolve().parents[2] / "scripts" / "series_bench"
    if not folder.is_dir():
        pytest.skip("scripts are not here")
    sys.path.insert(0, str(folder))
    try:
        from contents_bench import library
    finally:
        sys.path.remove(str(folder))
    right = wrong = 0
    for seed in (1, 2):
        names, books, views, catalogue = library(random.Random(seed), bad)
        titles = contents.Titles(names)
        listed = contents.listed_runs([b for b, _, _ in books], titles)
        for rec, answer, _ in books:
            got = contents.answer(rec, titles, lambda h: views.get(h, []), catalogue, listed=listed)
            if got is not None and got.sure:
                right, wrong = right + (answer == (got.main.head, got.decision.run)), wrong + (
                    answer != (got.main.head, got.decision.run))
    assert right > 300 and right / (right + wrong) >= least
