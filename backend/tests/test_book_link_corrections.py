"""The review lists about the links between books (services/book_link_corrections.py): what they propose, what they
leave alone, and that taking a correction back restores the very links. A library in memory, made-up names, no file."""

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import install_language
from app.models import Base, Comic, Correction, Favorite, Library, Series, SeriesMerge, Tag, User, utcnow
from app.services import book_link_corrections as links
from app.services import book_versions, corrections, dump_books, series_merge
from app.services.book_universes import namer
from app.services.filename_parser import number_value, series_key
from tests.test_book_identity import ADAM, EWA, FAR, NEAR_A, NEAR_B, book

LINK = links._LINK + links._TYPE


class Shelf:
    """A Books library in memory, and the corrections review as services/corrections.py runs it."""

    def __init__(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.db = Session(engine)
        self.library = Library(name="Books", path="/b", kind="book")
        self.db.add(self.library)
        self.db.flush()

    def put(self, name: str, title: str, author=ADAM, *, of: Comic | None = None, cycle: str | None = None, key=None,
            **cols) -> Comic:
        """A book in the series of its cycle (or title), or, with ``of``, another file of that book."""
        comic = book(name, title, author, library_id=self.library.id, library=self.library,
                     number_value=number_value(cols.get("number")), **({"path": f"/b/{name}"} | cols))
        if of is not None:
            comic.book_id, comic.file_role = of.id, "format"
            comic.locked_fields_json = cols.get("locked_fields_json") or '["book"]'
        else:
            comic.series = self.series(cycle or title, key)
        comic.series_name = cycle or title
        self.db.add(comic)
        self.db.flush()
        return comic

    def series(self, name: str, key: str | None = None) -> Series:
        key = key or series_key(name)
        found = self.db.scalar(select(Series).where(Series.key == key))
        if found is None:
            found = Series(library_id=self.library.id, key=key, name=name)
            self.db.add(found)
            self.db.flush()
        return found

    def found(self, kind: str) -> list[corrections.Fix]:
        fixes = list(corrections.KINDS[kind].propose(self.db))
        for fix in fixes:  # what the review asks of every provider
            assert not fix.sure and fix.reason and fix.label and set(fix.old) == set(fix.new) and fix.old != fix.new
            assert json.loads(json.dumps(fix.new)) == fix.new
            assert self.now(kind, fix) == fix.old
        places = [(f.entity, f.entity_id) for f in fixes]
        assert len(places) == len(set(places))  # the review keeps one proposal of a kind for an item
        return fixes

    def now(self, kind: str, fix: corrections.Fix) -> dict:
        current = corrections.KINDS[kind].current
        if current is not None:
            return current(self.db, fix)
        row = self.db.get({"comic": Comic, "series": Series}[fix.entity], fix.entity_id)
        return {name: getattr(row, name) for name in fix.old}

    def apply(self, kind: str, fix: corrections.Fix) -> corrections.Fix:
        self.db.expire_all()
        kept = json.loads(json.dumps(corrections.KINDS[kind].apply(self.db, fix)))
        self.db.flush()
        self.db.expire_all()
        assert self.now(kind, fix) == fix.new
        return corrections.Fix(fix.entity, fix.entity_id, fix.label, fix.old, fix.new, fix.reason, fix.sure, kept)

    def undo(self, kind: str, fix: corrections.Fix) -> None:
        corrections.KINDS[kind].undo(self.db, fix)
        self.db.flush()
        self.db.expire_all()
        assert self.now(kind, fix) == fix.old

    def rows(self) -> dict:
        """Every link of the library, and its series."""
        self.db.flush()
        self.db.expire_all()
        return {c.id: {n: getattr(c, n) for n in LINK} for c in self.db.scalars(select(Comic))} | {
            f"series {s.id}": (s.key, s.name, s.universe, s.universe_ai, s.name_locked, s.book_total)
            for s in self.db.scalars(select(Series))}


@pytest.fixture
def shelf():
    dump_books.forget()
    shelf = Shelf()
    yield shelf
    shelf.db.close()
    dump_books.forget()


def _said(comic) -> str:
    return f"{comic.title} (#{comic.id})"


# --- another book than the one it is part of --------------------------------------------------------------------------

LAMP = "Zorvo Saga 01 - Night Lamp - Adam Zorvo"  # how the app names the files of the book


@pytest.mark.parametrize("came, title, author, cols, reason", [
    ("Zorvo Saga 02 - Glass Harbour.mobi", "Glass Harbour", ADAM, {"number": "2"}, links.VOLUME),
    ("Zorvo Saga 02 - Glass Harbour.mobi", "Glass Harbour", ADAM, {"number": "2", "isbn": FAR}, links.VOLUME),
    ("Winter Gardens - Adam Zorvo.mobi", "Winter Gardens", ADAM, {"number": "1"}, links.NAMES),
    ("Winter Gardens - Adam Zorvo.epub", "Winter Gardens", ADAM, {}, links.NAMES),
    # the book in another writing
    ("night-lamp-adam-zorvo-shop.pdf", "Night Lamp", ADAM, {}, None),
    ("scan0012.pdf", "Night Lamp: a novel", None, {}, None),
    ("scan0012.pdf", "scan0012", None, {"isbn": FAR}, None),
    (f"{LAMP}.mobi", "Adam Zorvo", "Night Lamp", {"number": "3"}, None),  # read wrongly, but its name is the book's
    ("Zorvo Saga 01 - Night Lamp.mobi", "Zorvo Saga", None, {"number": "3"}, None),  # its name says volume 1
])
def test_a_file_that_is_another_book(shelf, came, title, author, cols, reason):
    main = shelf.put(f"{LAMP}.epub", "Night Lamp", cycle="Zorvo Saga", number="1", isbn=FAR)
    file = shelf.put(f"{LAMP} (2){Path(came).suffix}", title, author, of=main, original_name=came, **cols)
    fixes = shelf.found("book_apart")
    assert [(f.entity_id, f.old, f.new, f.reason) for f in fixes] == (
        [(file.id, {"part_of": _said(main)}, {"part_of": None}, reason)] if reason else [])


@pytest.mark.parametrize("came, cols, reason", [
    ("Night Lamp - Tom II.mobi", {}, links.VOLUME),
    ("Zorvo Saga 3 - Night Lamp.mobi", {"number": "3"}, None),  # the book just does not say its number
    ("Zorvo Saga 3 - Night Lamp.mobi", {}, None),
])
def test_a_volume_next_to_a_book_without_a_number(shelf, came, cols, reason):
    main = shelf.put("Night Lamp.epub", "Night Lamp")
    shelf.put("Night Lamp.mobi", "Night Lamp", of=main, original_name=came, **cols)
    assert [f.reason for f in shelf.found("book_apart")] == ([reason] if reason else [])


def test_a_file_that_is_another_book_of_the_library(shelf):
    one = shelf.put(f"{LAMP}.epub", "Night Lamp", cycle="Zorvo Saga", number="1")
    two = shelf.put("Zorvo Saga 02 - Glass Harbour.epub", "Glass Harbour", cycle="Zorvo Saga", number="2")
    file = shelf.put(f"{LAMP}.mobi", "Glass Harbour", of=one, original_name="Glass Harbour - Adam Zorvo.mobi",
                     number="2", version_default=True)
    before = shelf.rows()
    (fix,) = shelf.found("book_apart")
    assert fix.new == {"part_of": _said(two)}
    done = shelf.apply("book_apart", fix)
    assert (file.book_id, file.file_role, file.series_id) == (two.id, "format", None)
    assert not shelf.found("book_apart") and not shelf.found("book_together")
    shelf.undo("book_apart", done)
    assert shelf.rows() == before


def test_a_file_becomes_a_book_of_its_own_and_goes_back(shelf):
    main = shelf.put(f"{LAMP}.epub", "Night Lamp", cycle="Zorvo Saga", number="1")
    file = shelf.put(f"{LAMP} (2).epub", "Winter Gardens", of=main, original_name="Winter Gardens.epub")
    before = shelf.rows()
    (fix,) = shelf.found("book_apart")
    done = shelf.apply("book_apart", fix)
    assert (file.book_id, file.file_role, file.series.name) == (None, "", "Winter Gardens")
    assert not shelf.found("book_apart")
    main.title = "Night Lamps"  # another name of the book is no other book
    shelf.db.flush()
    shelf.undo("book_apart", done)
    main.title = "Night Lamp"
    assert shelf.rows() == before

    # what stands in the way of the undo is said
    done = shelf.apply("book_apart", shelf.found("book_apart")[0])
    main.trashed = True
    shelf.db.flush()
    with pytest.raises(ValueError, match=links.BOOK_GONE):
        corrections.KINDS["book_apart"].undo(shelf.db, done)
    main.trashed = False
    for n in range(2):
        shelf.put(f"{LAMP} ({n + 3}).epub", "Night Lamp", of=main)
    with pytest.raises(ValueError, match=book_versions.TOO_MANY_VERSIONS):
        corrections.KINDS["book_apart"].undo(shelf.db, done)


def test_the_series_a_file_went_to_loses_what_it_got_from_it(shelf):
    second = shelf.put("Tide 02 - Low Water.epub", "Low Water", cycle="Tide", number="2")
    main = shelf.put(f"{LAMP}.epub", "Night Lamp", cycle="Zorvo Saga", number="1")
    file = shelf.put("Tide 03 - High Water.epub", "High Water", of=main, cycle="Tide", number="3", year=2014)
    done = shelf.apply("book_apart", shelf.found("book_apart")[0])
    assert file.series_id == second.series_id and second.series.year == 2014
    shelf.undo("book_apart", done)
    assert second.series.year is None


# --- one book kept as two ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a, b, reason", [
    (("Lamp.epub", "Lamp", ADAM, {"isbn": FAR}), ("x.pdf", "Lamp: a novel", EWA, {"isbn": FAR}), links.SAME_ISBN),
    (("Lamp.epub", "Lamp", ADAM, {"isbn": NEAR_A}), ("x.pdf", "Lamp", ADAM, {"isbn": FAR}), links.SAME_TITLE),
    (("Lamp.epub", "Lamp", ADAM, {}), ("Lamp (2).epub", "Lamp", "A. Zorvo, Adam Zorvo", {}), links.SAME_TITLE),
    (("the-night-lamp-shop.epub", "The Night Lamp", ADAM, {}), ("the-night-lamp-shop.pdf", "NLbook", None, {}),
     links.SAME_NAME),
    (("night-lamp-adam-zorvo.epub", "The Night Lamp", ADAM, {}), ("night-lamp-adam-zorvo.pdf", "q3", "admin", {}),
     links.SAME_NAME),
    (("a.epub", "Night Lamp", ADAM, {"number": "3", "cycle": "Saga"}),
     ("b.mobi", "Saga 3 - The Lamp of a Night", ADAM, {"number": "3", "cycle": "Saga", "key": "saga@2015"}),
     links.SAME_VOLUME),
    # two books, or two that must stay apart
    (("Lamp.epub", "Lamp", ADAM, {}), ("x.pdf", "Lamp", EWA, {}), None),
    (("Lamp.epub", "Lamp", ADAM, {}), ("x.pdf", "Harbour", ADAM, {}), None),
    (("x.epub", "Lamp", ADAM, {"isbn": FAR}), ("y.pdf", "Harbour", EWA, {"isbn": FAR}), None),  # one ISBN by mistake
    (("Lamp.epub", "Lamp", ADAM, {"language": "pl", "language_source": "file"}),
     ("Lamp.pdf", "Lamp", ADAM, {"language": "en", "language_source": "file"}), None),
    (("Lamp.epub", "Lamp", ADAM, {"edition": "Second edition"}),
     ("Lamp.pdf", "Lamp", ADAM, {"edition": "Third edition"}), None),
    (("Lamp.epub", "Lamp", ADAM, {"isbn": NEAR_A}), ("Lamp (2).epub", "Lamp", ADAM, {"isbn": NEAR_B}), None),
    (("Algebra 1.pdf", "Algebra", ADAM, {"isbn": FAR}), ("Algebra 2.pdf", "Algebra", ADAM, {"isbn": FAR}), None),
    (("a.epub", "Night Lamp", ADAM, {"number": "3", "cycle": "Saga"}),
     ("b.mobi", "Harbour", ADAM, {"number": "4", "cycle": "Saga"}), None),
    (("the-night-lamp-shop.epub", "The Night Lamp", ADAM, {}), ("the-night-lamp-shop.pdf", "NLbook", EWA, {}), None),
    # the user took it out of a book
    (("Lamp.epub", "Lamp", ADAM, {}), ("Lamp.pdf", "Lamp", ADAM, {"locked_fields_json": '["book"]'}), None),
])
def test_one_book_kept_as_two(shelf, a, b, reason):
    one, two = (shelf.put(name, title, author, **cols) for name, title, author, cols in (a, b))
    fixes = shelf.found("book_together")
    assert [f.reason for f in fixes] == ([reason] if reason else [])
    if reason:
        assert {fixes[0].entity_id, links._id_in(fixes[0].new["part_of"])} == {one.id, two.id}
        assert fixes[0].old == {"part_of": None}


@pytest.mark.parametrize("cols, stays", [
    (({}, {}), 0),  # the format the reader opens first
    (({}, {"locked_fields_json": '["title"]'}), 1),
    (({}, {"cycle": "Zorvo Saga"}), 1),
    (({"cycle": "Zorvo Saga"}, {"cycle": "Zorvo Saga", "number": "2"}), 1),
])
def test_the_one_that_stays_the_book(shelf, cols, stays):
    rows = [shelf.put(name, "Night Lamp", **c) for name, c in zip(("Night Lamp.epub", "Night Lamp.pdf"), cols)]
    (fix,) = shelf.found("book_together")
    assert fix.new == {"part_of": _said(rows[stays])} and fix.entity_id == rows[1 - stays].id


def test_files_join_as_many_as_fit(shelf):
    """Two books with two EPUBs each: together one EPUB more than a book keeps, so they stay two."""
    main = shelf.put("Night Lamp.epub", "Night Lamp", locked_fields_json='["title"]')
    shelf.put("Night Lamp (2).epub", "Night Lamp", of=main)
    full = shelf.put("Night Lamp (3).epub", "Night Lamp")
    shelf.put("Night Lamp (4).epub", "Night Lamp", of=full)
    pdf = shelf.put("Night Lamp.pdf", "Night Lamp")
    assert [(f.entity_id, f.new["part_of"]) for f in shelf.found("book_together")] == [(pdf.id, _said(main))]


def test_two_books_become_one_and_two_again(shelf):
    main = shelf.put("Night Lamp.epub", "Night Lamp")
    other = shelf.put("Night Lamp.pdf", "Night Lamp", cycle="Night Lamp", key="nightlamp@2015", book_type="Novel",
                      locked_fields_json='["book_type"]')
    own = shelf.put("Night Lamp.djvu", "Night Lamp", of=other)
    other.series.book_total, other.series.year, left = 3, 2015, other.series_id
    user = User(username="reader", password_hash="x")
    shelf.db.add(user)
    shelf.db.flush()
    shelf.db.add(Favorite(user_id=user.id, kind="series", series_id=left))
    shelf.put("Winter Gardens.pdf", "Winter Gardens")
    before = shelf.rows()
    (fix,) = shelf.found("book_together")
    assert fix.new == {"part_of": _said(main)}
    done = shelf.apply("book_together", fix)
    assert {c.id for c in book_versions.files_of(shelf.db, main)} == {main.id, other.id, own.id}
    assert other.series_id is None and main.book_type == "Novel"
    assert shelf.db.scalar(select(Series).where(Series.key == "nightlamp@2015")) is None  # nothing left in it
    assert set(done.kept["comic_ids"]) == {main.id, other.id, own.id}  # their sidecars follow
    assert not shelf.found("book_together") and not shelf.found("book_apart")
    late = shelf.put("Night Lamp.fb2", "Night Lamp", of=main)  # linked since: stays with the book
    shelf.undo("book_together", done)
    assert late.book_id == main.id
    shelf.db.delete(late)
    assert shelf.rows() == before
    assert (other.series_id, other.series.year) == (left, 2015)  # with its place among the favourites
    assert shelf.db.scalars(select(Favorite.series_id)).all() == [left]


def _mark(shelf, *books) -> None:
    """The reading status of a user on each of these books, the first of them on a shelf too."""
    from app.models import ReadingStatus, Shelf as OwnShelf, ShelfItem, User

    user = User(username="reader", password_hash="x")
    shelf.db.add(user)
    shelf.db.flush()
    own = OwnShelf(name="Lent", user_id=user.id)
    shelf.db.add(own)
    shelf.db.flush()
    shelf.db.add_all([ReadingStatus(user_id=user.id, comic_id=c.id, status="paused") for c in books])
    shelf.db.add(ShelfItem(shelf_id=own.id, comic_id=books[0].id))
    shelf.db.flush()


def _marked(shelf) -> tuple[set[int], set[int]]:
    """The items with a reading status, and those on a shelf."""
    from app.models import ReadingStatus, ShelfItem

    shelf.db.expire_all()
    return set(shelf.db.scalars(select(ReadingStatus.comic_id))), set(shelf.db.scalars(select(ShelfItem.comic_id)))


def test_the_marks_of_a_book_follow_it_into_the_other_and_back(shelf):
    main, other = shelf.put("Night Lamp.epub", "Night Lamp"), shelf.put("Night Lamp.pdf", "Night Lamp")
    _mark(shelf, other, main)
    (fix,) = shelf.found("book_together")
    done = shelf.apply("book_together", fix)
    assert other.book_id == main.id and _marked(shelf) == ({main.id}, {main.id})
    shelf.undo("book_together", done)
    assert _marked(shelf) == ({main.id, other.id}, {other.id})


def test_what_a_file_brought_leaves_the_wrong_book_with_it(shelf):
    main = shelf.put(f"{LAMP}.epub", "Night Lamp", cycle="Zorvo Saga", number="1")
    file = shelf.put("Winter Gardens.epub", "Winter Gardens")
    _mark(shelf, file)
    links.book_files.link(shelf.db, file, main, "format", sidecar=False)
    assert _marked(shelf) == ({main.id}, {main.id})
    (fix,) = shelf.found("book_apart")
    done = shelf.apply("book_apart", fix)
    assert file.book_id is None and _marked(shelf) == ({file.id}, {file.id})
    shelf.undo("book_apart", done)
    assert file.book_id == main.id and _marked(shelf) == ({main.id}, {main.id})


def test_a_book_that_changed_since_takes_nothing(shelf):
    main = shelf.put("Night Lamp.epub", "Night Lamp")
    shelf.put("Night Lamp.pdf", "Night Lamp")
    (fix,) = shelf.found("book_together")
    home = shelf.put("Winter Gardens.epub", "Winter Gardens")
    main.book_id, main.file_role = home.id, "format"
    shelf.db.flush()
    with pytest.raises(ValueError, match=links.BOOK_GONE):
        corrections.KINDS["book_together"].apply(shelf.db, fix)


# --- one cycle in two series ------------------------------------------------------------------------------------------

def _two_series(shelf, second="Zorvo Saga", key="zorvosaga@2015", author=ADAM, books=(("3", "Winter Gardens"),), **cols):
    """Volumes 1 and 2 in one series, the others in another one."""
    for number, title in (("1", "Night Lamp"), ("2", "Glass Harbour")):
        shelf.put(f"{title}.epub", title, cycle="Zorvo Saga", number=number)
    for number, title in books:
        shelf.put(f"{title} b.epub", title, author, cycle=second, key=key, number=number, **cols)
    return shelf.series("Zorvo Saga"), shelf.series(second, key)


@pytest.mark.parametrize("second, joins", [
    ({}, True),
    ({"second": "Zorvo Sagga", "key": None}, True),  # a letter apart
    ({"author": [EWA, ADAM]}, True),
    ({"books": (("3", "Winter Gardens"), ("1", "Night Lamp"))}, True),  # the same volume 1 in both
    ({"books": (("1", "Lamp of a Night"),), "language": "de", "language_source": "file"}, True),
    ({"author": EWA}, False),
    ({"author": None}, False),
    ({"second": "Zorvo Stories", "key": None}, False),
    ({"second": "Zorvo Saga 2", "key": None}, False),
])
def test_one_cycle_in_two_series(shelf, second, joins):
    one, two = _two_series(shelf, **second)
    if joins:
        assert [(f.entity, f.entity_id, f.reason) for f in shelf.found("cycle_together")] == [
            ("series", one.id, links.ONE_CYCLE)]
        assert links._id_in(shelf.found("cycle_together")[0].new["joined"]) == two.id
    else:
        assert not shelf.found("cycle_together")


def test_a_volume_that_is_another_book_in_each_series(shelf):
    _two_series(shelf, books=(("1", "Harbour Stories"),), language="pl", language_source="file")
    fixes = shelf.found("cycle_together")
    assert len(fixes) == 1  # the same volume, cycle and author: one book by the rules of the other list
    for book_ in shelf.db.scalars(select(Comic).where(Comic.series_name == "Zorvo Saga")):
        book_.edition = f"Edition {book_.id}"
        book_.creators_json = json.dumps({"author": [ADAM if book_.number != "1" or "Harbour" in book_.title else EWA]})
    shelf.db.flush()
    assert not shelf.found("cycle_together")


def test_one_book_in_two_series_is_no_cycle(shelf):
    for key in (None, "nightlamp@2015"):
        shelf.put(f"Night Lamp {key}.epub", "Night Lamp", key=key, number="1")
    assert not shelf.found("cycle_together") and len(shelf.found("book_together")) == 1


def test_a_cycle_is_joined_and_parted(shelf):
    one, two = _two_series(shelf)
    two.book_total, two.book_total_source, two.universe_ai = 9, "owner", "Zorvo"
    shelf.db.flush()
    before = shelf.rows()
    (fix,) = shelf.found("cycle_together")
    assert fix.new == {"joined": f"Zorvo Saga: Winter Gardens (#{two.id})"}
    done = shelf.apply("cycle_together", fix)
    assert len(list(shelf.db.scalars(select(Comic).where(Comic.series_id == one.id)))) == 3
    assert (one.book_total, one.book_total_source) == (9, "owner")  # the count of volumes goes along
    assert not shelf.found("cycle_together")
    shelf.undo("cycle_together", done)
    assert shelf.rows() == before
    assert not shelf.found("cycle_together")  # the user took it apart


def _listed(shelf, kind: str) -> list[int]:
    """The review looks again: what it offers now."""
    corrections._store(shelf.db, kind, corrections._proposals(shelf.db, corrections.KINDS[kind]))
    return list(shelf.db.scalars(select(Correction.id).where(Correction.kind == kind, Correction.status == "open")))


def test_a_refused_pair_of_books_stays_away_under_another_title_and_the_other_way_round(shelf):
    ids = [shelf.put(f"Night Lamp.{ext}", "Night Lamp", isbn="9780000000019").id for ext in ("epub", "pdf")]
    corrections.leave(shelf.db, _listed(shelf, "book_together"), by=None)
    main, other = (shelf.db.get(Comic, i) for i in ids)
    main.title = "Night Lamp: A Novel"
    assert len(shelf.found("book_together")) == 1 and not _listed(shelf, "book_together")
    shelf.db.get(Comic, ids[1]).locked_fields_json = '["title"]'  # now the other one would stay
    assert [f.entity_id for f in shelf.found("book_together")] == [ids[0]] and not _listed(shelf, "book_together")
    shelf.put("Night Lamp.fb2", "Night Lamp")  # a third file is a pair nobody decided
    assert len(_listed(shelf, "book_together")) == 1


def test_a_refused_pair_of_series_stays_away_with_another_volume(shelf):
    _two_series(shelf)
    corrections.leave(shelf.db, _listed(shelf, "cycle_together"), by=None)
    shelf.library = shelf.db.scalar(select(Library))
    shelf.put("Tin Harbour.epub", "Tin Harbour", cycle="Zorvo Saga", key="zorvosaga@2015", number="4")
    assert len(shelf.found("cycle_together")) == 1 and not _listed(shelf, "cycle_together")


@pytest.mark.parametrize("decided", ["source name", "source year", "target year", "undone merge", "gone"])
def test_what_the_user_decided_about_a_series_stays(shelf, decided):
    one, two = _two_series(shelf)
    if decided == "undone merge":
        shelf.db.add(SeriesMerge(library_id=shelf.library.id, source_id=one.id, target_id=two.id, source_json="{}",
                                 comics_json="[]", variants_json="[]", comics=1, undone_at=utcnow()))
    elif decided == "gone":  # merged elsewhere since the list was made
        (fix,) = shelf.found("cycle_together")
        series_merge.merge(shelf.db, two, shelf.put("Fog.epub", "Fog").series)
        assert shelf.now("cycle_together", fix) not in (fix.old, fix.new)
        return
    else:
        which, field = decided.split()
        setattr({"source": two, "target": one}[which], f"{field}_locked", True)
    shelf.db.flush()
    proposed = shelf.found("cycle_together")
    if decided == "source name":  # the name the user gave stays, the other series joins it
        assert [f.entity_id for f in proposed] == [two.id]
    else:
        assert not proposed


# --- the universe in a series' name -----------------------------------------------------------------------------------

@pytest.mark.parametrize("name, universe", [
    ("Wiedźmin", "Wiedźmin"), ("The Witcher", "Wiedźmin"), ("Metro 2033: Night Lamps", "Metro 2033"),
    ("Świat Dysku", "Świat Dysku"), ("Discworld", "Świat Dysku"),
    ("Lantern Tales", "Lantern Tales"), ("Stories of the Lantern Tales", "Lantern Tales"), ("Fog", "Fog"),
    ("Night in the Fog", None), ("Stranger Tides", None), ("Zorvo Saga", None), (None, None), ("", None),
    ("Metro 2033 / Wiedźmin", None),  # two of them
    ("Spider-Man", None),  # a universe, but not of books
])
def test_the_universe_a_name_says(shelf, name, universe):
    language = install_language.current()
    try:
        install_language.set_current("pl")
        for own in ("Lantern Tales", "Fog"):
            shelf.series(f"{own} of mine").universe = own
        shelf.db.flush()
        assert namer(shelf.db)(name) == universe
    finally:
        install_language.set_current(language)


def test_a_series_gets_the_universe_of_its_name_and_loses_it(shelf):
    first = shelf.put("Night Lamp.epub", "Night Lamp", cycle="Metro 2033", number="1")
    shelf.put("Fog.epub", "Fog", cycle="Star Wars").series.universe = "Lantern Tales"  # the user's own choice
    series = first.series
    series.universe_ai = "Metro"
    before = shelf.rows()
    (fix,) = shelf.found("series_universe")
    assert (fix.entity, fix.entity_id, fix.new) == ("series", series.id, {"universe": "Metro 2033"})
    done = shelf.apply("series_universe", fix)
    assert [t.name for t in first.tags] == ["Metro 2033"] and series.universe_ai is None
    assert done.kept["comic_ids"] == [first.id] and not shelf.found("series_universe")
    shelf.undo("series_universe", done)
    assert not first.tags and shelf.rows() == before

    done = shelf.apply("series_universe", fix)
    from app.services.tag_links import MANUAL, mark

    mark(shelf.db, first, first.tags, MANUAL)  # the user's now
    shelf.undo("series_universe", done)
    assert [t.name for t in shelf.db.scalars(select(Tag)).all()] == ["Metro 2033"] == [t.name for t in first.tags]
