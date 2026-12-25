"""An undo brings a series back as it was (services/series_row.py): every column of its row, and its places in the
users' favourites and read-later queues; for a merge, an accepted group of the series report, a correction and the
trash."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import Boolean, Float, Integer, delete, select

from app.db import session_scope
from app.models import (LIST_SERIES, Comic, Favorite, Library, OwnPlace, Publisher, QueueItem, Series, SeriesFix,
                        TrashItem, User, VariantCover, utcnow)
from app.services import (book_titles, correction_writes, queue, series_merge, series_report, series_row, series_rules,
                          trash)
from app.services.library import assign_series
from tests.test_file_safety_0_26 import _books_lib
from tests.test_one_run_one_series import _groups, _pieces
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_user_series_kept import _series


def _fill(db, series, comic):
    """Every column of the row gets a value of its own (a column added later too)."""
    publisher = db.scalar(select(Publisher).where(Publisher.name == "Example House")) or Publisher(name="Example House")
    db.add(publisher)
    db.flush()
    own = {"id", "library_id", "key", "name", "publisher_id", "cover_comic_id"}
    for i, column in enumerate(Series.__table__.columns):
        if column.name in own:
            continue
        kind = column.type
        value = True if isinstance(kind, Boolean) else 1000 + i if isinstance(kind, (Integer, Float)) else f"v{i}"
        setattr(series, column.key, value)
    series.publisher_id, series.cover_comic_id = publisher.id, comic.id
    series.name_locked_by = series.year_locked_by = "owner"
    db.flush()
    return {c.name: getattr(series, c.key) for c in Series.__table__.columns}


def _row(db, series_id):
    series = db.get(Series, series_id)
    return {c.name: getattr(series, c.key) for c in Series.__table__.columns}


def _users(db, *names):
    out = []
    for name in names:
        user = User(username=name, password_hash="x")
        db.add(user)
        db.flush()
        out.append(user.id)
    return out


def _lists(db, model, user_id):
    query = select(model.series_id).where(model.user_id == user_id)
    return list(db.scalars(query.order_by(model.position) if model is QueueItem else query.order_by(model.series_id)))


def test_the_undo_of_a_merge_brings_back_every_column(libs):  # noqa: F811
    with session_scope() as db:
        target, _ = _series(db, "Whole Hero", 2001, [1, 2])
        source, comics = _series(db, "Whole Hero", 2010, [3, 4])
        before, sid = _fill(db, source, comics[1]), source.id
        done = series_merge.merge(db, source, target)
        assert db.get(Series, sid) is None
        series_merge.undo(db, done["merge_id"])
        assert _row(db, sid) == before
        db.rollback()


def _filed(db, library, title, line):
    comic = Comic(path=f"{library.path}/{title}.epub", library_id=library.id, library=library, file_name=f"{title}.epub",
                  file_ext=".epub", title=title, series_name=line, number="1", number_value=1.0, tags_defaulted=True,
                  format="book" if library.kind == "book" else "tpb")
    db.add(comic)
    db.flush()
    assign_series(db, comic, library)
    db.flush()
    return comic


@pytest.mark.parametrize("kind", ["comic", "book"])
def test_the_undo_of_a_correction_brings_back_the_series_it_emptied(libs, kind):  # noqa: F811
    with session_scope() as db:
        library = _books_lib(db, libs) if kind == "book" else db.scalar(select(Library).where(
            Library.kind == "comic", Library.is_dump.is_(False)))
        comic, other = _filed(db, library, "Whole harbour", "Whole old line"), _filed(db, library, "Whole b", "Whole new line")
        before, sid = _fill(db, comic.series, comic), comic.series_id
        comic.year, comic.publisher_name, other.series.year = 2014, "Example House", 2016
        if kind == "book":  # a series the user named or dated keeps its books against a new book name
            for name in ("name_locked", "name_locked_by", "year_locked", "year_locked_by"):
                before[name] = None if name.endswith("by") else False
                setattr(comic.series, name, before[name])
        user, = _users(db, "wholereader")
        for model in (Favorite, QueueItem):
            db.add(queue._new(model, user, LIST_SERIES, sid))
        notes = OwnPlace(kind="series", entity_id=sid, path=f"{library.path}/Whole old line/My notes")
        db.add(notes)
        db.flush()
        old, new = {"series_name": "Whole old line"}, {"series_name": "Whole new line"}
        kept, _ = correction_writes.apply(db, "comic", comic, new, by=None)
        assert db.get(Series, sid) is None and comic.series_id == other.series_id == notes.entity_id
        assert (other.series.year, other.series.publisher.name) == (2014, "Example House")  # the smaller year, the publisher
        correction_writes.undo(db, "comic", comic, old, json.loads(json.dumps(kept)), by=None)
        db.expire_all()
        assert (comic.series_id, comic.series_name) == (sid, "Whole old line") and _row(db, sid) == before
        assert _lists(db, Favorite, user) == _lists(db, QueueItem, user) == [sid] and notes.entity_id == sid
        assert (other.series.year, other.series.publisher_id) == (2016, None)
        db.rollback()


@pytest.mark.parametrize("kind", ["comic", "book"])
@pytest.mark.parametrize("since,year", [("nothing", 2016), ("another year", 2009), ("the user's year", 2014)])
def test_a_series_that_changed_since_keeps_its_year(libs, kind, since, year):  # noqa: F811
    """The item leaves others behind in its old series, so only the series it went to has something to take back."""
    with session_scope() as db:
        library = _books_lib(db, libs) if kind == "book" else db.scalar(select(Library).where(
            Library.kind == "comic", Library.is_dump.is_(False)))
        comic, stays, other = (_filed(db, library, f"Whole {n}", line) for n, line in (
            ("a", "Whole old line"), ("b", "Whole old line"), ("c", "Whole new line")))
        comic.year, other.series.year = 2014, 2016
        kept, _ = correction_writes.apply(db, "comic", comic, {"series_name": "Whole new line"}, by=None)
        assert other.series.year == 2014
        if since == "another year":
            other.series.year = 2009
        elif since == "the user's year":
            series_rules.lock_year(other.series, 2014, series_rules.OWNER)
        correction_writes.undo(db, "comic", comic, {"series_name": "Whole old line"}, json.loads(json.dumps(kept)), by=None)
        assert other.series.year == year
        if since != "the user's year":  # a series the user dated keeps its books against a new book name
            assert comic.series_id == stays.series_id != other.series_id
        db.rollback()


def test_a_book_renamed_by_an_older_version_gets_what_that_one_kept(libs):  # noqa: F811
    with session_scope() as db:
        library = _books_lib(db, libs)
        book, _other = _filed(db, library, "Whole harbour", "Whole old line"), _filed(db, library, "Whole b", "Whole new line")
        row = book_titles.rename(db, book, {"title": book.title, "series": "Whole new line"}, by=None, sidecar=False)
        row.old_series_json = '{"description": "Mine.", "book_total": 7}'
        book_titles.undo(db, row.id)
        assert (book.series.name, book.series.description, book.series.book_total) == ("Whole old line", "Mine.", 7)
        db.rollback()


def test_the_undo_of_a_report_group_brings_back_every_column_and_the_variant_covers(libs):  # noqa: F811
    with session_scope() as db:
        pieces = _pieces(db, "Wholepieces", range(1, 4), 1997)
        source = pieces[-1]
        comic = db.scalar(select(Comic).where(Comic.series_id == source.id))
        source.description, source.releases_json, source.cover_comic_id = "Mine.", '{"checked": 1}', comic.id
        source.universe_ai, source.book_total = "Example Universe", 7
        cover = VariantCover(series_id=source.id, comic_id=comic.id, path="/none/cover.jpg", file_name="cover.jpg")
        db.add(cover)
        db.flush()
        before, sid = _row(db, source.id), source.id
        group = _groups(db, "Wholepieces")[0]
        done = series_report.apply(db, group["id"])
        assert db.get(Series, sid) is None and cover.series_id != sid
        series_report.undo(db, done["fix_id"])
        assert _row(db, sid) == before and cover.series_id == sid
        db.rollback()


def test_a_restore_from_the_trash_brings_back_every_column_and_the_lists(libs):  # noqa: F811
    with session_scope() as db:
        (ann,) = _users(db, "back-ann")
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        comic = import_file(db, make_cbz(libs / "Comics" / "Whole Solo" / "Whole Solo 001 (2011).cbz"))
        source = db.get(Series, comic.series_id)
        assert source.library_id == lib.id
        before, sid = _fill(db, source, comic), source.id
        queue.set_favorite(db, ann, LIST_SERIES, sid, True)
        queue.add(db, ann, LIST_SERIES, sid)
        db.commit()
        item_id = trash.move_to_trash(db, comic, commit=True).id
        assert db.get(Series, sid) is None and _lists(db, Favorite, ann) == []
    with session_scope() as db:
        trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        assert _row(db, sid) == before
        assert _lists(db, Favorite, ann) == [sid] and _lists(db, QueueItem, ann) == [sid]
        db.execute(delete(User).where(User.id == ann))
        db.commit()


def test_an_older_stored_row_and_a_reference_that_is_gone(libs):  # noqa: F811
    with session_scope() as db:
        target, _ = _series(db, "Older Row", 2001, [1])
        source, _ = _series(db, "Older Row", 2010, [2])
        source.universe = "Example Universe"
        done = series_merge.merge(db, source, target)
        row = db.scalar(select(series_merge.SeriesMerge).where(series_merge.SeriesMerge.id == done["merge_id"]))
        stored = json.loads(row.source_json)
        assert stored["universe"] == "Example Universe"
        row.source_json = json.dumps({k: stored[k] for k in ("key", "name", "year", "universe")}
                                     | {"publisher_id": 987654, "a_column_of_a_newer_version": 1})
        db.flush()
        back = db.get(Series, series_merge.undo(db, done["merge_id"])["source_id"])
        assert (back.name, back.year, back.universe, back.publisher_id) == ("Older Row", 2010, "Example Universe", None)
        db.rollback()


def test_an_id_given_away_meanwhile_is_not_taken_back(libs):  # noqa: F811
    with session_scope() as db:
        s, _ = _series(db, "Id Hero", 2001, [1])
        values = series_row.values(s) | {"key": "idhero@2050"}
        again = series_row.revive(db, s.library_id, values, s.id)
        assert again.id != s.id and again.key == "idhero@2050"
        db.rollback()


def test_the_lists_go_back_with_the_undo_of_a_merge(libs):  # noqa: F811
    with session_scope() as db:
        ann, bob, eve = _users(db, "undo-ann", "undo-bob", "undo-eve")
        target, _ = _series(db, "List Hero", 2001, [1])
        a, _ = _series(db, "List Hero", 2010, [2])
        b, _ = _series(db, "List Hero", 2014, [3])
        other, _ = _series(db, "Another Hero", 2014, [3])
        t, aid, bid, oid = target.id, a.id, b.id, other.id
        for user, kinds in ((ann, (oid, aid, bid)), (bob, (t, aid)), (eve, (aid,))):
            for sid in kinds:
                queue.set_favorite(db, user, LIST_SERIES, sid, True)
                queue.add(db, user, LIST_SERIES, sid)
        first = series_merge.merge(db, a, target)["merge_id"]
        second = series_merge.merge(db, b, target)["merge_id"]
        assert _lists(db, QueueItem, ann) == [oid, t] and _lists(db, QueueItem, bob) == [t]
        queue.set_favorite(db, eve, LIST_SERIES, t, False)  # taken out since: the undo does not put it back
        series_merge.undo(db, first)
        assert _lists(db, Favorite, ann) == sorted([oid, aid, t])  # still there for the other merged series
        assert _lists(db, Favorite, bob) == sorted([t, aid]) and _lists(db, Favorite, eve) == []
        assert _lists(db, QueueItem, eve) == [aid]
        series_merge.undo(db, second)
        assert _lists(db, Favorite, ann) == sorted([oid, aid, bid])  # nobody put the target there
        assert _lists(db, QueueItem, ann) == [oid, aid, bid] and _lists(db, QueueItem, bob) == [t, aid]
        db.rollback()


def test_an_account_with_the_id_of_a_deleted_one_gets_none_of_its_places(libs):  # noqa: F811
    with session_scope() as db:
        (ann, bob), (series, _comics) = _users(db, "back-id-ann", "back-id-bob"), _series(db, "Given Id Hero", 2001, [1])
        sid = series.id
        for user_id in (ann, bob):
            db.add_all([Favorite(user_id=user_id, kind=LIST_SERIES, series_id=sid),
                        QueueItem(user_id=user_id, kind=LIST_SERIES, series_id=sid, position=0)])
        db.flush()
        places = queue.series_places(db, sid)
        for model in (Favorite, QueueItem):
            db.execute(delete(model).where(model.series_id == sid))
        db.get(User, bob).created_at = utcnow() + timedelta(seconds=5)  # another account, made since
        db.flush()
        queue.give_places(db, {sid: places})
        assert _lists(db, Favorite, ann) == _lists(db, QueueItem, ann) == [sid]
        assert _lists(db, Favorite, bob) == _lists(db, QueueItem, bob) == []
        db.rollback()


def test_the_lists_follow_an_accepted_group_and_its_undo(libs):  # noqa: F811
    with session_scope() as db:
        (ann,) = _users(db, "report-ann")
        pieces = _pieces(db, "Listpieces", range(1, 4), 1997)
        for s in pieces[1:]:
            queue.set_favorite(db, ann, LIST_SERIES, s.id, True)
        ids = sorted(s.id for s in pieces[1:])
        done = series_report.apply(db, _groups(db, "Listpieces")[0]["id"])
        target = db.get(SeriesFix, done["fix_id"]).target_id
        assert _lists(db, Favorite, ann) == [target]
        series_report.undo(db, done["fix_id"])
        assert _lists(db, Favorite, ann) == ids
        db.rollback()
