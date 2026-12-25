"""The corrections of stored publishers and of series without one (services/publisher_corrections.py). Titles and
people are made up; the publishers are ones the shared list knows, as examples."""

import json

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, CvCache, IsbnCache, Publisher, Series
from app.services import publisher_corrections as pc
from app.services.comicvine import volume_cache_key
from app.services.corrections import KINDS, Fix
from app.services.library import assign_series, get_or_create_publisher
from tests.test_language_corrections import _fixes, item  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def filed(item):  # noqa: F811
    """``filed(name, publisher, **columns)``: a comic in the series of its name; ``shelf`` = its series' publisher."""
    def make(name: str, publisher: str | None, kind: str = "comic", shelf: str | None = None, **columns) -> int:
        cid = item(kind, name, publisher_name=publisher, language="en",
                   **{"title": None, "language_source": "comicinfo"} | columns)
        with session_scope() as db:
            comic = db.get(Comic, cid)
            assign_series(db, comic, comic.library)
            comic.publisher_name = publisher  # as an older version stored it
            comic.series.publisher = get_or_create_publisher(db, shelf or publisher)
        return cid

    yield make
    with session_scope() as db:
        for series in db.scalars(select(Series).where(Series.name.like("Zq%"))):
            db.delete(series)


def _new(fix: Fix) -> tuple:
    return fix.new["publisher_name"], fix.reason, fix.sure


@pytest.mark.parametrize("n, kind, stored, new, reason", [
    (1, "book", "Independently published", None, pc.NONE),
    (2, "book", "reader0427", None, pc.NONE),
    (3, "comic", "Image - Example Studio", "Image", pc.JOINED),
    (4, "comic", "Scholastic - Graphix", "Graphix", pc.JOINED),
    (5, "book", "Helion (Sensus)", "Sensus", pc.JOINED),
])
def test_names_that_are_no_publisher(filed, n, kind, stored, new, reason):
    cid = filed(f"Zqname{n} 01.{'epub' if kind == 'book' else 'cbz'}", stored, kind, series_name=f"Zqname{n}")
    assert _new(_fixes([cid], "publisher")[cid]) == (new, reason, True)


def test_the_catalogue_knows_the_publisher(filed):
    isbn = "9788300000024"
    with session_scope() as db:
        for source, name in (("google", "Independently published"), ("openlibrary", "Zqriver Press")):
            db.add(IsbnCache(key=f"{source}:{isbn}", payload=json.dumps({"title": "Zqcat", "publisher": name})))
    try:
        cid = filed("Zqcat.epub", "Unknown", "book", series_name="Zqcat", isbn=isbn)
        other = filed("Quiet Rooms.epub", "Unknown", "book", series_name="Zqrooms", isbn=isbn, isbn_source="epub")
        fixes = _fixes([cid, other], "publisher")
        assert _new(fixes[cid]) == ("Zqriver Press", pc.NONE, True)
        assert _new(fixes[other]) == (None, pc.NONE, True)  # the ISBN of another book, from an advert
    finally:
        with session_scope() as db:
            for source in ("google", "openlibrary"):
                db.delete(db.get(IsbnCache, f"{source}:{isbn}"))


def test_what_contradicts_a_comics_publisher(filed):
    """The file name is evidence, the rest are hints; an imprint is no contradiction."""
    named = filed("Zqstar 001 (2019) (Image).cbz", "Marvel", series_name="Zqstar")
    polish = filed("Zqmoon 001 (2019).cbz", "Egmont Polska", series_name="Zqmoon")
    beside = filed("Zqmoon 002 (2019).cbz", "Marvel", series_name="Zqmoon")
    alone = filed("Zqsun 001 (2019).cbz", "Egmont Polska", series_name="Zqsun")
    online = filed("Zqcloud 001 (2019).cbz", "Marvel", series_name="Zqcloud")
    imprint = filed("Zqrain 001 (2019).cbz", "Vertigo", series_name="Zqrain")
    run = [filed(f"Zqwind {i:03d} (2019).cbz", "IDW", series_name="Zqwind") for i in range(1, 12)]
    odd = filed("Zqwind 012 (2019).cbz", "Marvel", series_name="Zqwind")
    guessed = filed("Zqsnow 001 (2019).cbz", "Egmont Polska", series_name="Zqsnow", language_source="default")
    volumes = {online: (9700411, "Dynamite Entertainment"), imprint: (9700412, "DC Comics")}
    with session_scope() as db:
        for cid, (volume, name) in volumes.items():
            db.get(Comic, cid).series.cv_volume_id = volume
            db.add(CvCache(key=volume_cache_key(volume), payload=json.dumps({"id": volume, "publisher": {"name": name}})))
    try:
        fixes = _fixes([named, polish, beside, alone, online, imprint, *run, odd, guessed], "publisher")
    finally:
        with session_scope() as db:
            for volume, _name in volumes.values():
                db.delete(db.get(CvCache, volume_cache_key(volume)))
    assert {cid: _new(f) for cid, f in fixes.items()} == {
        named: ("Image", pc.NAMED, True), polish: ("Marvel", pc.POLISH, False), alone: (None, pc.POLISH, False),
        online: ("Dynamite", pc.COMICVINE, False), odd: ("IDW", pc.RUN, False)}


def test_what_was_applied_is_not_proposed_back(filed):
    """Weaker evidence says nothing against a name that stronger evidence has: file name, ComicVine, the run."""
    named = filed("Zqember 001 (2019) (Image).cbz", "Marvel", series_name="Zqember")
    settled = filed("Zqember 002 (2019) (Image).cbz", "Image", series_name="Zqember")
    house = filed("Zqfrost 001 (2019) (Egmont).cbz", "Egmont Polska", series_name="Zqfrost")  # the file says so too
    online = filed("Zqdune 012 (2019).cbz", "IDW", series_name="Zqdune")
    run = [filed(f"Zqdune {i:03d} (2019).cbz", "IDW", series_name="Zqdune") for i in range(1, 12)]
    polish = filed("Zqgrove 030 (2019).cbz", "Egmont Polska", series_name="Zqgrove")
    beside = [filed(f"Zqgrove {i:03d} (2019).cbz", "Marvel" if i == 1 else "Egmont Polska", series_name="Zqgrove")
              for i in range(1, 30)]
    volumes = {named: (9700421, "Marvel"), online: (9700422, "Dynamite Entertainment")}
    with session_scope() as db:
        for cid, (volume, name) in volumes.items():
            db.get(Comic, cid).series.cv_volume_id = volume
            db.add(CvCache(key=volume_cache_key(volume), payload=json.dumps({"id": volume, "publisher": {"name": name}})))
    ids = [named, settled, house, online, *run, polish, *beside]
    try:
        fixes = _fixes(ids, "publisher")
        assert {cid: _new(fixes[cid]) for cid in ids if cid in fixes and cid not in (*run, *beside)} == {
            named: ("Image", pc.NAMED, True), online: ("Dynamite", pc.COMICVINE, False), polish: ("Marvel", pc.POLISH, False)}
        for cid in (named, online, polish):  # these alone, the others of their runs stay
            with session_scope() as db:
                KINDS["publisher"].apply(db, fixes[cid])
        assert not {named, settled, house, online, polish} & set(_fixes(ids, "publisher"))
    finally:
        with session_scope() as db:
            for volume, _name in volumes.values():
                db.delete(db.get(CvCache, volume_cache_key(volume)))


def test_a_locked_name_stays(filed):
    cid = filed("Zqlock 01.cbz", "Unknown", series_name="Zqlock", locked_fields_json='["publisher_name"]')
    assert _fixes([cid], "publisher") == {}


def test_the_series_follows_its_last_item_and_comes_back(filed):
    first = filed("Zqtide 001 (2019).cbz", "Image - Example Studio", series_name="Zqtide")
    second = filed("Zqtide 002 (2019).cbz", "Image - Example Studio", series_name="Zqtide")
    fixes, kind, kept = _fixes([first, second], "publisher"), KINDS["publisher"], {}

    def shelf(db) -> str | None:
        return db.get(Comic, first).series.publisher.name

    with session_scope() as db:
        kept[first] = kind.apply(db, fixes[first])
        assert shelf(db) == "Image - Example Studio"  # the other issue still has it
        kept[second] = kind.apply(db, fixes[second])
        assert shelf(db) == "Image" and db.get(Comic, second).publisher_name == "Image"
    for cid in (second, first):
        with session_scope() as db:
            kind.undo(db, Fix(**{**fixes[cid].__dict__, "kept": json.loads(json.dumps(kept[cid]))}))
    with session_scope() as db:
        assert shelf(db) == db.get(Comic, first).publisher_name == "Image - Example Studio"


def _series_fixes(comic_ids: list[int]) -> dict[int, Fix]:
    """The proposals for the series of these comics, by comic; applied and undone they leave what was there."""
    kind = KINDS["series_publisher"]
    with session_scope() as db:
        mine = {db.get(Comic, cid).series_id: cid for cid in comic_ids}
        found = {mine[f.entity_id]: f for f in kind.propose(db) if f.entity_id in mine}
        for f in found.values():
            assert f.entity == "series" and kind.current(db, f) == f.old
            kept = kind.apply(db, f)
            db.flush()
            assert kind.current(db, f) == f.new
            kind.undo(db, Fix(**{**f.__dict__, "kept": kept}))
            db.flush()
            assert kind.current(db, f) == f.old
        db.rollback()
    return found


def test_a_series_takes_the_publisher_of_its_items(filed):
    def series(name: str, *publishers: str | None, shelf: str | None = None) -> int:
        ids = [filed(f"{name} {i:03d} (2019).cbz", p, series_name=name) for i, p in enumerate(publishers, 1)]
        with session_scope() as db:
            db.get(Comic, ids[0]).series.publisher = get_or_create_publisher(db, shelf)
        return ids[0]

    one = series("Zqone", "Marvel", None, "Marvel")
    most = series("Zqmost", "Marvel", "Marvel", "Image")
    tie = series("Zqtie", "Marvel", "Image")
    none = series("Zqnone", None)
    no_name = series("Zqnoname", "Virtualo", shelf="Virtualo")
    better = series("Zqbetter", "Virtualo", "Marvel", shelf="Virtualo")
    kept = series("Zqkept", "Marvel", shelf="Image")  # it has one: never replaced
    fixes = _series_fixes([one, most, tie, none, no_name, better, kept])
    assert {cid: _new(f) for cid, f in fixes.items()} == {
        one: ("Marvel", pc.ITEMS, True), most: ("Marvel", pc.ITEMS, False), no_name: (None, pc.NONE, True),
        better: ("Marvel", pc.ITEMS, True)}


def test_series_of_a_new_publisher_agree_on_its_spelling(filed):
    kind = KINDS["series_publisher"]
    ids = [filed(f"Zq{n} 001 (2019).cbz", name, series_name=f"Zq{n}")
           for n, name in enumerate(("Zq Lantern Press", "Zq Lantern-Press"), 1)]
    with session_scope() as db:
        shelves = [db.get(Comic, cid).series for cid in ids]
        for series in shelves:
            series.publisher = None
        db.flush()
        for row in db.scalars(select(Publisher).where(Publisher.name.like("Zq Lantern%"))):
            db.delete(row)
        db.flush()
        found = [f for f in kind.propose(db) if f.entity_id in {s.id for s in shelves}]
        assert [f.new for f in found] == [{"publisher_name": "Zq Lantern Press"}] * 2
        for fix in found:
            kind.apply(db, fix)
            db.flush()
            assert kind.current(db, fix) == fix.new
        db.rollback()
