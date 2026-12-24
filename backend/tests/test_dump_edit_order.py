"""The last thing the user said about a Dump file wins: a series typed after a run was picked from the list."""

import json

from app.db import session_scope
from app.models import Comic, OrganizeItem, Series
from app.services import organizer, run_match
from tests.test_run_match import _run
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _item(db, libs, name: str) -> OrganizeItem:  # noqa: F811
    return organizer.propose(db, import_file(db, make_cbz(libs / "Dump" / f"{name}.cbz")))


def test_a_series_typed_after_a_pick_wins_over_the_pick(libs):  # noqa: F811
    with session_scope() as db:
        picked = _run(db, "Orlast Hero", 2014)
        item = _item(db, libs, "Orlast Hero 009 (2014)")
        organizer.update_item(db, item, {"series": "Orlast Hero", "run_choice": f"s:{picked.id}"})
        assert organizer.accept_target(db, item, item.comic) == ("series", picked.id)
        # another spelling of the same name is no other series: the pick stays
        organizer.update_item(db, item, {"series": "ORLAST HERO"})
        assert run_match.load(item)["choice"] == {"series_id": picked.id}
        # ... and so do edits of other fields
        organizer.update_item(db, item, {"number": "10", "title": "Night"})
        assert run_match.load(item)["choice"] == {"series_id": picked.id}
        organizer.update_item(db, item, {"series": "Orlast Team"})
        assert "choice" not in run_match.load(item)
        assert "/Orlast Team/" in item.dest_path
        organizer.apply_item(db, item)
        comic = db.get(Comic, item.comic_id)
        assert comic.series_id != picked.id and comic.series_name == "Orlast Team" and not comic.edition_line
        assert db.get(Series, comic.series_id).name == "Orlast Team"


def test_a_pick_and_a_name_sent_together_both_count(libs):  # noqa: F811
    with session_scope() as db:
        picked = _run(db, "Orboth Hero", 2014)
        item = _item(db, libs, "Orother Name 004 (2014)")
        organizer.update_item(db, item, {"series": "Orboth Hero", "run_choice": f"s:{picked.id}"})  # a suggestion clicked
        assert run_match.load(item)["choice"] == {"series_id": picked.id}
        organizer.propose(db, item.comic)  # and no re-proposal takes it away
        assert organizer.accept_target(db, item, item.comic) == ("series", picked.id)


def test_the_files_that_follow_a_new_name_lose_their_pick_too(libs):  # noqa: F811
    with session_scope() as db:
        picked = _run(db, "Orgroup Hero", 2014)
        first = _item(db, libs, "Orgroup Hero 009 (2014)")
        second = _item(db, libs, "Orgroup Hero 010 (2014)")
        db.flush()
        for item in (first, second):  # the pick of a whole frame: one edit per file
            organizer.update_item(db, item, {"run_choice": f"s:{picked.id}"}, propagate=False)
        organizer.update_item(db, first, {"series": "Orgroup Team"})
        assert second.series == "Orgroup Team" and "series" not in json.loads(second.edited_json)
        for item in (first, second):
            assert "choice" not in run_match.load(item) and "/Orgroup Team/" in item.dest_path


def test_only_the_user_makes_an_edit_newer(libs):  # noqa: F811
    """The latest edit leads the files of a series nobody edited, whatever the app did to the cards since."""
    with session_scope() as db:
        items = [_item(db, libs, f"Orlead Hero {n:03} (2016)") for n in range(1, 5)]
        db.flush()
        organizer.update_item(db, items[1], {"publisher": "Older House"})
        organizer.update_item(db, items[0], {"publisher": "Newer House"})
        ids, edited_at = [i.id for i in items], [i.updated_at for i in items[:2]]
        assert [i.publisher for i in items] == ["Newer House", "Older House", "Newer House", "Newer House"]
    with session_scope() as db:
        organizer.apply_item(db, db.get(OrganizeItem, ids[3]))  # (its series changes the others' run answers)
    for order in ((0, 1, 2), (1, 0, 2)):
        with session_scope() as db:
            for n in order:
                organizer.propose(db, db.get(OrganizeItem, ids[n]).comic)
        with session_scope() as db:
            items = [db.get(OrganizeItem, i) for i in ids[:3]]
            assert [i.publisher for i in items] == ["Newer House", "Older House", "Newer House"]
            assert [i.updated_at for i in items[:2]] == edited_at
    with session_scope() as db:  # a failed accept is no edit either; the user's next change is one
        item = db.get(OrganizeItem, ids[1])
        item.status, item.message = "error", "Permission denied"
        db.flush()
        assert item.updated_at == edited_at[1]
        organizer.update_item(db, item, {"title": "Typed Later"})
        assert item.updated_at > edited_at[0]
