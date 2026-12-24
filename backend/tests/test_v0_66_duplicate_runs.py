"""0.66: two runs must not be offered as one book on the Duplicates page: "X v02 - <title> (2020)" (one run's volume 2)
and "X v02 - <another title>" (the next run's volume 2) in one library series share the series, format and number
("same issue"). Two files of one number are copies of one book only when nothing says they are two
(``duplicates.same_book``: other titles; for a collected edition also other artwork with far other page counts).
Real copies stay: two scans of one issue, variant covers of one issue, a retagged title on a look-alike cover. The
same shape now flags the series as mixed runs (``mixed_runs``: "repeats", strong), so the owner can split it with
the AI from the list. Made-up names only."""

import pytest
from sqlalchemy import delete, select

from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Library, Series
from app.services import duplicates, mixed_runs, run_check
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MADE: dict[str, list[int]] = {"series": [], "comics": []}


@pytest.fixture(autouse=True)
def _clean_up():
    """The series and comics a test made leave the shared database again (other modules count flagged series)."""
    yield
    with session_scope() as db:
        groups = set(db.scalars(select(DuplicateMember.group_id).where(DuplicateMember.comic_id.in_(MADE["comics"]))))
        db.execute(delete(DuplicateMember).where(DuplicateMember.group_id.in_(groups)))
        db.execute(delete(DuplicateGroup).where(DuplicateGroup.id.in_(groups)))
        for cid in MADE["comics"]:
            comic = db.get(Comic, cid)
            if comic is not None:
                db.delete(comic)
        db.flush()
        db.execute(delete(Series).where(Series.id.in_(MADE["series"])))
    MADE["series"].clear()
    MADE["comics"].clear()


COVER_A = "5a5a5a5a5a5a5a5a"  # two covers 36 bits apart
COVER_B = "a5a5a5a5aa5a5a5a"
COVER_A2 = "5a5a5a5a5a5a5a5b"  # one bit from COVER_A: another scan of the same cover


def _series(db, libs, name, year, files):  # noqa: F811
    """One library series holding ``files`` = [(file stem, format, number, year, title, pages, cover hash)]."""
    lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
    from app.services.filename_parser import series_key

    series = Series(library_id=lib.id, key=f"{series_key(name)}@{year}", name=name, year=year)
    db.add(series)
    db.flush()
    ids = []
    for stem, fmt, number, y, title, pages, cover in files:
        comic = import_file(db, make_cbz(libs / "Comics" / name / f"{stem}.cbz"))
        comic.series_id, comic.series_name, comic.format, comic.language = series.id, name, fmt, "en"
        comic.number, comic.number_value, comic.year, comic.title = number, float(number), y, title
        comic.page_count, comic.cover_hash, comic.cv_issue_id, comic.volume = pages, cover, None, None
        ids.append(comic.id)
    db.flush()
    MADE["series"].append(series.id)
    MADE["comics"].extend(ids)
    return series, ids


def _groups(db, ids) -> list[tuple[str, set[int]]]:
    duplicates.detect(db)
    out = []
    for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.status == "pending")):
        members = {m.comic_id for m in g.members}
        if members & set(ids):
            out.append((g.reason, members))
    return out


def test_two_books_of_one_number_are_no_duplicate_and_flag_mixed_runs(libs):  # noqa: F811
    with session_scope() as db:
        series, ids = _series(db, libs, "Wardensx Of The Harbor", 2020, [
            ("Wardensx Of The Harbor v02 - Restless (2020) (Digital)", "tpb", "2", 2020, "v02 - Restless",
             168, COVER_A),
            ("Wardensx Of The Harbor v02 - Here We Hold The Line", "tpb", "2", 2020, "Here We Hold The Line",
             144, COVER_B)])
        assert _groups(db, ids) == []
        comics = run_check.series_comics(db, series)
        info = mixed_runs.evidence(series, comics)
        assert "repeats" in info["reasons"] and info["strong"]
        assert sorted(info["pairs"][0]) == sorted(c.file_name for c in comics)
        assert "repeats" in run_check.series_info(series, comics)["reasons"]
        assert series.id in {s.id for s, _, _ in mixed_runs.flagged(db)}  # listed: "Fix with AI"
        assert {c.id for c in run_check.asked_comics(series, comics)} == set(ids)


def test_a_pending_group_of_two_books_is_closed(libs):  # noqa: F811
    with session_scope() as db:
        _series_, ids = _series(db, libs, "Wardensy", 2020, [
            ("Wardensy v02 - Restless (2020)", "tpb", "2", 2020, "v02 - Restless", 168, COVER_A),
            ("Wardensy v02 - Here We Hold The Line", "tpb", "2", 2020, "Here We Hold The Line", 144, COVER_B)])
        group = DuplicateGroup(reason="same_issue", signature="same_issue:" + ",".join(map(str, ids)))
        group.members = [DuplicateMember(comic_id=i) for i in ids]
        db.add(group)
        db.flush()
        duplicates.detect(db)
        assert group.status == "resolved"


def test_real_copies_stay_duplicates(libs):  # noqa: F811
    with session_scope() as db:
        # two scans of one issue (no titles, look-alike covers)
        _s1, scans = _series(db, libs, "Bountyx Debt and Dues", 1996, [
            ("Bountyx Debt and Dues 01 (1996) (scan a)", "issue", "1", 1996, None, 24, COVER_A),
            ("Bountyx Debt and Dues 01 (1996) (scan b)", "issue", "1", 1996, None, 26, COVER_A2)])
        # variant covers of one issue: other artwork, the same (or no) title
        _s2, variants = _series(db, libs, "Black Widowx", 2010, [
            ("Black Widowx 01 (2010)", "issue", "1", 2010, "The Name of the Rose", 32, COVER_A),
            ("Black Widowx 01 (2010) (variant)", "issue", "1", 2010, "The Name of the Rose", 32, COVER_B),
            ("Black Widowx 01 (2010) (2nd variant)", "issue", "1", 2010, None, 32, "ffffffffffffffff")])
        # one issue, its title retagged by another tool, the same cover
        _s3, retagged = _series(db, libs, "Saga Retagx", 2012, [
            ("Saga Retagx 01 (2012)", "issue", "1", 2012, "Chapter One", 44, COVER_A),
            ("Saga Retagx 01 (2012) (c2c)", "issue", "1", 2012, "Part 1", 44, COVER_A2)])
        # a TPB with its title, another cover edition (variant) of the same book: pages alike
        _s4, tpbs = _series(db, libs, "Falconx", 2013, [
            ("Falconx v01 - My Days as a Shield (2013)", "tpb", "1", 2013, "v01 - My Days as a Shield", 136, COVER_A),
            ("Falconx v01 - My Days as a Shield (2013) (variant)", "tpb", "1", 2013, "My Days as a Shield", 140,
             COVER_B)])
        groups = _groups(db, scans + variants + retagged + tpbs)
        assert ("same_issue", set(scans)) in groups
        assert ("same_issue", set(variants)) in groups
        assert ("same_issue", set(retagged)) in groups
        assert ("same_issue", set(tpbs)) in groups


def test_a_file_of_covers_is_no_copy_of_the_issue(libs):  # noqa: F811
    with session_scope() as db:
        # the issue twice, three of its variant covers as files of one page, a preview; a cut-off file stays a copy
        _s1, ids = _series(db, libs, "Lanternz", 2015, [
            ("Lanternz 001 (2015) (scan a)", "issue", "1", 2015, None, 23, COVER_A),
            ("Lanternz 001 (2015) (scan b)", "issue", "1", 2015, None, 24, COVER_A2),
            ("Lanternz 001 (2015) (variant cover 1)", "issue", "1", 2015, None, 1, COVER_A),
            ("Lanternz 001 (2015) (variant cover 2)", "issue", "1", 2015, None, 1, COVER_B),
            ("Lanternz 001 (2015) (variant cover 3)", "issue", "1", 2015, None, 2, "ffffffffffffffff"),
            ("Lanternz 001 (2015) (preview)", "issue", "1", 2015, None, 7, "00000000ffffffff"),
            ("Lanternz 001 (2015) (torn)", "issue", "1", 2015, None, 12, COVER_A2)])
        old = DuplicateGroup(reason="same_issue", signature="same_issue:" + ",".join(map(str, ids)))
        old.members = [DuplicateMember(comic_id=i) for i in ids]
        db.add(old)
        db.flush()
        groups = _groups(db, ids)
        assert ("same_issue", {ids[0], ids[1], ids[6]}) in groups
        assert all(not {ids[3], ids[4], ids[5]} & members for _reason, members in groups)
        assert old.status == "resolved"  # what an older rule made gives way
        # short strips are whole issues: two scans of one of them stay copies
        _s2, strips = _series(db, libs, "Stripz", 2016, [
            ("Stripz 001 (2016)", "issue", "1", 2016, None, 8, COVER_A),
            ("Stripz 001 (2016) (2)", "issue", "1", 2016, None, 6, COVER_A2)])
        assert ("same_issue", set(strips)) in _groups(db, strips)


def test_a_copy_that_comes_back_under_the_old_id_is_reported_again(libs):  # noqa: F811
    """SQLite gives the id of a deleted last row to the next new one: the decided group of the deleted file must not
    answer for the new one. A decision about files that are still there stays."""
    with session_scope() as db:
        rows = [(f"Lanternq 003 (2017) ({n})", "issue", "3", 2017, None, 24, COVER_A) for n in "abc"]
        _s, ids = _series(db, libs, "Lanternq", 2017, rows)
        assert ("same_issue", set(ids)) in _groups(db, ids)
        group = db.scalar(select(DuplicateGroup).where(
            DuplicateGroup.signature == "same_issue:" + ",".join(map(str, sorted(ids)))))
        group.status = "ignored"  # "not duplicates": also for the two that stay when the third goes
        db.commit()
        gone = db.get(Comic, ids[2])
        columns = {c.key: getattr(gone, c.key) for c in Comic.__table__.columns}
        db.delete(gone)
        db.commit()
        db.expire_all()
        assert _groups(db, ids[:2]) == [] and group.signature == "same_issue:" + ",".join(map(str, sorted(ids[:2])))
        db.add(Comic(**columns))  # the same id again, a new file
        db.commit()
        assert _groups(db, ids) == [("same_issue", set(ids))]
        # and a pair whose copy goes for good and arrives again
        _s2, pair = _series(db, libs, "Lanternw", 2018, [
            (f"Lanternw 001 (2018) ({n})", "issue", "1", 2018, None, 24, COVER_B) for n in "ab"])
        assert _groups(db, pair) == [("same_issue", set(pair))]
        copy = db.get(Comic, pair[1])
        columns = {c.key: getattr(copy, c.key) for c in Comic.__table__.columns}
        db.delete(copy)
        db.commit()
        db.expire_all()
        assert _groups(db, pair) == []
        db.add(Comic(**columns))
        db.commit()
        assert _groups(db, pair) == [("same_issue", set(pair))]


def test_other_books_by_cover_and_pages_or_title(libs):  # noqa: F811
    with session_scope() as db:
        # no titles: other artwork AND far other page counts = two TPBs that share a number
        _s1, far = _series(db, libs, "Qsquadx", 2008, [
            ("Qsquadx v01 (2008)", "tpb", "1", 2008, None, 168, COVER_A),
            ("Qsquadx v01 (2008) (2)", "tpb", "1", 2008, None, 120, COVER_B)])
        # two single issues of one number with other titles and other covers (two minis in one series)
        _s2, minis = _series(db, libs, "Usagix", 1996, [
            ("Usagix 004 (1996)", "issue", "4", 1996, "Lone Goat and Kid", 24, COVER_A),
            ("Usagix 004 (1996) (b)", "issue", "4", 1996, "The Dragon Bellow Conspiracy", 24, COVER_B)])
        assert _groups(db, far + minis) == []
    # the rule itself
    a = Comic(title="v02 - Restless", series_name="X", format="tpb", page_count=168, cover_hash=COVER_A)
    b = Comic(title="Vol. 2: Restless", series_name="X", format="tpb", page_count=168, cover_hash=COVER_A2)
    assert duplicates.book_title(a) == duplicates.book_title(b) == "restless" and duplicates.same_book(a, b)
    assert duplicates.book_title(Comic(title="X", series_name="X")) == ""
    assert duplicates.book_title(Comic(title="#2", series_name="X")) == ""


def test_two_issues_of_one_number_as_two_books_are_minis(libs):  # noqa: F811
    with session_scope() as db:
        series, ids = _series(db, libs, "Lady Duskx", 2015, [
            ("Lady Duskx (Chapter 01) - Storm Rules 001 (2015)", "issue", "1", 2015, "Storm Rules", 24, COVER_A),
            ("Lady Duskx (Chapter 02) - Reckoning Game 001 (2015)", "issue", "1", 2015, "Reckoning Game", 24,
             COVER_B)])
        info = mixed_runs.evidence(series, run_check.series_comics(db, series))
        assert "minis" in info["reasons"] and not info["strong"]
        # two scans of one issue are no minis
        series2, _ids = _series(db, libs, "Bountyy", 1996, [
            ("Bountyy 01 (1996) (a)", "issue", "1", 1996, "Part 1", 24, COVER_A),
            ("Bountyy 01 (1996) (b)", "issue", "1", 1996, "Debt and Dues", 24, COVER_A2)])
        assert mixed_runs.evidence(series2, run_check.series_comics(db, series2))["reasons"] == []
