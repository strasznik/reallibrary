"""The library's search box: which comics, manga, books and magazines (and which series) a text finds.

Every search asks here: the library page and Home (``api/library.py``), OPDS, MCP and the dialogs that pick an item or
a series. How a text matches and the order of the answer: ``services/search_index.py``. An ISBN typed with or without
hyphens finds its book as well (``isbn.search_clause``).

**The index** is made of database columns only (no file is read) and kept in memory: about a kilobyte an item. A
session event notes which rows a commit changed (``_after_flush``: an item or its series, only when a searched column
changed) and the next search reads just those again. What no event tells (a bulk or text statement on a searched
column, a restored backup) is found by a comparison of every row, which also comes once in ``TTL`` seconds as the safety
net for a write of another program. Single process, as ``home_cache``.

**Nobody waits for it.** A library of up to ``INLINE`` items is read by the search that needs it. A bigger one is read
in a thread of its own, after the start of the app (``warm``) and for every later comparison, in portions with a pause
as long as the work after each: a search meanwhile uses the index as it is, only the rows that commits changed are read
first. While there is no index yet the rows themselves answer (``_plain``). A request gives its database connection back
before it waits for anything here: fifteen of them holding one would stop the whole app."""

from __future__ import annotations

import json
import logging
import re
import string
import threading
import time
from bisect import bisect_right
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Row, Select, and_, event, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import PASSIVE_NO_INITIALIZE, get_history
from sqlalchemy.sql.elements import TextClause

from ..models import Comic, Library, Series
from . import isbn, number_range
from .search_index import Hits, Item, Query, WordIndex, among
from .word_forms import fold

log = logging.getLogger(__name__)

TTL = 3600.0  # seconds; the comparison reads the whole table, a gigabyte in a library of a hundred thousand files
INLINE = 2000  # rows a search reads itself, a fraction of a second
PORTION = 250  # rows the thread reads at a time
ORDERED = 3000  # items ``_plain`` puts in order
WAITING = 30  # searches that wait for their turn there; the app has forty threads for all its requests
FLAG = "item_search_changed"  # Session.info: the rows this session changed, not committed yet
_TABLES = {"comics", "series", "libraries"}
_TEXT_WRITE = re.compile(r"\b(insert|update|delete|replace)\b[^;]*\b(" + "|".join(sorted(_TABLES)) + r")\b", re.IGNORECASE)
_COLUMNS = (Comic.id, Comic.library_id, Comic.series_id, Comic.series_name, Series.name, Series.year, Comic.title,
            Comic.number, Comic.number_value, Comic.number_last, Comic.year, Comic.format, Comic.publisher_name,
            Comic.creators_json, Comic.file_name, Comic.missing, Comic.book_id)
_ITEM_FIELDS = {"library_id", "series_id", "series_name", "title", "number", "number_value", "number_last", "year", "format",
                "publisher_name", "creators_json", "file_name", "missing", "book_id"}
_SERIES_FIELDS = {"name", "year"}
_FIELDS = {"comics": _ITEM_FIELDS, "series": _SERIES_FIELDS, "libraries": set()}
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
    """The index of one database."""

    def __init__(self, bind=None) -> None:
        self.bind = bind
        self.index = WordIndex()
        self.ready = False  # every row was read
        self.forgotten = 0  # how many times it was not any more
        self.read_at = 0.0  # when every row was compared last
        self.changes = _Changes()  # committed, not in the index yet
        self.newer: set[int] = set()  # items a request read since the comparison began its portion
        self.noting = threading.Lock()  # the changes; never held for long, a commit takes it
        self.lock = threading.RLock()  # the index: one search or one portion of rows at a time
        self.reading = threading.Lock()  # one request at a time reads what changed
        self.comparing = threading.Lock()  # one comparison of every row at a time
        self.turn = threading.Condition()  # one search at a time is answered from the rows
        self.waiting: list[object] = []
        self.busy = False
        self.notes = 0  # commits so far
        self.said: tuple | None = None  # the last question and its answer: a page asks for items and for series

    def note(self, changes: _Changes) -> None:
        with self.noting:
            self.changes.add(changes)
            self.notes += 1

    def forget(self) -> None:
        """The database is another one now: nothing the index says counts until every row is compared."""
        with self.noting:
            self.ready, self.changes.everything = False, True
            self.forgotten += 1

    def stale(self) -> bool:
        """Every row has to be compared."""
        return not self.ready or self.changes.everything or self.index.worn or time.monotonic() - self.read_at > TTL

    def fresh(self, size: int | None) -> bool:
        """Makes the index what the database is now; False while there is none. ``size``: how many items the database
        has when the index is stale."""
        if size is not None and size <= INLINE:
            with self.comparing:
                if self.stale():
                    self._compare()
        elif size is not None:
            self.start()
        if not self.ready:
            return False
        if self.changes or self.reading.locked():  # another request of the same page may be reading them
            with self.reading:
                self._catch_up()
        return True

    def start(self) -> None:
        """Compares every row in the background, unless that is being done."""
        if not self.comparing.acquire(blocking=False):
            return

        def run() -> None:
            try:
                self._compare(gently=True)
            except Exception:  # noqa: BLE001 - the next search tries again
                log.exception("Reading the library into the search index failed")
            finally:
                self.comparing.release()

        threading.Thread(target=run, name="search-index", daemon=True).start()

    def from_rows(self, text: str, libraries: Collection[int]) -> Hits | None:
        """The answer while there is no index; None when there is one by now. One search at a time, the last one asked
        first: of the texts a page sends while somebody types only the last one is still looked at."""
        me = object()
        with self.turn:
            self.waiting.append(me)
            if len(self.waiting) > WAITING:
                self.waiting.pop(0)
                self.turn.notify_all()
            self.turn.wait_for(lambda: me not in self.waiting or (not self.busy and self.waiting[-1] is me))
            if me not in self.waiting:
                raise HTTPException(503, "The library is being read for the search. Try again in a moment.",
                                    headers={"Retry-After": "5"})
            self.waiting.pop()
            self.busy = True
        try:
            if self.ready:
                return None
            question = (text, frozenset(libraries), self.notes)
            if self.said is None or self.said[0] != question:
                with Session(bind=self.bind) as db:
                    self.said = (question, _plain(db, text, libraries))
            return self.said[1]
        finally:
            with self.turn:
                self.busy = False
                self.turn.notify_all()

    def _catch_up(self) -> None:
        """Reads the rows that commits changed."""
        with self.noting:
            todo, self.changes = self.changes, _Changes(everything=self.changes.everything)
        if not todo.items and not todo.series:
            return
        try:
            with Session(bind=self.bind) as db:
                ids = todo.items.union(db.scalars(select(Comic.id).where(id_in(Comic.series_id, todo.series))))
                with self.lock:  # the items of a series that is gone
                    ids.update(self.index.of_series(todo.series))
                if len(ids) <= INLINE:
                    self._take(_rows(db, id_in(Comic.id, ids)), ids)
                    return
        except BaseException:
            self.note(todo)
            raise
        self.note(_Changes(everything=True))
        self.start()

    def _compare(self, gently: bool = False) -> None:
        """Reads every row, in portions by id (each on its own: nothing keeps the database's log from being tidied).
        Called with ``comparing`` held."""
        with self.noting:
            self.changes.everything = False
            forgotten = self.forgotten
        try:
            with self.lock:
                known = sorted(self.index)
            last, at = 0, 0
            while last is not None:
                began = time.monotonic()
                with self.lock:
                    self.newer = set()
                with Session(bind=self.bind) as db:
                    rows = _rows(db, Comic.id > last, PORTION)
                last = rows[-1].id if len(rows) == PORTION else None
                until = len(known) if last is None else bisect_right(known, last)
                self._take(rows, known[at:until], self.newer)
                at = until
                if gently:
                    time.sleep(min(1.0, time.monotonic() - began))
        except BaseException:
            self.note(_Changes(everything=True))
            raise
        if self.index.worn:
            with self.reading:
                self.index = self.index.tidied()
        with self.noting:
            self.read_at, self.said = time.monotonic(), None
            self.ready = self.forgotten == forgotten

    def _take(self, rows: Sequence[Row], asked: Collection[int], newer: set[int] | None = None) -> None:
        """Puts the rows into the index and takes out what was asked for and is no item (any more). ``newer`` (the
        comparison): these were read by a request after the rows."""
        items = {row.id: (row, hash(tuple(row))) for row in rows if not row.missing and row.book_id is None}
        with self.lock:
            changed = [(row, stamp) for item_id, (row, stamp) in items.items() if self.index.stamp(item_id) != stamp]
        changed = [_item(row, stamp) for row, stamp in changed]
        with self.lock:
            for item in changed:
                if not newer or item.id not in newer:
                    self.index.put(item)
            for item_id in asked:
                if item_id not in items and (not newer or item_id not in newer):
                    self.index.drop(item_id)
            if newer is None:
                self.newer.update(asked)


_kept = _Kept()


def _of(db: Session) -> _Kept:
    """The index of the session's database."""
    global _kept
    bind = db.get_bind().engine
    if _kept.bind is not bind:
        _kept = _Kept(bind)
    return _kept


def _size(db: Session) -> int:
    return db.scalar(select(func.count(Comic.id))) or 0


def warm() -> None:
    """After the start of the app: a library too big for the first search to read is read in the background."""
    from ..db import session_scope

    with session_scope() as db:
        kept = _of(db)
        if _size(db) > INLINE:
            kept.start()


def _give_back(db: Session) -> None:
    """The request's connection goes back to the pool; the session takes one again when it needs it. Not when the
    session wrote something that is not committed."""
    if not db.in_transaction() or db.new or db.dirty or db.deleted \
            or db.connection().connection.driver_connection.in_transaction:
        return
    db.commit()


def _rows(db: Session, where: ColumnElement[bool], most: int | None = None) -> Sequence[Row]:
    return db.execute(select(*_COLUMNS).outerjoin(Series, Series.id == Comic.series_id).where(where)
                      .order_by(Comic.id).limit(most)).all()


def _people(creators_json: str | None) -> tuple[str, ...]:
    try:
        roles = json.loads(creators_json or "{}")
    except ValueError:
        return ()
    names = [n for v in (roles.values() if isinstance(roles, dict) else ()) if isinstance(v, list) for n in v]
    return tuple(dict.fromkeys(n for n in names if isinstance(n, str)))


def _item(row: Sequence, stamp: int = 0) -> Item:
    (item_id, library_id, series_id, series_name, own_name, start, title, number, value, last, year, fmt, publisher,
     creators_json, file_name, _missing, _book) = row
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


_ROLES = re.compile(r'"[^"]*"\s*:')  # the names of the roles in Comic.creators_json
# what stands between words typed as one ("Spider-Man"); not the "/" between two fields
_SIGNS = (string.punctuation.replace("/", "") + " ").encode()


def _line(series_id, series_name, own_name, start, title, number, _value, _last, year, _format, publisher,
          creators_json, file_name, _missing, _book) -> str:
    """The texts of a row, the names of its series before the "//"."""
    people = creators_json or ""
    people = "/".join(_people(people)) if "\\u" in people else _ROLES.sub("", people)
    line = (f"{own_name or ''}/{series_name or ''}//{title or ''}/{people}/{publisher or ''}/{file_name}/{number or ''}"
            f"/{year or ''}/{start or ''}").replace("\n", " ").replace("’", "")
    return line if line.isascii() else fold(line)


def _plain(db: Session, text: str, libraries: Collection[int]) -> Hits:
    """The answer while there is no index, from the rows themselves: the items that have every word as it is typed, put
    in order by the rules of the index (of a very common word the first ``ORDERED``, those that begin with it before
    the others). What it does not find: other endings of a word, similar items."""
    q = Query.of(text)
    words = [w.replace(".", "") for w in q.loose() or q.words]
    if not words:
        return Hits()
    rows = db.execute(select(*_COLUMNS).outerjoin(Series, Series.id == Comic.series_id).where(
        Comic.missing.is_(False), Comic.book_id.is_(None), Comic.library_id.in_(libraries))
        .execution_options(yield_per=1000))
    best, more, more_series = [], [], []  # what is put in order; the ids of the rest
    for portion in rows.partitions():
        # one line for each row; what is done to every letter is done to all the lines at once
        lines = "\n".join([_line(*row[2:]) for row in portion]).casefold().encode().translate(None, _SIGNS).decode()
        for row, line in zip(portion, lines.split("\n")):
            if not all([w in line for w in words]):
                continue
            if len(best) < ORDERED or (len(best) < 2 * ORDERED and line.startswith(q.typed)):
                best.append(_item(row))
                continue
            more.append(row.id)
            if row.series_id and all([w in line[:line.index("//")] for w in words]):
                more_series.append(row.series_id)
    hits = among(best, text)
    return Hits((*hits.items, *more), tuple(dict.fromkeys((*hits.series, *more_series))), hits.named)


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
    kept = _of(db)
    size = _size(db) if kept.stale() else None
    _give_back(db)
    hits = None if kept.fresh(size) else kept.from_rows(text, libraries)
    if hits is None:
        with kept.lock:
            hits = kept.index.search(text, libraries, similar=similar and not first)
    if not first:
        return Found(hits.items, hits.series, hits.named, hits.similar)
    return Found(tuple(dict.fromkeys([*(r.id for r in first), *hits.items])),
                 tuple(dict.fromkeys([*(r.series_id for r in first if r.series_id), *hits.series])), hits.named)


def forget() -> None:
    """The database was replaced (a restored backup)."""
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
        table = getattr(getattr(statement, "table", None), "name", None)
        if table not in _TABLES:
            return
        written = {getattr(c, "key", c) for c in getattr(statement, "_values", None) or ()} if state.is_update else set()
        if not written or written & _FIELDS[table]:  # the columns it sets are known, and a search reads none of them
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
