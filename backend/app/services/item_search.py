"""The library's search box: which comics, manga, books and magazines (and which series) a text finds.

Every search asks here: the library page and Home (``api/library.py``), OPDS, MCP and the dialogs that pick an item or
a series. How a text matches and the order of the answer: ``services/search_index.py``. An ISBN typed with or without
hyphens finds its book as well (``isbn.search_clause``).

The index is made of database columns only (no file is read) at the first search and kept in memory. A session event
notes which rows a commit changed (``_after_flush``: an item or its series, only when a searched column changed) and
the next search reads just those again; a bulk or text statement on the two tables makes it compare every row. The
safety net for a write no event sees: the number and the newest id of the items and series on every search, and a
comparison of every row once the index is older than ``TTL`` seconds. Single process, as ``home_cache``.

One request at a time reads the database into the index. The others go on searching what is there meanwhile; they wait
only for rows that are known to have changed, and for the first index of all."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace

from sqlalchemy import ColumnElement, Select, and_, event, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import PASSIVE_NO_INITIALIZE, get_history
from sqlalchemy.sql.elements import TextClause

from ..models import Comic, Library, Series
from . import isbn, number_range
from .search_index import Item, WordIndex

TTL = 300.0
CHUNK = 250  # rows read at a time
FLAG = "item_search_changed"  # Session.info: the rows this session changed, not committed yet
_TABLES = {"comics", "series", "libraries"}
_TEXT_WRITE = re.compile(r"\b(insert|update|delete|replace)\b[^;]*\b(" + "|".join(sorted(_TABLES)) + r")\b", re.IGNORECASE)
_COLUMNS = (Comic.id, Comic.library_id, Comic.series_id, Comic.series_name, Series.name, Series.year, Comic.title,
            Comic.number, Comic.number_value, Comic.number_last, Comic.year, Comic.format, Comic.publisher_name, Comic.creators_json,
            Comic.file_name)
_ITEM_FIELDS = {"library_id", "series_id", "series_name", "title", "number", "number_value", "number_last", "year", "format",
                "publisher_name", "creators_json", "file_name", "missing", "book_id"}
_SERIES_FIELDS = {"name", "year"}
# the kind of a volume is a word people type ("Name omnibus"); its place next to the others of its number
_FORMATS = {"annual": ("annual", 0), "tpb": ("tpb", 1), "manga": ("", 1), "omnibus": ("omnibus", 2),
            "story_arc": ("story arc", 3), "one_shot": ("one shot", 0)}
_LEADING_NUMBER = re.compile(r"\d+(?:\.\d+)?")


@dataclass
class _Changes:
    items: set[int] = field(default_factory=set)
    series: set[int] = field(default_factory=set)
    everything: bool = False

    def __bool__(self) -> bool:
        return self.everything or bool(self.items or self.series)

    def add(self, other: _Changes) -> None:
        self.items |= other.items
        self.series |= other.series
        self.everything |= other.everything


@dataclass(frozen=True)
class Found:
    items: tuple[int, ...] = ()  # comic ids, the best match first
    series: tuple[int, ...] = ()  # series ids, the best match first
    named: frozenset[int] = frozenset()  # of these, the ones whose own name has every word
    similar: bool = False  # nothing is spelled as typed: these resemble it (the caller says so to the user)


class _Kept:
    """The one index of this process."""

    def __init__(self) -> None:
        self.reading = threading.Lock()  # held by the one request that reads the database into the index
        self.lock = threading.RLock()  # held for a moment: to search the index, to change some items of it
        self.index = WordIndex()
        self.changes = _Changes(everything=True)  # still to be read
        self.owed = _Changes()  # being read now
        self.bind = None  # the database it was read from
        self.counted: tuple = ()
        self.read_at = 0.0

    def forget(self) -> None:
        self.note(_Changes(everything=True))

    def note(self, changes: _Changes) -> None:
        with self.lock:
            self.changes.add(changes)

    def _settled(self, bind) -> bool:
        """Everything known to have changed is in the index."""
        with self.lock:
            return self.bind is bind and not self.changes and not self.owed

    def fresh(self, db: Session) -> WordIndex:
        """The index as the database is now. Whoever had to wait for another request takes what that one has read: a
        connection of its own for each of them would use up the pool."""
        bind = db.get_bind()
        first = self.reading.acquire(blocking=False)
        if not first:
            if self._settled(bind):
                return self.index
            self.reading.acquire()
        try:
            if first or not self._settled(bind):
                self._refresh(bind)
            return self.index
        finally:
            self.reading.release()

    def _refresh(self, bind) -> None:
        with self.lock:
            if self.bind is not bind:
                self.index, self.bind, self.changes = WordIndex(), bind, _Changes(everything=True)
            todo, self.changes = self.changes, _Changes()
            self.owed = todo
        try:
            with Session(bind=bind) as own:  # the request's session may hold an older snapshot of the database
                counted = (*own.execute(select(func.count(Comic.id), func.max(Comic.id))).one(),
                           *own.execute(select(func.count(Series.id), func.max(Series.id))).one())
                if todo.everything or time.monotonic() - self.read_at > TTL:
                    self._read(own, None)
                    self.read_at = time.monotonic()
                else:
                    if todo.series:  # the items it has, and those it had (a deleted series)
                        todo.items.update(own.scalars(select(Comic.id).where(id_in(Comic.series_id, todo.series))),
                                          self.index.of_series(todo.series))
                    if todo.items:
                        self._read(own, todo.items)
                    if counted != self.counted:  # written past the events
                        self._read(own, None)
                self.counted = counted
        except BaseException:
            self.note(todo)
            raise
        finally:
            self.owed = _Changes()

    def _read(self, db: Session, ids: set[int] | None) -> None:
        index = self.index
        q = select(*_COLUMNS).outerjoin(Series, Series.id == Comic.series_id).where(
            Comic.missing.is_(False), Comic.book_id.is_(None)).execution_options(yield_per=CHUNK)
        gone = set(index if ids is None else ids)
        for rows in db.execute(q if ids is None else q.where(id_in(Comic.id, ids))).partitions():
            gone.difference_update(row.id for row in rows)
            stamps = ((row, hash(tuple(row))) for row in rows)
            changed = [_item(*row, stamp) for row, stamp in stamps if index.stamp(row.id) != stamp]
            with self.lock:
                for item in changed:
                    index.put(item)
        with self.lock:
            for item_id in gone:
                index.drop(item_id)
        if index.worn:
            self.index = index.tidied()


_kept = _Kept()


def _people(creators_json: str | None) -> tuple[str, ...]:
    try:
        roles = json.loads(creators_json or "{}")
    except ValueError:
        return ()
    names = [n for v in (roles.values() if isinstance(roles, dict) else ()) if isinstance(v, list) for n in v]
    return tuple(dict.fromkeys(n for n in names if isinstance(n, str)))


def _item(item_id, library_id, series_id, series_name, own_name, start, title, number, value, last, year, fmt,
          publisher, creators_json, file_name, stamp) -> Item:
    words, place = _FORMATS.get(fmt, ("", 0))
    leading = _LEADING_NUMBER.search(number or "")
    numbers = {abs(value)} if value is not None else set()
    if leading:  # "4a" is also asked for as 4
        numbers.add(float(leading.group()))
    if last:  # chapters 1 to 10 in one file: each of them finds it
        numbers.update(map(float, number_range.whole_numbers(SimpleNamespace(number_value=value, number_last=last))))
    return Item(
        id=item_id, library_id=library_id, series_id=series_id,
        series=tuple(dict.fromkeys(n for n in (own_name, series_name) if n)), title=title or "",
        people=_people(creators_json), other=tuple(t for t in (publisher, file_name, words) if t),
        numbers=tuple(numbers), year=year, start=start, number=value, place=place, stamp=stamp)


def id_in(column, ids: Iterable[int]) -> ColumnElement[bool]:
    """``column`` is one of these ids (however many: one parameter)."""
    return column.in_(select(func.json_each(json.dumps(list(ids))).table_valued("value").c.value))


def best_first(db: Session, query: Select, column, ids: Sequence[int], offset: int, limit: int) -> list:
    """One page of ``query`` (a select of whole rows, limited to ``ids`` already) in the order of ``ids``, the ids of
    ``column``. The order is made here: a join of the rows with the list of ids makes SQLite read the list again for
    every row."""
    place = {item_id: n for n, item_id in enumerate(ids)}
    kept = sorted(db.scalars(select(query.subquery().c[column.key])), key=place.__getitem__)[offset:offset + limit]
    rows = {getattr(row, column.key): row for row in db.scalars(query.where(id_in(column, kept)))}
    return [rows[i] for i in kept]


def find(db: Session, text: str | None, libraries: Collection[int] | None = None, *, similar: bool = False) -> Found:
    """The items and the series the text finds in these ``libraries`` (default: every library the user sees; never the
    Dump). ``similar``: when nothing is spelled as typed, what resembles it, flagged. The caller still limits the
    ids to what the user may see (its own query)."""
    if not (text or "").strip():
        return Found()
    if libraries is None:
        libraries = set(db.scalars(select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True))))
    exact = isbn.search_clause(text)
    if exact is None and not any(ch.isalnum() for ch in text):
        exact = or_(Comic.series_name.icontains(text.strip(), autoescape=True),  # a title such as "???"
                    Comic.title.icontains(text.strip(), autoescape=True))
    first = [] if exact is None else db.execute(
        select(Comic.id, Comic.series_id).where(and_(exact, Comic.missing.is_(False), Comic.book_id.is_(None),
                                                     Comic.library_id.in_(libraries))).order_by(Comic.id)).all()
    index = _kept.fresh(db)
    with _kept.lock:
        hits = index.search(text, libraries, similar=similar and not first)
    if not first:
        return Found(hits.items, hits.series, hits.named, hits.similar)
    return Found(tuple(dict.fromkeys([*(r.id for r in first), *hits.items])),
                 tuple(dict.fromkeys([*(r.series_id for r in first if r.series_id), *hits.series])), hits.named)


def forget() -> None:
    """Every row is compared again at the next search (a restored backup)."""
    _kept.forget()


# --- what the commits change ----------------------------------------------------------------------------------------

def _changes(session: Session) -> _Changes:
    return session.info.setdefault(FLAG, _Changes())


def _touched(obj, fields: set[str]) -> bool:
    return any(get_history(obj, name, PASSIVE_NO_INITIALIZE).has_changes() for name in fields)


def _after_flush(session: Session, _context) -> None:
    for objects, whole in ((session.new, True), (session.deleted, True), (session.dirty, False)):
        for obj in objects:
            if isinstance(obj, Comic):
                if whole or _touched(obj, _ITEM_FIELDS):
                    _changes(session).items.add(obj.id)
            elif isinstance(obj, Series):
                if whole or _touched(obj, _SERIES_FIELDS):
                    _changes(session).series.add(obj.id)
            elif isinstance(obj, Library) and whole:
                _changes(session).everything = True  # its rows go with it, by the database


def _on_execute(state) -> None:
    statement = state.statement
    if state.is_update or state.is_delete or state.is_insert:
        if getattr(getattr(statement, "table", None), "name", None) in _TABLES:
            _changes(state.session).everything = True
    elif isinstance(statement, TextClause) and _TEXT_WRITE.search(statement.text):
        _changes(state.session).everything = True


def _committed(session: Session) -> None:
    if (changes := session.info.pop(FLAG, None)) is not None:
        _kept.note(changes)


def _rolled_back(session: Session) -> None:
    session.info.pop(FLAG, None)


event.listen(Session, "after_flush", _after_flush)
event.listen(Session, "do_orm_execute", _on_execute)
event.listen(Session, "after_commit", _committed)
event.listen(Session, "after_rollback", _rolled_back)
