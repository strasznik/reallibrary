"""The rules of a user limited to some libraries (``library_access``), model by model: for each of them one row of a
library the user may see, one of a library kept from the user, one whose item is gone and one without an item, read in
every way the app reads. A model that points at an item needs a rule, or a reason in ``NO_RULE``."""
import re
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import (Boolean, DateTime, Float, Integer, LargeBinary, create_engine, delete, func, insert, literal, select,
                        text, update)
from sqlalchemy.orm import aliased, lazyload, selectinload, sessionmaker

from app import library_access
from app import models as m
from app.db import Base

pytestmark = pytest.mark.filterwarnings("ignore:SELECT statement has a cartesian product")  # two tables, on purpose

SHOWN, HIDDEN, GONE = 1, 2, 9  # ids: of the library, and of every item and series of it
OWNED = (m.Comic, m.Series, m.Audiobook, m.VideoCourse, m.Podcast, m.Article, m.WatchVideo)
# a column that says which item, series or library a row is about
KEYS = ("library_id", "comic_id", "series_id", "audiobook_id", "course_id", "podcast_id", "article_id", "watch_id", "book_id")

MINE = "rows of the user asking, who read those items; what they are is read from the item"
ADMIN = "only administrators' pages and jobs read it"
VIA = "read for an item the user was allowed to open"
NO_RULE = {
    m.LibraryGrant: "the rules are made from it", m.AiUsage: ADMIN, m.BookRename: ADMIN, m.BookVersionChoice: MINE,
    m.ComicHash: ADMIN, m.ContentsText: ADMIN, m.DumpAction: ADMIN, m.DumpPublisherAnswer: ADMIN, m.DuplicateMember: ADMIN,
    m.FileRename: ADMIN, m.KoSyncProgress: MINE, m.LibraryMove: ADMIN, m.OrganizeItem: ADMIN, m.Proposal: ADMIN,
    m.ReadingDay: MINE, m.RunCheck: VIA, m.SeriesFix: ADMIN, m.SeriesMerge: ADMIN, m.SeriesRename: ADMIN, m.SyncDocument: MINE,
    m.TagCleanupChange: ADMIN, m.TagMergeEntry: ADMIN, m.TagSuggestion: ADMIN, m.TrashItem: ADMIN,
}


def _by(*keys: str) -> list[tuple[dict, bool]]:
    """Rows that need each of ``keys`` to point at something the user may see."""
    rows = [({k: SHOWN for k in keys}, True)]
    for key in keys:
        rows += [({**{k: SHOWN for k in keys}, key: other}, False) for other in (HIDDEN, GONE, None)]
    return rows


def _any() -> list[tuple[dict, bool]]:
    """Rows that point at one of four things (or, oddly, at two: one the user may see is enough)."""
    keys = ("comic_id", "series_id", "audiobook_id", "course_id")
    rows = [({}, False), ({"comic_id": HIDDEN, "series_id": SHOWN}, True), ({"comic_id": GONE, "course_id": SHOWN}, True),
            ({"series_id": HIDDEN, "audiobook_id": GONE}, False)]
    return rows + [({k: other}, other == SHOWN) for k in keys for other in (SHOWN, HIDDEN, GONE)]


ITEM, AUDIO, COURSE, PODCAST = _by("comic_id"), _by("audiobook_id"), _by("course_id"), _by("podcast_id")
TOPIC = [({"id": 1}, True), ({"id": 2}, False), ({"id": 3}, True), ({"id": 4}, False), ({"id": 5}, False)]
# the rows of every model with a rule, and whether the user sees them. A key that cannot be empty leaves that row out
CASES: dict[type, list[tuple[dict, bool]]] = {
    m.Library: [],  # made by the fixture: four libraries, one of them the user's
    **{model: [({"id": SHOWN, "library_id": SHOWN}, True), ({"id": HIDDEN, "library_id": HIDDEN}, False),
               ({"id": 3, "library_id": GONE}, False)] for model in OWNED},
    m.Comic: [({"id": SHOWN, "library_id": SHOWN, "series_id": SHOWN}, True),
              ({"id": HIDDEN, "library_id": HIDDEN, "series_id": SHOWN}, False),
              ({"id": 3, "library_id": GONE, "series_id": HIDDEN}, False),
              ({"id": 4, "library_id": SHOWN, "series_id": HIDDEN}, True)],
    m.Series: [({"id": SHOWN, "library_id": SHOWN, "publisher_id": 1, "cover_comic_id": SHOWN}, True),
               ({"id": HIDDEN, "library_id": HIDDEN, "publisher_id": 2, "cover_comic_id": HIDDEN}, False),
               ({"id": 3, "library_id": SHOWN, "publisher_id": 3}, True),
               ({"id": 4, "library_id": HIDDEN, "publisher_id": 3}, False),
               ({"id": 5, "library_id": SHOWN}, True), ({"id": 6, "library_id": GONE, "publisher_id": 4}, False)],
    m.SavedView: _by("library_id"),
    m.ReadingPlan: [({}, False)],
    m.Publisher: TOPIC, m.Tag: TOPIC, m.Author: TOPIC,  # 1 of a shown item, 2 of a hidden, 3 of both, 4 of a gone one, 5 of none
    m.BookAuthor: [({"comic_id": SHOWN, "author_id": 1}, True), ({"comic_id": HIDDEN, "author_id": 2}, False),
                   ({"comic_id": SHOWN, "author_id": 3}, True), ({"comic_id": HIDDEN, "author_id": 3}, False),
                   ({"comic_id": GONE, "author_id": 4}, False)],
    m.ReadProgress: ITEM, m.ReadingStatus: ITEM, m.ShelfItem: ITEM, m.StoryDate: ITEM,
    m.Highlight: [*ITEM[:3], ({"comic_id": None}, True)],  # a passage of a book the library does not have
    m.VariantCover: _by("series_id"), m.ArticleState: _by("article_id"), m.WatchState: _by("watch_id"),
    m.AudioLink: _by("book_id", "audiobook_id"), m.VideoLink: _by("book_id", "course_id"),
    m.AudioTrack: AUDIO, m.AudioProgress: AUDIO,
    m.VideoLesson: COURSE, m.VideoSubtitleFile: COURSE, m.VideoProgress: COURSE, m.VideoYoutubeMatch: COURSE,
    m.PodcastEpisode: PODCAST, m.PodcastProgress: PODCAST, m.PodcastView: PODCAST, m.PodcastExtract: PODCAST,
    m.QueueItem: _any(), m.Favorite: _any(),
}


def _value(column, n: int):
    """Something of the column's type, another for each row (the keys are not checked here)."""
    kinds = ((Boolean, False), (DateTime, datetime(2026, 1, 1)), (LargeBinary, b"x"), (Float, float(n)), (Integer, 100 + n))
    return next((value for kind, value in kinds if isinstance(column.type, kind)), f"x{n}")


def _fill(conn, table, wanted: dict, n: int) -> dict | None:
    if any(value is None and not table.c[name].nullable for name, value in wanted.items()):
        return None  # such a row cannot be
    row = dict(wanted)
    for column in table.c:
        if column.name not in row and not column.nullable and column.default is None and column is not table.autoincrement_column:
            row[column.name] = _value(column, n)
    made = conn.execute(insert(table).values(row)).inserted_primary_key
    return dict(zip((c.name for c in table.primary_key), made))


def _pk(model) -> tuple:
    return tuple(getattr(model, model.__mapper__.get_property_by_column(c).key) for c in model.__mapper__.primary_key)


def _id(row) -> tuple:
    return tuple(getattr(row, c.key) for c in _pk(type(row)))


@pytest.fixture(scope="module")
def shelf(tmp_path_factory):
    """(sessions, user id, {model: {primary key: shown}}): a database of its own, foreign keys not checked, so that a
    row can point at an item that is gone."""
    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('rules')}/rules.db")
    Base.metadata.create_all(engine)
    seen: dict[type, dict[tuple, bool]] = {}
    with engine.begin() as conn:
        for i, more in ((SHOWN, {}), (HIDDEN, {}), (3, {"enabled": False}), (4, {"is_dump": True})):
            _fill(conn, m.Library.__table__, {"id": i, **more}, i)
        seen[m.Library] = {(SHOWN,): True, (HIDDEN,): False, (3,): False, (4,): False}
        _fill(conn, m.User.__table__, {"id": 7, "is_admin": False, "limited_libraries": True}, 7)
        for library in (SHOWN, 3, 4):  # a library switched off and the Dump stay closed whatever the grants say
            conn.execute(insert(m.LibraryGrant.__table__).values(user_id=7, library_id=library))
        for comic, tag in ((SHOWN, 1), (HIDDEN, 2), (SHOWN, 3), (HIDDEN, 3), (GONE, 4)):
            _fill(conn, m.comic_tags, {"comic_id": comic, "tag_id": tag}, tag)
        for model in (m.DuplicateMember, m.OrganizeItem, m.Proposal, m.TagSuggestion):  # no rule, but a way to an item
            for comic in (SHOWN, HIDDEN):
                _fill(conn, model.__table__, {"comic_id": comic}, comic)
        n = 0
        for model, rows in CASES.items():
            for wanted, shown in rows:
                n += 1
                made = _fill(conn, model.__table__, wanted, n)
                if made is not None:
                    seen.setdefault(model, {})[tuple(made.values())] = shown
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    yield sessions, 7, seen
    engine.dispose()


@pytest.fixture
def reader(shelf):
    """A session of the limited user, as a request has it."""
    sessions, user_id, _seen = shelf
    with sessions() as db:
        library_access.bind_user(db, db.get(m.User, user_id))
        yield db
        db.rollback()


def _models(argument="model"):
    return pytest.mark.parametrize(argument, list(CASES), ids=lambda model: model.__name__)


def _ruled() -> set[type]:
    return {rule.entity.class_ for rule in library_access._criteria((1,))}


def test_every_model_about_an_item_has_a_rule_or_a_reason():
    points = tuple(f"_{key}" for key in KEYS)
    about = {mapper.class_ for mapper in Base.registry.mappers if any(f"_{c.key}".endswith(points) for c in mapper.column_attrs)}
    open_ = {model.__name__ for model in about - _ruled() - set(NO_RULE)}
    assert not open_, "a limited user reads rows about items of every library: a rule in library_access, or a reason here"
    assert not {model.__name__ for model in _ruled() & set(NO_RULE)}
    assert _ruled() == set(CASES), "every rule is tried below"


def test_no_page_reads_rows_in_the_two_ways_the_rules_do_not_reach():
    """``join(aliased(Comic), ...)``: SQLAlchemy writes the rule of the second name for the first one. ``joinedload``: it
    writes none. Both show every row, so only pages of administrators and jobs may use them (``selectinload``, two names in
    ``select`` or ``where`` and subqueries are fine, tried below). An item's library may come along: it has the same rule."""
    corrections = {"tag_corrections.py", "publisher_corrections.py", "isbn_corrections.py", "audiobook_corrections.py",
                   "language_corrections.py", "video_corrections.py"}
    joined = set()
    for file in Path(library_access.__file__).parent.rglob("*.py"):
        source = file.read_text(encoding="utf-8")
        names = re.findall(r"(\w+) = (?:orm\.)?aliased\(", source)
        if "joinedload(" in source or any(re.search(rf"join\(\s*{name}\b", source) for name in names):
            joined.add(file.name)
    assert joined == corrections | {"reorganize.py", "autotag.py", "book_files.py"}
    always = {f"{mapper.class_.__name__}.{r.key}" for mapper in Base.registry.mappers for r in mapper.relationships
              if r.lazy in ("joined", False)}
    assert always == {"Comic.library", "DuplicateMember.comic", "OrganizeItem.comic"}


@_models()
def test_only_what_the_user_may_see_is_read(shelf, reader, model):
    """Every way to read rows: whole, by column, joined (inner, outer), under another name, in a subquery, counted, one by
    its key."""
    sessions, _user, seen = shelf
    rows, key, one = seen[model], _pk(model), _pk(model)[0]
    want = {row for row, shown in rows.items() if shown}
    assert len(rows) > 1 or model is m.ReadingPlan
    assert want or model is m.ReadingPlan
    other = aliased(model)
    other_key = tuple(getattr(other, c.key) for c in key)

    def read(query, pick=tuple) -> set:
        return {pick(row) for row in reader.execute(query)}

    assert {_id(row) for row in reader.scalars(select(model))} == want
    assert {_id(row) for row in reader.scalars(select(other))} == want
    assert {_id(row) for row in reader.query(model)} == want
    assert read(select(*key)) == want
    assert read(select(*other_key)) == want
    everyone = select(*key).select_from(m.User)
    assert read(everyone.join(model, literal(True))) == want
    assert read(everyone.outerjoin(model, literal(True))) == (want or {(None,) * len(key)})
    assert read(select(*key).where(m.User.id == 7)) == want  # a second table, not joined
    assert read(select(*key, *other_key)) == {a + b for a in want for b in want}
    inner = select(*key).subquery()
    assert read(select(*inner.c)) == want
    assert {_id(row) for row in reader.scalars(select(aliased(model, select(model).subquery())))} == want
    found = select(m.User.id).where(select(one).where(one == literal(-1)).exists())
    assert read(found) == set()
    for row in rows:
        same = [c == v for c, v in zip(key, row)]
        assert read(select(m.User.id).where(select(*key).where(*same).exists())) == ({(7,)} if row in want else set())
        assert read(select(m.User.id).where(literal(row[0]).in_(select(one).where(*same)))) == ({(7,)} if row in want else set())
        with sessions() as fresh:
            fresh.info.update(reader.info)
            assert (fresh.get(model, row if len(row) > 1 else row[0]) is not None) is (row in want), row
    assert reader.scalar(select(func.count()).select_from(model)) == len(want)
    assert reader.scalar(select(func.count(one))) == len(want)
    assert reader.query(model).count() == len(want)
    assert reader.scalar(select(func.count()).select_from(select(model).subquery())) == len(want)
    assert read(select(*key).union_all(select(*other_key))) == want


def _relations() -> list:
    ruled = set(CASES)
    return [(mapper.class_, relation) for mapper in sorted(Base.registry.mappers, key=lambda x: x.class_.__name__)
            for relation in mapper.relationships if relation.mapper.class_ in ruled]


@pytest.mark.parametrize("relation", _relations(), ids=lambda r: f"{r[0].__name__}.{r[1].key}")
def test_nothing_hidden_comes_along_with_another_row(shelf, reader, relation):
    """``comic.tags``, ``series.comics``, ...: read when touched, or in a second query for all rows."""
    sessions, _user, seen = shelf
    parent, prop = relation
    shown = seen[prop.mapper.class_]

    def related(row) -> list:
        value = getattr(row, prop.key)
        return list(value) if prop.uselist else [value] if value is not None else []

    with sessions() as everything:
        want = {_id(row): {_id(x) for x in related(row) if shown.get(_id(x), False)}
                for row in everything.scalars(select(parent))}
    assert any(want.values()), "a row that has something to show"
    for load in (lazyload, selectinload):
        with sessions() as db:
            db.info.update(reader.info)
            for row in db.scalars(select(parent).options(load(getattr(parent, prop.key)))):
                assert {_id(x) for x in related(row)} == want[_id(row)], (load, _id(row))


@_models()
def test_only_what_the_user_may_see_is_changed(shelf, reader, model):
    _sessions, _user, seen = shelf
    want = {row for row, shown in seen[model].items() if shown}
    one = _pk(model)[0]
    assert reader.execute(update(model).values({one.key: one}).execution_options(synchronize_session=False)).rowcount == len(want)
    assert reader.execute(delete(model).execution_options(synchronize_session=False)).rowcount == len(want)
    keys = ", ".join(c.name for c in model.__table__.primary_key)
    left = {tuple(row) for row in reader.execute(text(f"SELECT {keys} FROM {model.__tablename__}"))}
    assert left == set(seen[model]) - want


@_models()
def test_a_rule_looks_up_the_rows_own_item(reader, model):
    """No list of everything the user may see for each statement (it took seconds in a large library), but for the
    publishers: nothing leads from a publisher to its series."""
    query = select(model).with_only_columns(_pk(model)[0])
    sql = str(query.options(*reader.info["library_scope"]).compile(reader.get_bind(), compile_kwargs={"literal_binds": True}))
    plan = [row[3] for row in reader.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + sql)]
    lists = [line for line in plan if "SUBQUERY" in line and "CORRELATED" not in line]
    assert len(lists) == (1 if model is m.Publisher else 0), plan
    if model not in (m.Publisher, m.ReadingPlan, m.Library):
        table = model.__tablename__
        assert not [line for line in plan if line.startswith("SCAN") and line.split()[1] != table], plan


def test_a_library_given_or_taken_counts_at_the_next_request(reader):
    """The rules of a set of libraries are kept, not which set a user has: another set, and back again."""
    user = reader.get(m.User, 7)
    models = (m.Comic, m.Series, m.ReadProgress, m.Tag, m.Publisher)

    def seen() -> list[set]:
        library_access.bind_user(reader, user)
        reader.expunge_all()
        return [{_id(row) for row in reader.scalars(select(model))} for model in models]

    first = seen()
    assert all(first)
    reader.execute(insert(m.LibraryGrant.__table__).values(user_id=7, library_id=HIDDEN))
    more = seen()
    assert all(a < b for a, b in zip(first, more))
    reader.execute(delete(m.LibraryGrant).where(m.LibraryGrant.library_id == SHOWN))
    other = seen()
    assert all(b and not (a & b) for a, b in zip(first[:3], other[:3])) and other[3:] != first[3:]
    reader.rollback()
    assert seen() == first
