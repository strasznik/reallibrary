"""Copies of one comic filed under two series (services/series_copies.py): shown as a group of their own, never ticked
and never trashed by "Keep the best"; what says two books keeps them apart. Pure rules on invented rows, and the
detection over a shared series of tests/test_v0_66_duplicate_runs.py. Made-up names only."""

import random
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, DuplicateGroup
from app.services import duplicates, series_copies
from tests.test_magazines import _mag_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_66_duplicate_runs import _clean_up, _groups, _series  # noqa: F401 (fixture)

COVER = "13579bdf02468ace"
_ids = iter(range(1, 10_000))


def flip(cover: str, bits: int) -> str:
    """``cover`` with that many bits changed: another scan of it."""
    value = int(cover, 16)
    for n in random.Random(bits).sample(range(64), bits):
        value ^= 1 << n
    return f"{value:016x}"


def row(series: int | None, cover: str = COVER, pages: int = 24, **more) -> SimpleNamespace:
    return SimpleNamespace(**({"id": next(_ids), "series_id": series, "cover_hash": cover, "page_count": pages,
                               "format": "issue", "file_ext": ".cbz", "file_name": "x.cbz", "number_value": 1.0,
                               "number_last": None, "language": "en", "special": None, "text_chars": None,
                               "title": None, "series_name": "Zz"} | more))


def found(*rows) -> list[list[int]]:
    return [ids for _reason, ids in series_copies.find(list(rows), set())]


@pytest.mark.parametrize("a, b, copies", [
    ({}, {}, True),
    ({}, {"cover": flip(COVER, 5)}, True),
    ({}, {"cover": flip(COVER, 6)}, False),
    ({"pages": 24}, {"pages": 26}, True),
    ({"pages": 24}, {"pages": 27}, False),
    ({"pages": 400, "format": "omnibus"}, {"pages": 407, "format": "omnibus"}, True),  # 2% of a thick book
    ({"pages": 400, "format": "omnibus"}, {"pages": 412, "format": "omnibus"}, False),
    ({}, {"number_value": None}, True),  # one side without a number
    ({}, {"number_value": 2.0}, False),
    ({}, {"language": None}, True),
    ({}, {"language": "de"}, False),
    ({}, {"special": "annual"}, False),
    ({}, {"format": "tpb"}, False),
    ({"format": "omnibus"}, {"format": "omnibus", "file_name": "Zz Omnibus (fan made).cbz"}, False),
    ({"pages": 7}, {"pages": 7}, False),  # a file of covers
    ({"file_ext": ".epub", "text_chars": 540_000}, {"file_ext": ".epub", "text_chars": 540_000}, False),  # e-books
    ({"file_ext": ".pdf"}, {}, True),  # real pages on both sides
])
def test_what_makes_two_files_one_comic(a, b, copies):
    left, right = row(1, **a), row(2, **b)
    assert found(left, right) == ([sorted([left.id, right.id])] if copies else [])
    assert found(right, left) == found(left, right)


def test_two_runs_with_the_same_numbers_are_no_copies():
    """An old run and a new one of nearly the same name, both #1 to #14: a number and a length say nothing across
    series, only the cover does."""
    covers = [f"{random.Random(n).getrandbits(64):016x}" for n in range(28)]
    old = [row(1, covers[n], 21, number_value=n + 1.0, year=1968) for n in range(14)]
    new = [row(2, covers[14 + n], 22, number_value=n + 1.0, year=2015) for n in range(14)]
    assert found(*old, *new) == []


def test_one_series_plain_covers_and_known_pairs_stay_out():
    a, b = row(1), row(1)
    assert found(a, b) == [] and found(row(None), row(None)) == []  # the other rules' work
    assert found(row(None), row(3)) != []  # a file in the Dump beside its library copy
    for plain in ("0000000000000000", "ffffffffffffffff", "0000000000000011"):
        assert found(row(1, plain), row(2, plain)) == []
    assert found(row(1, None), row(2, None)) == [] and found(row(1, "no hash"), row(2, "no hash")) == []
    a, b = row(1), row(2)
    assert series_copies.find([a, b], {frozenset((a.id, b.id))}) == []  # already in another group


def test_a_third_copy_joins_unless_it_is_another_book():
    a, b, c = row(1), row(2), row(3, flip(COVER, 2))
    assert found(a, b, c) == [sorted([a.id, b.id, c.id])]
    # one file without a number fits two issues with one cover template: never all three
    one, two, none = row(1, number_value=1.0), row(2, number_value=2.0), row(3, flip(COVER, 1), number_value=None)
    groups = found(one, two, none)
    assert len(groups) == 1 and none.id in groups[0] and len(groups[0]) == 2


def test_every_near_pair_is_found_among_many():
    rng = random.Random(7)
    rows = [row(n, f"{rng.getrandbits(64):016x}", rng.randint(20, 40)) for n in range(1, 400)]
    twins = [row(1000 + n, flip(r.cover_hash, n % 6), r.page_count) for n, r in enumerate(rows[:60])]
    assert found(*rows, *twins) == sorted(sorted([r.id, t.id]) for r, t in zip(rows, twins))


def test_a_group_of_two_series_is_shown_and_nothing_goes(libs):  # noqa: F811
    with session_scope() as db:
        _s1, first = _series(db, libs, "Lanterny", 1998, [
            ("Lanterny 007 (1998)", "issue", "7", 1998, None, 24, COVER)])
        _s2, second = _series(db, libs, "The Invincible Lanterny", 1998, [
            ("The Invincible Lanterny 007 (1998)", "issue", "7", 1998, None, 25, flip(COVER, 4)),
            ("The Invincible Lanterny 008 (1998)", "issue", "8", 1998, None, 24, COVER)])
        assert _groups(db, first + second) == [("other_series", {first[0], second[0]})]
        group = db.scalar(select(DuplicateGroup).where(
            DuplicateGroup.signature == duplicates._signature("other_series", [first[0], second[0]])))
        plan = duplicates.keep_best_plan(group)
        assert not plan["trash"] and [k["reason"] for k in plan["keep"]] == [None, series_copies.REASON_TEXT]
        # the two series become one: the group gives way to the ordinary one
        for m in group.members:
            m.comic.series_id = _s1.id
        db.flush()
        assert _groups(db, first + second) == [("same_issue", {first[0], second[0]})]
        assert group.status == "resolved"


def test_the_list_says_which_copy_of_two_series_would_be_refused(libs):  # noqa: F811
    """Every copy but the best is marked there; only the one whose language is not known stays when it is ticked."""
    from app.api.manage import list_duplicates

    with session_scope() as db:
        ids = [_series(db, libs, name, 1998, [(f"{name} 007 (1998)", "issue", "7", 1998, None, 24, flip(COVER, bits))])[1][0]
               for name, bits in (("Lampowy", 0), ("The Invincible Lampowy", 2), ("Lampowy Archiwum", 3))]
        for cid, language, size in zip(ids, ("en", "en", None), (900, 500, 400)):
            comic = db.get(Comic, cid)
            comic.language, comic.file_size = language, size
        db.flush()
        assert _groups(db, ids) == [("other_series", set(ids))]
        group = db.scalar(select(DuplicateGroup).where(DuplicateGroup.signature == duplicates._signature("other_series", ids)))
        listed = next(g for g in list_duplicates("pending", db, None) if g["id"] == group.id)
        assert listed["best_id"] == ids[0]
        assert {m["id"]: (m["protected"], m["refused"]) for m in listed["members"]} == {
            ids[0]: (None, None), ids[1]: (series_copies.REASON_TEXT, None),
            ids[2]: (series_copies.REASON_TEXT, "Language not verified")}
        # and that is what the server does
        res = duplicates.trash_selected(db, [{"group_id": group.id, "comic_ids": ids[1:]}])
        assert res["trashed"] == 1 and [(k["comic_id"], k["reason"]) for k in res["skipped"]] == [
            (ids[2], "Language not verified")]


def test_two_scans_of_one_book_in_a_series(libs):  # noqa: F811
    """The same limits inside one series: covers up to five bits apart, 2% of the pages of a thick book."""
    with session_scope() as db:
        _s, ids = _series(db, libs, "Harbour Omniz", 2004, [
            ("Harbour Omniz 1", "omnibus", "1", 2004, None, 400, COVER),
            ("Harbour Omniz (second scan)", "omnibus", "2", 2004, None, 406, flip(COVER, 5)),
            ("Harbour Omniz 3", "omnibus", "3", 2004, None, 401, COVER)])
        from app.models import Comic

        db.get(Comic, ids[1]).number_value = None
        db.flush()
        groups = _groups(db, ids)
        assert ("similar_cover", {ids[0], ids[1]}) in groups
        assert all({ids[0], ids[2]} != members for _reason, members in groups)


def test_a_magazine_numbered_by_year_has_two_first_issues(libs):  # noqa: F811
    """The covers of a journal differ by a line of print: only one issue twice is a group."""
    with session_scope() as db:
        rows = [(f"Zzquarterly {year}-{n}", "issue", str(n), year, None, 64, flip(COVER, 1 + (year + n) % 3))
                for year in (2021, 2022, 2023) for n in (1, 2, 3, 4)]
        series, ids = _series(db, libs, "Zzquarterly", 2021, [
            *rows,
            ("Zzquarterly 2021-1 again", "issue", "1", 2021, None, 64, flip(flip(COVER, 2), 1)),
            ("Zzquarterly 2021-3-4", "issue", "3", 2021, None, 64, flip(flip(COVER, 3), 1)),
            ("Zzquarterly 2024-1", "issue", "1", 2024, None, 64, "f0f0f0f00f0f0f0f"),
            ("Zzquarterly 2025-1", "issue", "1", 2025, None, 64, "f0f0f0f00f0f0f0f")])  # one picture: a wrong year
        library = _mag_lib(db, libs)
        series.library_id = library.id
        for i in ids:
            db.get(Comic, i).library = library
        db.get(Comic, ids[13]).number = "3-4"
        db.flush()
        assert _groups(db, ids) == [("same_issue", {ids[0], ids[12]}), ("similar_cover", {ids[14], ids[15]})]
