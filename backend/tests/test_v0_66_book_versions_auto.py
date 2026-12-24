"""0.66 (the Duplicates page): the same book in the same format with other bytes is a quality version, not a duplicate. The duplicate
detection links such copies as versions of one book (services/book_versions.link_same_books), closes the groups the
owner had for them (pending or ignored), never pairs them by "similar cover", and leaves alone: the same bytes,
another edition (another primary ISBN), another language, a copy the owner unlinked, a format that already has 3
versions. The Dump joins the same format as a version by default (services/dump_books.py). Made-up names; the shape:
two PDFs of one ISBN, other sizes, one series with a third, other book."""

import json
import uuid

import pytest
from sqlalchemy import delete, func, select, update

from app import settings_store
from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Library, Series
from app.services import book_files, book_versions, duplicates
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

ISBN = "9780000000019"
OTHER_ISBN = "9780000000026"
COVER = "f0f0f0f0f0f0f0f0"


@pytest.fixture(autouse=True)
def _own_groups():
    with session_scope() as db:
        before = db.scalar(select(func.max(DuplicateGroup.id))) or 0
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.id > before, DuplicateGroup.status == "pending")
                   .values(status="resolved"))


@pytest.fixture
def shelf(libs, tmp_path):  # noqa: F811
    """make(db, name, ext=..., **columns) -> a scanned-looking book row in Books (a file on disk, its own hashes)."""
    made: list[int] = []
    series_made: list[int] = []
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(lib)
            db.flush()
        lib_id = lib.id

    def make(db, name, ext=".pdf", author="Zz066 Writer", **cols):
        path = tmp_path / f"{name}{ext}"
        path.write_bytes(name.encode() * 10)
        digest = uuid.uuid4().hex
        values = {"quick_hash": "q" + digest[:40], "full_hash": "f" + digest, "page_count": 256, "format": "book",
                  "title": "Zz066 Title", "language": "en"}
        values.update(cols)
        c = Comic(path=str(path), library_id=lib_id, file_name=path.name, file_ext=ext,
                  series_name=values["title"], creators_json=json.dumps({"author": [author]} if author else {}),
                  file_size=values.pop("file_size", path.stat().st_size), **values)
        db.add(c)
        db.flush()
        made.append(c.id)
        return c

    def series(db, name):
        s = Series(library_id=lib_id, key=name.casefold(), name=name)
        db.add(s)
        db.flush()
        series_made.append(s.id)
        return s

    make.series = series
    yield make
    with session_scope() as db:  # ids come back after a delete: their groups' signatures must go too
        groups = set(db.scalars(select(DuplicateMember.group_id).where(DuplicateMember.comic_id.in_(made))))
        db.execute(delete(DuplicateMember).where(DuplicateMember.group_id.in_(groups)))
        db.execute(delete(DuplicateGroup).where(DuplicateGroup.id.in_(groups)))
        db.execute(update(Comic).where(Comic.id.in_(made)).values(book_id=None))
        db.execute(delete(Comic).where(Comic.id.in_(made)))
        db.execute(delete(Series).where(Series.id.in_(series_made)))


def _group(db, reason, comics, status="pending") -> DuplicateGroup:
    g = DuplicateGroup(reason=reason, signature=duplicates._signature(reason, [c.id for c in comics]), status=status)
    g.members = [DuplicateMember(comic_id=c.id) for c in comics]
    db.add(g)
    db.flush()
    return g


def _open_groups(db, comic_id) -> list[tuple[str, list[int]]]:
    rows = db.scalars(select(DuplicateGroup).where(DuplicateGroup.status == "pending",
                                                   DuplicateGroup.members.any(comic_id=comic_id)))
    return [(g.reason, sorted(m.comic_id for m in g.members)) for g in rows]


def _zorvane(db, shelf):
    """The shape: two PDFs of one ISBN and other sizes (one from another publisher's imprint, other
    authors' spelling), both already grouped and ignored by the user (same ISBN, similar cover); a third book of the
    series with another ISBN."""
    series = shelf.series(db, "Zz066 Zorvane")
    small = shelf(db, "Zz066 Zorvane (Wide Format)", title="Zz066 Zorvane", isbn=ISBN, year=2011,
                  file_size=45_000_000, cover_hash=COVER, series_id=series.id,
                  author="Quill, Zz066zorvane")
    large = shelf(db, "Zz066 Zorvane", title="Zz066 Zorvane", isbn=ISBN, year=2011, file_size=70_000_000,
                  cover_hash=COVER, series_id=series.id, author="Zz066 Quillon")
    other = shelf(db, "Zz066 Zorvane 1720-1788", title="Zz066 Zorvane 1720-1788", isbn=OTHER_ISBN, year=2007,
                  file_size=12_000_000, page_count=100, print_pages=96, cover_hash=COVER, series_id=series.id)
    by_isbn = _group(db, "book_isbn", [small, large], status="ignored")
    by_cover = _group(db, "similar_cover", [small, large], status="ignored")
    db.commit()
    return series, small, large, other, by_isbn, by_cover


def test_same_isbn_other_size_is_linked_as_a_version_and_the_ignored_groups_close(shelf):
    with session_scope() as db:
        series, small, large, other, by_isbn, by_cover = _zorvane(db, shelf)
        duplicates.detect(db)
        db.refresh(small), db.refresh(large), db.refresh(other)
        # the larger file is the book (same format, no files of its own, same metadata: the larger one ranks first)
        assert (small.book_id, small.file_role, small.series_id) == (large.id, "format", None)
        assert large.book_id is None and large.series_id == series.id
        assert [c.id for c in book_versions.versions_of(db, small)] == [large.id, small.id]
        assert db.get(DuplicateGroup, by_isbn.id).status == "resolved"
        assert db.get(DuplicateGroup, by_cover.id).status == "resolved"
        assert _open_groups(db, small.id) == [] and _open_groups(db, large.id) == []
        # the other Zorvane book of the series is another book: untouched, in no group with them
        assert other.book_id is None and other.series_id == series.id and _open_groups(db, other.id) == []
        assert "book" in json.loads(small.locked_fields_json)  # a link like the owner's: "Unlink" undoes it
        # a second pass finds nothing new
        assert duplicates.detect(db) == 0


def test_similar_cover_never_pairs_copies_of_one_book(shelf):
    with session_scope() as db:
        series = shelf.series(db, "Zz066 Cover")
        a = shelf(db, "Zz066 Cover A", title="Zz066 Cover", isbn=ISBN, cover_hash=COVER, series_id=series.id)
        b = shelf(db, "Zz066 Cover B", ext=".epub", title="Zz066 Cover", isbn=ISBN, cover_hash=COVER,
                  series_id=series.id)  # another format of one book: no copy of it
        c = shelf(db, "Zz066 Cover C", title="Zz066 Cover Other", isbn=OTHER_ISBN, cover_hash=COVER,
                  series_id=series.id)  # another book with the same cover art: still a "similar cover" pair
        db.commit()
        duplicates.detect(db)
        assert ("similar_cover", sorted([a.id, b.id])) not in _open_groups(db, a.id)
        assert ("similar_cover", sorted([a.id, c.id])) in _open_groups(db, a.id)


def test_the_same_bytes_stay_a_duplicate(shelf):
    with session_scope() as db:
        a = shelf(db, "Zz066 Same A", title="Zz066 Same", isbn=ISBN)
        b = shelf(db, "Zz066 Same B", title="Zz066 Same", isbn=ISBN, quick_hash=a.quick_hash, full_hash=a.full_hash)
        db.commit()
        duplicates.detect(db)
        assert a.book_id is None and b.book_id is None
        assert _open_groups(db, a.id) == [("identical", sorted([a.id, b.id]))]


def test_unknown_bytes_other_edition_or_language_are_not_linked(shelf):
    with session_scope() as db:
        # no hash yet: not known to be other files
        n1 = shelf(db, "Zz066 Nohash A", title="Zz066 Nohash", isbn=ISBN, quick_hash=None, full_hash=None)
        n2 = shelf(db, "Zz066 Nohash B", title="Zz066 Nohash", isbn=ISBN)
        # another primary ISBN is another edition, even when it names the first as an alternate: years apart it is no
        # copy at all, in the same year the two are offered for a look
        e1 = shelf(db, "Zz066 Ed A", title="Zz066 Edition", isbn="9780000000033", year=2018)
        e2 = shelf(db, "Zz066 Ed B", title="Zz066 Edition 2.0", isbn="9780000000040", year=2021,
                   isbn_alternates=json.dumps(["9780000000033"]))
        s1 = shelf(db, "Zz066 Same A", title="Zz066 Same Year", isbn="9780000000057", year=2018)
        s2 = shelf(db, "Zz066 Same B", title="Zz066 Same Year 2.0", isbn="9780000000064", year=2018,
                   isbn_alternates=json.dumps(["9780000000057"]))
        # one file = one language
        l1 = shelf(db, "Zz066 Lang A", title="Zz066 Lang", language="pl")
        l2 = shelf(db, "Zz066 Lang B", title="Zz066 Lang", language="en")
        # printed page counts far apart: another edition (0.56 book_edition, nothing ticked)
        p1 = shelf(db, "Zz066 Pages A", title="Zz066 Pages", print_pages=300)
        p2 = shelf(db, "Zz066 Pages B", title="Zz066 Pages", print_pages=420)
        db.commit()
        duplicates.detect(db)
        rows = [n1, n2, e1, e2, s1, s2, l1, l2, p1, p2]
        for c in rows:
            db.refresh(c)
        assert all(c.book_id is None for c in rows)
        assert ("book_isbn", sorted([n1.id, n2.id])) in _open_groups(db, n1.id)
        assert not any(reason == "book_isbn" for reason, _ids in _open_groups(db, e1.id))
        assert ("book_isbn", sorted([s1.id, s2.id])) in _open_groups(db, s1.id)
        assert ("book_edition", sorted([p1.id, p2.id])) in _open_groups(db, p1.id)


def test_same_title_and_author_with_only_the_size_apart_is_a_version(shelf):
    """0.56 called a file more than 3 times larger "another edition"; with no ISBN, year or printed page count telling
    them apart it is the same book in another quality (a scan next to a digital PDF)."""
    with session_scope() as db:
        digital = shelf(db, "Zz066 Scan A", title="Zz066 Scanned Book", file_size=2_000_000)
        scan = shelf(db, "Zz066 Scan B", title="zz066 scanned book", file_size=90_000_000, isbn=ISBN)
        db.commit()
        duplicates.detect(db)
        db.refresh(digital)
        assert digital.book_id == scan.id and _open_groups(db, scan.id) == []


def test_the_owners_unlink_sticks(shelf):
    with session_scope() as db:
        _series, small, large, _other, _g1, _g2 = _zorvane(db, shelf)
        duplicates.detect(db)
        db.refresh(small)
        assert small.book_id == large.id
        book_files.unlink(db, small)  # "these are two books"
        db.commit()
        duplicates.detect(db)
        db.refresh(small)
        assert small.book_id is None and book_versions.taken_out(small)
        # even a new pending group (e.g. after the old ones were cleaned up) does not link it back
        old = set(db.scalars(select(DuplicateMember.group_id).where(DuplicateMember.comic_id.in_([small.id, large.id]))))
        db.execute(delete(DuplicateMember).where(DuplicateMember.group_id.in_(old)))
        db.execute(delete(DuplicateGroup).where(DuplicateGroup.id.in_(old)))
        db.commit()
        duplicates.detect(db)
        db.refresh(small)
        assert small.book_id is None
        assert ("book_isbn", sorted([small.id, large.id])) in _open_groups(db, small.id)


def test_a_fourth_version_stays_a_group(shelf):
    with session_scope() as db:
        main = shelf(db, "Zz066 Full A", title="Zz066 Full", isbn=ISBN, file_size=9000)
        v2 = shelf(db, "Zz066 Full B", title="Zz066 Full", isbn=ISBN, file_size=8000)
        v3 = shelf(db, "Zz066 Full C", title="Zz066 Full", isbn=ISBN, file_size=7000)
        db.commit()
        duplicates.detect(db)
        assert {db.get(Comic, v2.id).book_id, db.get(Comic, v3.id).book_id} == {main.id}
        fourth = shelf(db, "Zz066 Full D", title="Zz066 Full", isbn=ISBN, file_size=6000)
        db.commit()
        duplicates.detect(db)
        db.refresh(fourth)
        assert fourth.book_id is None
        assert ("book_isbn", sorted([main.id, fourth.id])) in _open_groups(db, fourth.id)
        assert len(book_versions.versions_of(db, main)) == book_versions.MAX_VERSIONS


def test_the_startup_pass_queues_one_detection(libs, monkeypatch):  # noqa: F811
    from app import main

    queued = []
    monkeypatch.setattr(main.jobs, "enqueue", lambda job, *a, **k: queued.append(job))
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != "book_versions_066"])
    main._book_versions_once()
    main._book_versions_once()
    assert queued == ["duplicates"]
