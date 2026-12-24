"""0.56: duplicates among books (services/book_duplicates.py) on the existing Duplicates page: the same ISBN,
the same title and author, other editions shown but never ticked; a book's other formats, another file type family
and another language are never duplicates; the best copy by format, files of the book, metadata. Made-up names."""

import json
import uuid

import pytest
from sqlalchemy import delete, func, select, update

from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Library, Series
from app.services import book_duplicates, duplicates
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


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
    """make(name, ext=..., **columns) -> a book row in Books (a file on disk, nothing read)."""
    made = []
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)  # the shared one
            db.add(lib)
            db.flush()
        lib_id = lib.id

    def make(db, name, ext=".epub", author="Zz Writer", **cols):
        path = tmp_path / f"{name}{ext}"
        path.write_bytes(b"x" * int(cols.pop("file_size", 1000)))
        c = Comic(path=str(path), library_id=lib_id, file_name=path.name, file_ext=ext, format=cols.pop("format", "book"),
                  series_name=cols.get("title", "Zz Title"), title=cols.pop("title", "Zz Title"),
                  creators_json=json.dumps({"author": [author]} if author else {}), file_size=path.stat().st_size,
                  **cols)
        db.add(c)
        db.flush()
        made.append(c.id)
        return c

    yield make
    with session_scope() as db:
        db.execute(delete(DuplicateMember).where(DuplicateMember.comic_id.in_(made)))
        db.execute(delete(Comic).where(Comic.id.in_(made)))


def _groups(db, ids) -> dict[str, list[list[int]]]:
    comics = [db.get(Comic, i) for i in ids]
    out: dict[str, list[list[int]]] = {}
    for reason, members in book_duplicates.find(comics, set()):
        out.setdefault(reason, []).append(sorted(members))
    return out


def test_same_isbn_primary_or_alternate_but_never_two_alternates(shelf):
    with session_scope() as db:
        a = shelf(db, "Zz Isbn A", title="Zz Isbn One", isbn="9780000000019")
        b = shelf(db, "Zz Isbn B", title="Zz Other Name", isbn="9780000000026",
                  isbn_alternates=json.dumps(["9780000000019"]))
        c = shelf(db, "Zz Isbn C", title="Zz Third", isbn="9780000000033", isbn_alternates=json.dumps(["9780000000057"]))
        d = shelf(db, "Zz Isbn D", title="Zz Fourth", isbn="9780000000040", isbn_alternates=json.dumps(["9780000000057"]))
        assert _groups(db, [a.id, b.id, c.id, d.id]) == {"book_isbn": [sorted([a.id, b.id])]}


def test_a_new_edition_that_names_the_old_one_is_no_copy(shelf):
    """The copyright page of the second edition lists the ISBN of the first: two books, whatever joined them before.
    Two files of the second edition (print and e-book ISBN, one year apart) are copies."""
    with session_scope() as db:
        first = shelf(db, "Zz Ropes A", title="Zz Ropes", isbn="9780000000019", year=2018)
        second = shelf(db, "Zz Ropes B", title="Zz Ropes, Second Edition", isbn="9780000000026", year=2021,
                       isbn_alternates=json.dumps(["9780000000019", "9780000000033"]))
        twin = shelf(db, "Zz Ropes B copy", title="Zz Ropes Second Edition", isbn="9780000000033", year=2020)
        groups = _groups(db, [first.id, second.id, twin.id])
        assert groups["book_isbn"] == [sorted([second.id, twin.id])]
        assert not book_duplicates.joined_by_isbn([first, second, twin])  # a group an older rule made closes
        assert book_duplicates.joined_by_isbn([second, twin])
        undated = shelf(db, "Zz Ropes C", title="Zz Ropes", isbn="9780000000019")
        assert book_duplicates.isbn_copies(second, undated)  # no year: nothing says they are two editions
        assert book_duplicates.same_isbn(first, second)  # (the Dump still knows them as one book by ISBN)


def test_title_and_author_duplicate_editions_and_formats(shelf):
    with session_scope() as db:
        one = shelf(db, "Zz Harbour 1", title="Zz Glass Harbour: Tides", author="Zzyx Zorn", year=2010, file_size=1000)
        two = shelf(db, "Zz Harbour 2", title="zz glass harbour tides", author="Zorn, Zzyx", year=2011, file_size=1500)
        pdf = shelf(db, "Zz Harbour 3", ext=".pdf", title="Zz Glass Harbour Tides", author="Zzyx Zorn")
        old = shelf(db, "Zz Harbour 4", title="Zz Glass Harbour Tides", author="Zzyx Zorn", year=1975, file_size=1200)
        groups = _groups(db, [one.id, two.id, pdf.id, old.id])
        assert groups["book_title"] == [sorted([one.id, two.id])]  # case, punctuation, name order ignored
        assert groups["book_edition"] == [sorted([one.id, two.id, old.id])]  # 1975: another edition, shown
        assert all(pdf.id not in g for gs in groups.values() for g in gs)  # a PDF is another format, not a copy


def test_other_isbns_or_sizes_are_editions_not_duplicates(shelf):
    with session_scope() as db:
        a = shelf(db, "Zz Ed A", title="Zz Edition", isbn="9780000000019")
        b = shelf(db, "Zz Ed B", title="Zz Edition", isbn="9780000000026")
        c = shelf(db, "Zz Ed C", title="Zz Pages", print_pages=300)
        d = shelf(db, "Zz Ed D", title="Zz Pages", print_pages=420)
        e = shelf(db, "Zz Ed E", title="Zz Nameless", author=None)
        f = shelf(db, "Zz Ed F", title="Zz Nameless", author=None)
        groups = _groups(db, [a.id, b.id, c.id, d.id, e.id, f.id])
        assert groups == {"book_edition": [sorted([a.id, b.id]), sorted([c.id, d.id])]}  # no author: never


def test_detect_creates_the_groups_and_formats_of_a_book_stay_out(shelf):
    with session_scope() as db:
        a = shelf(db, "Zz Det A", title="Zz Detect", isbn="9780000000064")
        b = shelf(db, "Zz Det B", title="Zz Detect", isbn="9780000000064")
        fmt = shelf(db, "Zz Det C", ext=".mobi", title="Zz Detect", isbn="9780000000064", file_role="format")
        fmt.book_id = a.id
        db.commit()
        duplicates.detect(db)
        groups = db.scalars(select(DuplicateGroup).where(DuplicateGroup.reason == "book_isbn",
                                                         DuplicateGroup.status == "pending")).all()
        mine = [sorted(m.comic_id for m in g.members) for g in groups if a.id in {m.comic_id for m in g.members}]
        assert mine == [sorted([a.id, b.id])]


def test_another_file_type_of_a_book_is_no_same_issue(shelf):
    """Number 7 of a cycle as EPUB, MOBI, AZW3 and PDF: formats of one book, whatever their ISBNs and sizes say. Two
    EPUBs of it are copies, and a pending group an older rule made of all of them gives way to theirs."""
    with session_scope() as db:
        series = Series(library_id=db.scalar(select(Library.id).where(Library.kind == "book",
                                                                      Library.is_dump.is_(False))),
                        key=f"zzformats@{uuid.uuid4().hex}", name="Zz Formats")
        db.add(series)
        db.flush()
        made = {ext: shelf(db, f"Zz Formats 7 {n}", ext=ext, title="Zz Seventh", number="7", number_value=7.0,
                           series_id=series.id, language="en", file_size=1000 + 900 * n,
                           isbn=f"97800000{n}0019", page_count=1)
                for n, ext in enumerate((".epub", ".mobi", ".azw3", ".pdf"))}
        ids = sorted(c.id for c in made.values())
        assert [len(s) for s in duplicates.same_book_sets(list(made.values()))] == [1, 1, 1, 1]
        second = shelf(db, "Zz Formats 7 b", title="Zz Seventh", number="7", number_value=7.0, series_id=series.id,
                       language="en", isbn="9780000040019", page_count=12)
        pending = _group(db, "same_issue", [*made.values(), second])
        duplicates.detect(db)
        assert db.get(DuplicateGroup, pending.id).status == "resolved"
        groups = [sorted(m.comic_id for m in g.members) for g in db.scalars(
            select(DuplicateGroup).where(DuplicateGroup.status == "pending", DuplicateGroup.reason == "same_issue"))]
        assert [g for g in groups if set(g) & {*ids, second.id}] == [[made[".epub"].id, second.id]]


def _group(db, reason, comics) -> DuplicateGroup:
    g = DuplicateGroup(reason=reason, signature=f"{reason}:zz056:{uuid.uuid4().hex}")  # ids come back: unique
    g.members = [DuplicateMember(comic_id=c.id) for c in comics]
    db.add(g)
    db.commit()
    return g


def test_keep_best_ranks_by_format_files_metadata(shelf):
    with session_scope() as db:
        kepub = shelf(db, "Zz Rank A", ext=".kepub", title="Zz Rank", summary="text", year=2001, publisher_name="P",
                      file_size=9000)
        epub = shelf(db, "Zz Rank B", title="Zz Rank", file_size=1000)
        g = _group(db, "book_title", [kepub, epub])
        assert [c.id for c in duplicates.ranked_members(g)] == [epub.id, kepub.id]  # EPUB is the preferred format
        rich = shelf(db, "Zz Rank C", title="Zz Rank", summary="text", year=2001, publisher_name="P", isbn="9780000000019")
        g2 = _group(db, "book_title", [epub, rich])
        plan = duplicates.keep_best_plan(g2)
        assert plan["best_id"] == rich.id and [x["comic_id"] for x in plan["trash"]] == [epub.id]
        assert duplicates.marks(g2, duplicates.ranked_members(g2))[rich.id]["quality_reason"] == ["More metadata"]
        att = shelf(db, "Zz Rank D", ext=".pdf", title="Zz Rank attachment", format="attachment", file_role="attachment")
        att.book_id = epub.id
        db.commit()
        g3 = _group(db, "book_isbn", [epub, rich])
        assert duplicates.ranked_members(g3)[0].id == epub.id  # more files of the book beat more metadata
        # a book row carrying other files is never trashed from the Duplicates page
        assert duplicates.protected_reason(epub, [rich], "book_isbn") == book_duplicates.HAS_FILES


def test_editions_keep_every_copy_and_another_language_stays(shelf):
    with session_scope() as db:
        a = shelf(db, "Zz Lang A", title="Zz Lang", language="pl", summary="x")
        b = shelf(db, "Zz Lang B", title="Zz Lang", language="en")
        c = shelf(db, "Zz Lang C", title="Zz Lang", language="pl", year=1990)
        plan = duplicates.keep_best_plan(_group(db, "book_edition", [a, c]))
        assert plan["trash"] == [] and plan["keep"][1]["reason"] == book_duplicates.EDITION
        plan = duplicates.keep_best_plan(_group(db, "book_title", [a, b]))
        assert plan["trash"] == [] and plan["keep"][1]["reason"] == "Another language"
        # the owner may still trash an edition by hand (only the default pick and "Keep the best" leave it)
        assert duplicates.protected_reason(c, [a], "book_edition") is None


def test_same_author_by_part_1_entities_initials_and_owner_merge(shelf):
    """0.56 integration: the first author counts as its author entity (0.56 part 1): an initials spelling joined to
    its author and a pen name the owner merged are one author; a book not linked yet falls back to the name key."""
    from app.models import Author, AuthorAlias, BookAuthor
    from app.services import book_authors
    from app.services.authors import author_key

    spellings = ["Zbigniew Zzinitial", "Z. Zzinitial", "Zzpen Zzname", "Zzreal Zzperson"]
    try:
        with session_scope() as db:
            full = shelf(db, "Zz Ent 1", title="Zz Entity Saga", author="Zbigniew Zzinitial")
            short = shelf(db, "Zz Ent 2", title="Zz Entity Saga", author="Z. Zzinitial")
            pen = shelf(db, "Zz Ent 3", title="Zz Pen Book", author="Zzpen Zzname")
            real = shelf(db, "Zz Ent 4", title="Zz Pen Book", author="Zzreal Zzperson")
            ids = [full.id, short.id, pen.id, real.id]
            assert _groups(db, ids) == {}  # not linked yet: the name keys differ
            db.commit()
            book_authors.sync_all(db)
            assert _groups(db, ids) == {"book_title": [sorted([full.id, short.id])]}  # initials joined their author
            a = db.scalar(select(AuthorAlias).where(AuthorAlias.key == author_key("Zzreal Zzperson")))
            b = db.scalar(select(AuthorAlias).where(AuthorAlias.key == author_key("Zzpen Zzname")))
            book_authors.merge(db, db.get(Author, a.author_id), db.get(Author, b.author_id), by="owner")
            db.flush()
            assert _groups(db, ids) == {"book_title": [sorted([full.id, short.id]), sorted([pen.id, real.id])]}
    finally:
        with session_scope() as db:
            keys = [author_key(s) for s in spellings]
            authors = list(db.scalars(select(AuthorAlias.author_id).where(AuthorAlias.key.in_(keys))))
            db.execute(delete(BookAuthor).where(BookAuthor.author_id.in_(authors)))
            db.execute(delete(AuthorAlias).where(AuthorAlias.author_id.in_(authors)))
            db.execute(delete(Author).where(Author.id.in_(authors)))


def test_only_books_that_share_an_isbn_are_compared():
    asked = []

    def linked(a, b):
        asked.append((a, b))
        return True

    groups = book_duplicates._components(list(range(1, 9)), linked, [[1, 2], [2, 3], [1, 3], [5, 6]])
    assert groups == [[1, 2, 3], [5, 6]] and asked == [(1, 2), (2, 3), (5, 6)]
    assert book_duplicates._components([1, 2, 3], lambda a, b: a + b == 4) == [[1, 3]]


def test_books_joined_over_two_isbns_are_one_group(shelf):
    with session_scope() as db:
        ids = [shelf(db, f"Zz Chain {name}", title=f"Zz {name}", isbn=isbn, isbn_alternates=json.dumps(alt)).id
               for name, isbn, alt in (("Harbour", "9780306406157", []), ("Orchard", "9783161484100", ["9780306406157"]),
                                       ("Lantern", "9783161484100", []), ("Meadow", "9781861972712", []))]
        assert _groups(db, ids)["book_isbn"] == [ids[:3]]
        db.rollback()
