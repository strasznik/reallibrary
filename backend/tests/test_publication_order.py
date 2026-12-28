"""A character's comics by when their stories were first published (services/publication_order.py): blocks per writer,
guests, what the user changed, the lock. Made-up titles only."""

import json

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import ReadProgress, StoryDate, Tag, User
from app.services import order_corrections, publication_order, story_dates
from tests.test_story_dates import Shelf
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

NAME = "Lantern Zed"


@pytest.fixture()
def shelf(libs):  # noqa: F811
    with session_scope() as db:
        made = Shelf(db, "Publication order")
        made.user = db.scalar(select(User.id).order_by(User.id))
        yield made
        db.rollback()


def view(shelf, name=NAME, **more):
    shelf.db.flush()
    return publication_order.view(shelf.db, shelf.user, name, "comic", admin=True, **more)


def shape(page) -> list:
    """[(writers, from, to, [ids])]"""
    return [(b["writers"], b["from"], b["to"], [i["id"] for i in b["items"]]) for b in page["blocks"]]


def ids(comics) -> list[int]:
    return [c.id for c in (comics.values() if isinstance(comics, dict) else comics)]


def plan_of(shelf, **changes):
    plan = publication_order.ensure(shelf.db, NAME, "comic")
    order_corrections.write(plan, {"out": set(), "in": set(), "moves": []} | changes)
    shelf.db.flush()
    return plan


def test_blocks_of_consecutive_writers(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    ann, bob = shelf.run(s, 1, 6, 1998), shelf.run(s, 7, 14, 1998, by=["Bob Other"], month=7)
    back = shelf.run(s, 15, 18, 1999, month=3)
    assert shape(view(shelf)) == [(["Ann Writer"], 1998, 1998, ids(ann)), (["Bob Other"], 1998, 1999, ids(bob)),
                                  (["Ann Writer"], 1999, 1999, ids(back))]


def test_a_fill_in_does_not_end_a_writers_run(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    shelf.run(s, 1, 6, 1998)
    fill = shelf.run(s, 7, 7, 1998, by=["Guest Hand"], month=7)
    shelf.run(s, 8, 12, 1998, month=8)
    page = view(shelf)
    assert [b["writers"] for b in page["blocks"]] == [["Ann Writer"]]
    assert page["blocks"][0]["items"][6]["id"] == fill[7].id and page["blocks"][0]["items"][6]["writers"] == ["Guest Hand"]


def test_titles_beside_each_other_keep_their_blocks(shelf):
    main = shelf.series(NAME, start=1998, source="comicvine")
    side = shelf.series(f"{NAME}: Night Shift", start=1998, source="comicvine")
    ann = shelf.run(main, 1, 12, 1998)
    bob = shelf.run(side, 1, 6, 1998, by=["Bob Other"], month=4)
    assert [(w, i) for w, _, _, i in shape(view(shelf))] == [(["Ann Writer"], ids(ann)), (["Bob Other"], ids(bob))]


def test_a_writers_two_series_are_one_block_and_a_long_pause_is_not(shelf):
    one, two, three = (shelf.series(f"{NAME}{x}", start=1998, source="comicvine") for x in ("", " Returns", " Forever"))
    a = shelf.run(one, 1, 6, 1998)
    b = shelf.run(two, 1, 3, 1998, by=["A. Writer"], month=9)
    bob = shelf.run(one, 7, 12, 2000, by=["Bob Other"])
    c = shelf.run(three, 1, 3, 2005)
    assert [(w, i) for w, _, _, i in shape(view(shelf))] == [
        (["Ann Writer"], ids(a) + ids(b)), (["Bob Other"], ids(bob)), (["Ann Writer"], ids(c))]


def test_editions_that_overlap_stand_next_to_each_other(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    issues = shelf.run(s, 1, 30, 1998)
    for n in (12, 13):
        issues[n].missing = True  # the library has no files of these
    small = shelf.comic(s, 2, 2024, fmt="tpb", by=["Ann Writer"], holds=[(NAME, 1998, 7, 12)])
    big = shelf.comic(shelf.series(f"{NAME} Omnibus"), 1, 2010, fmt="omnibus", by=["Ann Writer"],
                      holds=[(NAME, 1998, 7, 30)])
    page = view(shelf)
    order = [i["id"] for i in page["blocks"][0]["items"]]
    assert len(page["blocks"]) == 1 and order.index(big.id) + 1 == order.index(small.id)
    shown = {i["id"]: i for i in page["blocks"][0]["items"]}
    assert shown[small.id]["issues"] == "#7–12" and shown[big.id]["issues"] == "#7–30"
    assert (shown[small.id]["first"], shown[small.id]["year"]) == ((1998, 7), 2024)


def test_comics_without_a_date_are_shown_apart(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    issues = shelf.run(s, 1, 3, 1998)
    two, one = shelf.comic(s, 2, 2026, fmt="tpb"), shelf.comic(s, 1, 1998, fmt="tpb")
    page = view(shelf)
    assert shape(page)[0][3] == ids(issues) and len(page["blocks"]) == 1
    assert [i["id"] for i in page["undated"]] == [one.id, two.id] and page["undated"][1]["year"] == 2026
    assert page["count"] == 5 and page["ask_ai"] == 2


def test_guests_are_left_out_until_asked_for(shelf):
    own = shelf.run(shelf.series(NAME, start=1998, source="comicvine"), 1, 3, 1998)
    other = shelf.series("Copper Moth", start=1998, source="comicvine")
    tag = Tag(name=NAME, kind="character")
    guest = shelf.comic(other, 5, 1999, 2, by=["Bob Other"])
    titled = shelf.comic(other, 6, 1999, 3, by=["Bob Other"], title=f"Enter {NAME}!")
    about = shelf.comic(shelf.series("Zed Library"), 1, 2015, fmt="tpb", holds=[(NAME, 1998, 1, 3)])
    for c in (guest, titled, about):
        c.tags.append(tag)
    page = view(shelf)
    shown = {i for *_, items in shape(page) for i in items}
    assert shown == {*ids(own), titled.id, about.id} and page["guests"] == 1 and not page["with_guests"]
    page = view(shelf, with_guests=True)
    assert [i["guest"] for b in page["blocks"] for i in b["items"] if i["id"] == guest.id] == [True]
    plan_of(shelf, **{"in": {guest.id}})
    assert guest.id in {i for *_, items in shape(view(shelf)) for i in items}


def test_somebody_who_only_guests_is_shown(shelf):
    other = shelf.series("Copper Moth", start=1998, source="comicvine")
    c = shelf.comic(other, 5, 1999, 2, by=["Bob Other"])
    c.tags.append(Tag(name="Tin Falcon", kind="character"))
    page = view(shelf, "Tin Falcon")
    assert shape(page)[0][3] == [c.id] and page["guests"] == 0


def test_a_team_by_its_tag(shelf):
    c = shelf.comic(shelf.series("Copper Moth", start=1998, source="comicvine"), 5, 1999, 2)
    c.tags.append(Tag(name=NAME, kind="team"))
    shelf.run(shelf.series(NAME, start=1998, source="comicvine"), 1, 2, 1998)
    page = view(shelf, with_guests=True)
    assert page["guests"] == 1 and c.id in {i for *_, items in shape(page) for i in items}


def test_the_next_one_to_read(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    issues = shelf.run(s, 1, 8, 1998)
    book = shelf.comic(s, 1, 2010, fmt="tpb", by=["Ann Writer"], holds=[(NAME, 1998, 2, 5)])
    page = view(shelf)
    assert page["next_id"] == issues[1].id and page["read"] == 0
    for c in (issues[1], book):
        shelf.db.add(ReadProgress(user_id=shelf.user, comic_id=c.id, completed=True))
    shelf.db.add(ReadProgress(user_id=shelf.user, comic_id=issues[6].id, page=3))
    page = view(shelf)
    assert page["next_id"] == issues[6].id and page["read"] == 2
    inside = [i["id"] for i in page["blocks"][0]["items"] if i["read_inside"]]
    assert inside == [issues[n].id for n in (2, 3, 4, 5)]  # shown, only passed over


def test_an_edition_with_something_unknown_in_it_is_not_taken_for_read(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    issues = shelf.run(s, 1, 6, 1998)
    held, unread = (NAME, 1998, 1, 3), ("Wholly Unknown Title", None, 1, 1)
    same = shelf.comic(s, 1, 2010, fmt="tpb", by=["Ann Writer"], holds=[held])
    more = shelf.comic(s, 2, 2011, fmt="tpb", by=["Ann Writer"], holds=[held, unread])
    vague = shelf.comic(s, 3, 2012, fmt="tpb", by=["Ann Writer"], holds=[held])
    vague.collected_json = json.dumps([*json.loads(vague.collected_json), {"title": "A new short story"}])
    for n in (1, 2, 3):
        shelf.db.add(ReadProgress(user_id=shelf.user, comic_id=issues[n].id, completed=True))
    page = view(shelf)
    assert [i["id"] for b in page["blocks"] for i in b["items"] if i["read_inside"]] == [same.id]
    assert page["next_id"] in (more.id, vague.id)


def test_a_new_comic_falls_into_place_and_is_marked(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    held = shelf.run(s, 1, 6, 1998)
    held[3].missing = True
    plan = plan_of(shelf, moves=[{"id": held[6].id, "anchor": held[1].id, "side": "after"}])
    held[3].missing = False
    page = view(shelf)
    order = [i["id"] for i in page["blocks"][0]["items"]]
    assert order == [held[n].id for n in (1, 6, 2, 3, 4, 5)]
    assert [i["id"] for i in page["blocks"][0]["items"] if i["new"]] == [held[3].id] and page["plan"]["new"] == 1
    assert publication_order.brief(shelf.db, plan) == {"comic_count": 6, "new_matching": 1}
    assert publication_order.recalculate(shelf.db, plan)["added"] == 1
    page = view(shelf)
    assert [i["id"] for i in page["blocks"][0]["items"]] == order and page["plan"]["new"] == 0


def test_what_the_user_took_out_and_moved(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    held = shelf.run(s, 1, 4, 1998)
    book = shelf.comic(s, 1, 2010, fmt="tpb")
    plan_of(shelf, out={held[2].id}, moves=[{"id": book.id, "anchor": held[1].id, "side": "before"}])
    page = view(shelf)
    assert [i["id"] for i in page["blocks"][0]["items"]] == [book.id, held[1].id, held[3].id, held[4].id]
    assert page["undated"] == [] and [i["id"] for i in page["out"]] == [held[2].id]
    assert page["blocks"][0]["items"][0]["moved"] and page["blocks"][0]["from"] == 1998


def test_the_users_date_and_writer(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    held = shelf.run(s, 1, 4, 1998)
    book = shelf.comic(s, 1, 2010, fmt="tpb")
    shelf.db.add(StoryDate(comic_id=book.id, source="user", year=1995, writer="Old Hand"))
    page = view(shelf)
    assert shape(page) == [(["Old Hand"], 1995, 1995, [book.id]), (["Ann Writer"], 1998, 1998, ids(held))]
    assert [(b["items"][0]["set_date"], b["items"][0]["set_writer"]) for b in page["blocks"]] == [(True, True), (False, False)]


def test_a_locked_order_does_not_change(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    held = shelf.run(s, 1, 4, 1998)
    book = shelf.comic(s, 1, 2010, fmt="tpb")
    held[2].missing = True
    plan = plan_of(shelf, moves=[{"id": held[4].id, "anchor": held[1].id, "side": "before"}])
    publication_order.set_lock(shelf.db, plan, True)
    before = shape(view(shelf))
    assert before[0][3] == [held[4].id, held[1].id, held[3].id]
    held[2].missing = False
    shelf.db.add(StoryDate(comic_id=book.id, source="user", year=1990))
    for n in (1, 3, 4):
        held[n].year = 2020
    page = view(shelf, with_guests=True)
    assert shape(page) == before and [i["id"] for i in page["undated"]] == [book.id] and not page["with_guests"]
    assert page["plan"]["locked"] and page["plan"]["new"] == 1
    assert publication_order.brief(shelf.db, plan) == {"comic_count": 4, "new_matching": 1}
    held[3].trashed = True
    assert shape(view(shelf))[0][3] == [held[4].id, held[1].id]
    held[3].trashed = False
    publication_order.set_lock(shelf.db, plan, False)
    page = view(shelf)
    assert shape(page)[0][3] == [book.id] and sum(len(b["items"]) for b in page["blocks"]) == 5
    assert json.loads(plan.plan_json)["nodes"] == []


def test_a_locked_order_keeps_a_comic_that_lost_its_tag(shelf):
    shelf.run(shelf.series(NAME, start=1998, source="comicvine"), 1, 2, 1998)
    c = shelf.comic(shelf.series("Copper Moth", start=1998, source="comicvine"), 5, 1998, 9, title=NAME)
    c.tags.append(Tag(name=NAME, kind="character"))
    plan = plan_of(shelf)
    publication_order.set_lock(shelf.db, plan, True)
    c.tags.clear()
    assert c.id in {i for *_, items in shape(view(shelf)) for i in items}


def test_a_year_alone_comes_after_the_number_before_it(shelf):
    s = shelf.series(f"{NAME} Books")
    one, two = (shelf.comic(s, n, 2015, fmt="tpb", by=["Ann Writer"]) for n in (1, 2))
    shelf.db.add(StoryDate(comic_id=one.id, source="user", year=2003, month=6))
    shelf.db.add(StoryDate(comic_id=two.id, source="ai", year=2003))
    assert shape(view(shelf))[0][3] == [one.id, two.id]


def test_an_offer_for_a_name(shelf):
    shelf.run(shelf.series(NAME, start=1998, source="comicvine"), 1, 3, 1998)
    shelf.db.flush()
    assert publication_order.offer(shelf.db, "  lantern   zed ") == {"name": NAME, "kinds": [{"kind": "comic", "count": 3}]}
    assert view(shelf, "lantern zed")["name"] == NAME
    assert publication_order.offer(shelf.db, "Nobody Known")["kinds"] == []
    assert publication_order.offer(shelf.db, "Zed")["kinds"] == []  # a word of a title, nobody's name
    assert publication_order.offer(shelf.db, " ")["kinds"] == []


def test_a_large_order_asks_the_database_as_often_as_a_small_one(shelf):
    from sqlalchemy import event

    def queries() -> int:
        shelf.db.flush()
        shelf.db.expire_all()
        asked = []

        def note(*a):
            asked.append(a[2])

        event.listen(shelf.db.get_bind(), "before_cursor_execute", note)
        view(shelf)
        event.remove(shelf.db.get_bind(), "before_cursor_execute", note)
        return len(asked)

    s = shelf.series(NAME, start=1998, source="comicvine")
    shelf.run(s, 1, 3, 1998)
    plan_of(shelf)
    few = queries()
    shelf.run(s, 4, 80, 1998, month=4)
    for n in range(30):
        book = shelf.comic(shelf.series(f"{NAME} Book {n}"), 1, 2010, fmt="tpb", holds=[(NAME, 1998, n + 1, n + 4)])
        shelf.db.add(StoryDate(comic_id=book.id, source="ai", year=1990, mark=story_dates.mark(book)))
    assert queries() <= few + 1 <= 16


def test_misspelled_writers_in_a_row_do_not_cut_a_run(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    shelf.run(s, 1, 9, 1998)
    for n, name in enumerate(("Wrong One", "Wrong Two", "Wrong Three"), 10):
        shelf.run(s, n, n, 1998, by=[name], month=n)
    shelf.run(s, 13, 14, 1999)
    assert [(b["writers"], len(b["items"])) for b in view(shelf)["blocks"]] == [(["Ann Writer"], 14)]


def test_different_writers_after_somebody_who_does_not_come_back_keep_their_blocks(shelf):
    s = shelf.series(NAME, start=1998, source="comicvine")
    shelf.run(s, 1, 9, 1998)
    for n, name in enumerate(("Bob Other", "Cid Third"), 10):
        shelf.run(s, n, n, 1998, by=[name], month=n)
    assert [b["writers"] for b in view(shelf)["blocks"]] == [["Ann Writer"], ["Bob Other"], ["Cid Third"]]


def test_a_book_of_stories_from_many_years_does_not_hold_a_block_open(shelf):
    best, main = shelf.series(f"{NAME}: The Best Of"), shelf.series(NAME, start=1963, source="comicvine")
    book = shelf.comic(best, 1, 2015, fmt="tpb", by=["Ann Writer"])
    shelf.db.add(StoryDate(comic_id=book.id, source="ai", year=1963, year_to=1991, mark=story_dates.mark(book)))
    bob = shelf.run(main, 100, 105, 1974, by=["Bob Other"])
    ann = shelf.run(main, 106, 110, 1976)
    assert [i for *_, i in shape(view(shelf))] == [[book.id], ids(bob), ids(ann)]
