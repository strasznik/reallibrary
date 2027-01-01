"""A merge covers the files that come later (services/merged_names.py): a new file of the merged series' name goes to
the series it was merged into, in a library folder and from the Dump (whose card says why), when the years fit the
merged series; the undo gives those files back and ends it."""

import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series, SeriesMerge
from app.services import merged_names, organizer, run_match, series_merge
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_user_series_kept import _series
from tests.test_v0_44_runs import _comics_lib, _dump_tpbs, _library_issues


def _merged(db, source: str, target: str, start: int = 2015, into: int = 2010):
    a, _ = _series(db, target, into, [1, 2, 3, 4, 5, 6])
    b, comics = _series(db, source, start, [1, 2, 3])
    done = series_merge.merge(db, b, a)
    return a, db.get(SeriesMerge, done["merge_id"]), comics


def _new(db, name: str, number: int, year: int) -> Comic:
    return _library_issues(db, name, [(str(number), year, "issue")])[0]


def _waiting(db, libs, name: str, number: int, year: int) -> OrganizeItem:  # noqa: F811
    comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {number:03d} ({year}).cbz"))
    comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(number), float(number)
    comic.year, comic.volume, comic.language = year, None, "en"
    organizer.propose(db, comic)
    db.flush()
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))


def test_a_later_issue_joins_the_merge_and_the_undo_gives_it_back(libs):  # noqa: F811
    with session_scope() as db:
        target, row, first = _merged(db, "Lchero Returns", "Lchero")
        late = _new(db, "Lchero Returns", 5, 2015)  # the target has a #5 of its own, the merged series had none
        copy = _new(db, "Lchero Returns", 1, 2015)
        assert late.series_id == copy.series_id == target.id and late.series_name == "Lchero"
        assert row.comics == 5
        other = _new(db, "Lchero Returns", 1, 2024)  # a later series of that name is none of the merge
        assert other.series_id != target.id and other.series_name == "Lchero Returns"
        early = _new(db, "Lchero Returns", 4, 1990)
        assert early.series_id not in (target.id, None)
        for c in (other, early):
            db.delete(c)
        db.flush()
        db.execute(Series.__table__.delete().where(Series.key.like("lcheroreturns%")))
        done = series_merge.undo(db, row.id)
        back = {late.id, copy.id, *(c.id for c in first)}
        assert set(done["comic_ids"]) == back and late.series_name == "Lchero Returns"
        assert _new(db, "Lchero Returns", 6, 2016).series_id == late.series_id != target.id
        db.rollback()


def test_a_file_named_with_the_word_issue_joins_it_too(libs):  # noqa: F811
    with session_scope() as db:
        target, _, _ = _merged(db, "Lcword Returns", "Lcword")
        lib = _comics_lib(db)
        late = import_file(db, make_cbz(libs / "Comics" / "House" / "Lcword Returns" / "Lcword Returns Issue 4 (2015).cbz"))
        assert late.library_id == lib.id
        assert (late.series_id, late.series_name, late.number) == (target.id, "Lcword", "4")
        db.rollback()


def test_a_run_merged_into_the_run_of_its_own_name_takes_its_later_issues_along(libs):  # noqa: F811
    with session_scope() as db:
        old, _ = _series(db, "Lcruns", 2010, [1, 2, 3, 4, 5, 6])
        young, _ = _series(db, "Lcruns", 2019, [1, 2, 3])
        assert old.id != young.id
        series_merge.merge(db, young, old)
        assert _new(db, "Lcruns", 4, 2019).series_id == old.id  # (#4 of 2010 is there: before, a new "Lcruns (2019)")
        db.rollback()


def test_a_run_still_there_keeps_its_own_issues(libs):  # noqa: F811
    with session_scope() as db:
        old, issues = _series(db, "Lcthere", 2005, [1, 2, 3, 119, 120])
        for c in issues[3:]:
            c.year = 2015  # a long run, still going on when the other one began
        young, _ = _series(db, "Lcthere", 2015, [1, 2, 3])
        target, _ = _series(db, "Lcthere Omega", 2010, [1, 2])
        series_merge.merge(db, young, target)
        assert _new(db, "Lcthere", 4, 2005).series_id == old.id
        assert _new(db, "Lcthere", 4, 2015).series_id == target.id  # where the 2015 run went
        assert _new(db, "Lcthere", 121, 2015).series_id == old.id
        db.rollback()


def test_a_merge_of_the_target_is_followed(libs):  # noqa: F811
    with session_scope() as db:
        middle, _row, _ = _merged(db, "Lcchain One", "Lcchain Two")
        last, _ = _series(db, "Lcchain Three", 2008, [1])
        done = series_merge.merge(db, middle, last)
        late = _new(db, "Lcchain One", 4, 2015)
        assert late.series_id == last.id
        series_merge.undo(db, done["merge_id"])
        assert _new(db, "Lcchain One", 5, 2015).series_id not in (last.id, None)
        db.rollback()


def test_a_merge_with_nothing_left_of_it_is_over(libs):  # noqa: F811
    with session_scope() as db:
        target, _row, first = _merged(db, "Lcgone Returns", "Lcgone")
        for c in first:
            db.delete(c)
        db.flush()
        assert _new(db, "Lcgone Returns", 4, 2015).series_id not in (target.id, None)
        db.rollback()


def test_the_name_the_user_types_is_the_users(libs):  # noqa: F811
    with session_scope() as db:
        target, _row, first = _merged(db, "Lctyped Returns", "Lctyped")
        first[0].series_name = "Lctyped Returns"
        assign_series(db, first[0], _comics_lib(db), manual=True)
        assert first[0].series_id != target.id and first[0].series_name == "Lctyped Returns"
        db.rollback()


def test_the_dump_proposes_the_merges_series_and_says_why(libs):  # noqa: F811
    with session_scope() as db:
        waits = _waiting(db, libs, "Lcdump Returns", 6, 2016)
        assert "/Lcdump Returns/" in waits.dest_path
        target, row, _first = _merged(db, "Lcdump Returns", "Lcdump")
        # the proposal already waiting is made anew by the merge
        item = _waiting(db, libs, "Lcdump Returns", 5, 2015)
        for i in (waits, item):
            card = run_match.card(db, i)
            assert card["target"]["series_id"] == target.id and card["check"] is None and card["line"] is None
            assert card["reasons"] == ['"Lcdump Returns" was merged into this series'] and not card["uncertain"]
            assert "/Lcdump/" in i.dest_path
        label = organizer.dump_group_keys(db, [(item, item.comic)])[item.comic_id]
        assert label.endswith(f"|run{target.id}")
        found = organizer.existing_series(db, item, item.comic, target=organizer.label_target(f"run{target.id}"))
        assert found["id"] == target.id and found["joins"] and "Lcdump Returns" in found["merged"]
        assert (target.library_id, "lcdumpreturns") in merged_names.names(db)  # (the search for files that join a series)
        organizer.apply_item(db, item, allow_duplicate=True)
        comic = db.get(Comic, item.comic_id)
        assert comic.series_id == target.id and comic.series_name == "Lcdump" and comic.edition_line is None
        assert comic.id in {cid for cid, _ in json.loads(row.comics_json)}
        # the user's start year is the user's; the undo ends the rest
        organizer.update_item(db, waits, {"run_year": 2016})
        assert organizer.accept_target(db, waits, waits.comic) == ("owner_year", 2016)
        organizer.update_item(db, waits, {"run_year": None})
        assert organizer.accept_target(db, waits, waits.comic) == ("series", target.id)
        series_merge.undo(db, row.id)
        assert comic.series_id != target.id and comic.series_name == "Lcdump Returns"
        assert (run_match.stored_target(waits) or ("", comic.series_id))[1] == comic.series_id
        assert "/Lcdump Returns/" in waits.dest_path


def test_a_collected_edition_of_a_merged_series(libs):  # noqa: F811
    with session_scope() as db:
        target, _row, _ = _merged(db, "Lcbooks Returns", "Lcbooks")
        book, later = _dump_tpbs(db, libs, "Lcbooks Returns", [("v01 - First Light", "1", 2016),
                                                               ("v01 - Another Dawn", "1", 2025)])
        later.collected_json = json.dumps([{"title": "Lcbooks Returns", "start": "1", "end": "5", "year": 2024}])
        db.scalar(select(SeriesMerge).where(SeriesMerge.id == _row.id)).source_json = json.dumps(
            {**json.loads(_row.source_json), "run_start": 2015})
        for comic in (book, later):
            organizer.propose(db, comic)
        db.flush()
        targets = [organizer.accept_target(db, i, i.comic) for i in (
            db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)) for c in (book, later))]
        assert targets[0] == ("series", target.id) and targets[1] != ("series", target.id)  # its list: another run
        db.rollback()


def test_a_merged_magazine_and_a_merged_manga(libs):  # noqa: F811
    with session_scope() as db:
        for kind in ("magazine", "manga"):
            lib = db.scalar(select(Library).where(Library.kind == kind)) or Library(
                name=f"Lc{kind}", path=str(libs / f"Lc{kind}"), kind=kind)
            db.add(lib)
            db.flush()
            made = []
            for name, n in (("Lcgadget Weekly", 1), ("Lcgadget", 2), ("Lcgadget", 3)):
                c = Comic(library_id=lib.id, library=lib, path=f"{lib.path}/{name} {n}.cbz", file_name=f"{name} {n}.cbz",
                          file_ext="cbz", format="issue" if kind == "magazine" else "manga", series_name=name,
                          number=str(n), number_value=float(n), year=2020 + n)
                db.add(c)
                db.flush()
                made.append(c)
                if n < 3:
                    assign_series(db, c, lib)
                    db.flush()
            target, source = db.get(Series, made[0].series_id), db.get(Series, made[1].series_id)
            assert target.id != source.id, kind
            series_merge.merge(db, source, target)
            assign_series(db, made[2], lib)
            assert made[2].series_id == target.id and made[2].series_name == "Lcgadget Weekly", kind
        db.rollback()
