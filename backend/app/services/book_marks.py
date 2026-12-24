"""What belongs to a book, whichever of its files is the main one.

A book is several files (services/book_files.py); the row of its main file IS the book: lists, statuses and links name
that row. The main file changes in many ways: a better format arrives, an EPUB copy is made of a PDF, the main file goes
to the trash or is missing and another format takes its place, it comes back, the user makes another file the main one,
a book is linked to another book as one of its formats, by hand or by the corrections review. In all of them the same
two things happen: ``move`` takes along what hangs on the row, ``hand_over`` the book's facts.

What names a comic row, and whose it is:

========================================================  ==========  =================================================
the picked reading status, own shelves, the queue,        the book    where the book has one of its own already, that one
favourites, highlights                                                stays: the earlier date, the better queue place
audiobook and video links (refused ones too), the         the book    a decision wins over a suggestion, the book's own
version a user reads, tag suggestions, waiting proposals              decision over the other row's
"finished" and how far (``ReadProgress``)                 both        the place stays with its file; the book is finished
                                                                      when a file of it is, and as far as the furthest
the cover of a series, the place of the own notes         the book
"no duplicates" of the duplicates page                    the book    its group names the new row
refused corrections of the item's values                  the book    those of a link (``FILE_KINDS``) stay with the
                                                                      file; so does the log of applied ones
title, authors, cycle and number, dates, publisher,       the book    ``hand_over``
description, language, ISBN, edition, type, tags, locks
reading days, a device's documents and places             the file    it was read, or lies on the device, as that file
hashes, contents, page previews, quality, own cover page  the file
names a file had (``BookRename``, ``FileRename``), its    the file    history of one row
trash and Dump items, AI costs
links to authors (``BookAuthor``)                         derived     made again from the authors of the main row
reading plans, run checks                                 neither     comics and manga only
========================================================  ==========  =================================================

An attachment is no form of the book: a file linked as one keeps its marks to itself, unlinking shows them again.

Everything here is database only and commits nothing. ``move`` and ``hand_over`` return what is needed to take them back
(``Comic.book_undo_json``): ``put_back`` (the file is unlinked again) and ``give_back`` (the book's file returns) leave
alone what was changed since.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from ..models import (
    LIST_COMIC,
    ROLE_FORMAT,
    AudioLink,
    BookVersionChoice,
    Comic,
    Correction,
    DuplicateGroup,
    DuplicateMember,
    Favorite,
    Highlight,
    OwnPlace,
    Proposal,
    QueueItem,
    ReadingStatus,
    ReadProgress,
    Series,
    ShelfItem,
    Tag,
    TagSuggestion,
    VideoLink,
    comic_tags,
)
from .library import lock, locked_fields, mark_unsure, unsure_fields

log = logging.getLogger(__name__)


# --- marks: rows of other tables that name the book -----------------------------------------------------------------

def _earlier(mine, theirs, name: str) -> None:
    """The book's own mark stays, since the earlier of the two dates."""
    a, b = getattr(mine, name), getattr(theirs, name)
    if b is not None and (a is None or b < a):
        setattr(mine, name, b)


def _decided(mine, theirs) -> None:
    """Two answers about one pair: the book's own, unless it is only a suggestion and the other a decision."""
    if mine.status == "suggested" and theirs.status != "suggested":
        for name in ("status", "source", "confidence", "note", "decided_at"):
            setattr(mine, name, getattr(theirs, name))


def _queue_place(mine, theirs) -> None:
    mine.position = min(mine.position, theirs.position)
    _earlier(mine, theirs, "added_at")


def _same_note(mine, theirs) -> None:
    if not mine.note and theirs.note:
        mine.note = theirs.note


@dataclass(frozen=True)
class _Marks:
    """The marks of one table: ``key`` = what a book has only one of (user, shelf, audiobook, ...); ``column`` names the
    book; ``only`` = further conditions; ``merge(mine, theirs)`` when the book has that one already."""

    model: type
    key: tuple[str, ...]
    column: str = "comic_id"
    only: tuple = ()
    merge: Callable = lambda mine, theirs: None

    def rows(self, db: Session, comic_id: int) -> dict[tuple, object]:
        """The marks on a row; a mark counts once (the newest, where a table lets two of a kind be)."""
        found = db.scalars(select(self.model).where(getattr(self.model, self.column) == comic_id, *self.only))
        return {tuple(getattr(row, name) for name in self.key): row for row in found}


_MARKS = {
    "status": _Marks(ReadingStatus, ("user_id",)),
    "shelf": _Marks(ShelfItem, ("shelf_id",), merge=lambda mine, theirs: _earlier(mine, theirs, "added_at")),
    "queue": _Marks(QueueItem, ("user_id",), only=(QueueItem.kind == LIST_COMIC,), merge=_queue_place),
    "favorite": _Marks(Favorite, ("user_id",), only=(Favorite.kind == LIST_COMIC,),
                       merge=lambda mine, theirs: _earlier(mine, theirs, "added_at")),
    "audiobook": _Marks(AudioLink, ("audiobook_id",), "book_id", merge=_decided),
    "video": _Marks(VideoLink, ("course_id",), "book_id", merge=_decided),
    "version": _Marks(BookVersionChoice, ("user_id", "family"), "book_id"),
    "tag": _Marks(TagSuggestion, ("tag_key",)),
    "proposal": _Marks(Proposal, ("kind", "source"), only=(Proposal.status == "pending",)),
}


def _dump(row, but: str) -> dict:
    """The row's values as JSON, without its id and the book it names."""
    values = {c.key: getattr(row, c.key) for c in row.__mapper__.column_attrs if c.key not in ("id", but)}
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in values.items()}


def _made(model: type, values: dict, **more):
    dates = {c.key for c in model.__mapper__.column_attrs if c.columns[0].type.python_type is datetime}
    return model(**{k: datetime.fromisoformat(v) if v and k in dates else v for k, v in values.items()}, **more)


def move(db: Session, old: Comic, new: Comic) -> dict:
    """What hangs on the row ``old`` as a book hangs on ``new`` from now on. {} when nothing did."""
    if old.id is None or old.id == new.id:
        return {}
    db.flush()
    if new.id is None:  # a row not written yet
        return {}
    kept: dict = {}
    for name, marks in _MARKS.items():
        rows = marks.rows(db, old.id)
        if not rows:
            continue
        have = marks.rows(db, new.id)
        for key, row in rows.items():
            mine = have.get(key)
            kept.setdefault("marks", []).append([name, _dump(row, marks.column), mine is not None])
            if mine is None:
                setattr(row, marks.column, new.id)
            else:
                marks.merge(mine, row)
                db.delete(row)
        db.flush()
    kept |= {k: v for k, v in (("notes", _move_highlights(db, old.id, new.id)),
                               ("reading", _carry_reading(db, old, new)),
                               ("covers", _move_covers(db, old.id, new.id)),
                               ("own_place", _move_own_place(db, old.id, new.id))) if v}
    _follow_groups(db, old.id, new.id)
    if refused := _move_refused(db, old.id, new.id):
        kept["refused"] = refused
    if kept:
        db.flush()
        log.info("Book %s: its marks go to its file %s (%s)", old.id, new.id, ", ".join(sorted(kept)))
    return kept


def put_back(db: Session, kept: dict, old: Comic, new: Comic) -> None:
    """The undo of a ``move``: the marks ``old`` had go back to it, but for those the book lost or changed since."""
    if not kept:
        return
    db.flush()
    for name, values, merged in kept.get("marks", []):
        marks = _MARKS.get(name)
        if marks is None:
            continue
        key = tuple(values[k] for k in marks.key)
        row = marks.rows(db, new.id).get(key)
        if row is None or marks.rows(db, old.id).get(key) is not None:
            continue
        if merged:
            db.add(_made(marks.model, values, **{marks.column: old.id}))
        elif _dump(row, marks.column) == values:
            setattr(row, marks.column, old.id)
        db.flush()
    ids = kept.get("notes", [])
    for note in db.scalars(select(Highlight).where(Highlight.id.in_(ids), Highlight.comic_id == new.id)).all():
        _renamed(db, note, old.id)
    put_back_places(db, kept, new)
    db.execute(update(Series).where(Series.id.in_(kept.get("covers", [])), Series.cover_comic_id == new.id)
               .values(cover_comic_id=old.id))
    db.execute(update(Correction).where(Correction.id.in_(kept.get("refused", [])), Correction.entity_id == new.id)
               .values(entity_id=old.id))
    if kept.get("own_place") == "rekeyed":
        _move_own_place(db, new.id, old.id)
    db.flush()


def put_back_places(db: Session, kept: dict, new: Comic) -> None:
    """Of a ``move`` only what the reading of ``old`` wrote into the place of ``new``, where nobody read on since."""
    for user_id, before, given in kept.get("reading", []):
        row = db.get(ReadProgress, (user_id, new.id))
        if row is None or _dump(row, "comic_id") != given:
            continue
        db.delete(row)
        db.flush()
        if before is not None:
            db.add(_made(ReadProgress, before, comic_id=new.id))
    db.flush()


# --- the marks that need more than another id ------------------------------------------------------------------------

def _move_highlights(db: Session, old_id: int, new_id: int) -> list[int]:
    """The ids of those moved. A highlight the book has already goes, its note stays."""
    notes = list(db.scalars(select(Highlight).where(Highlight.comic_id == old_id).order_by(Highlight.id)))
    return [note.id for note in notes if _renamed(db, note, new_id)]


def _renamed(db: Session, note: Highlight, book_id: int) -> bool:
    """The highlight belongs to another row: its fingerprint names it. False: that row had the same one."""
    from .highlights import fingerprint, signed_by_reader

    if signed_by_reader(note):
        note.comic_id = book_id
        db.flush()
        return True
    fp = fingerprint(book_id, note.book_title, note)
    twin = db.scalar(select(Highlight).where(Highlight.user_id == note.user_id, Highlight.fingerprint == fp,
                                             Highlight.id != note.id))
    if twin is not None:
        _same_note(twin, note)
        db.delete(note)
    else:
        note.comic_id, note.fingerprint = book_id, fp
    db.flush()
    return twin is None


def _carry_reading(db: Session, old: Comic, new: Comic) -> list:
    """The users' places stay with the file; the new main file is finished when the old one was (since the earlier
    day), and as far as it when that is further. Returns [user, the row before, the row now] of what it wrote."""
    from .reading_log import part_read, place_at

    written = []
    for theirs in list(db.scalars(select(ReadProgress).where(ReadProgress.comic_id == old.id))):
        mine = db.get(ReadProgress, (theirs.user_id, new.id))
        before = _dump(mine, "comic_id") if mine is not None else None
        far = part_read(old, theirs)
        if theirs.completed:
            since = theirs.completed_at or theirs.updated_at
            if mine is None:
                mine = ReadProgress(user_id=theirs.user_id, comic_id=new.id, page=0, updated_at=theirs.updated_at)
                db.add(mine)
            if not mine.completed or (mine.completed_at and since and since < mine.completed_at):
                mine.completed_at = since
            mine.completed = True
        elif far and far > (mine is not None and part_read(new, mine) or 0) and not (mine and mine.completed):
            if mine is None:
                mine = ReadProgress(user_id=theirs.user_id, comic_id=new.id, completed=False)
                db.add(mine)
            mine.percentage, mine.page, mine.location = far, place_at(new, far), None
            mine.updated_at = max(theirs.updated_at, mine.updated_at or theirs.updated_at)
        else:
            continue
        db.flush()
        now = _dump(mine, "comic_id")
        if now != before:
            written.append([theirs.user_id, before, now])
    return written


def _move_covers(db: Session, old_id: int, new_id: int) -> list[int]:
    ids = list(db.scalars(select(Series.id).where(Series.cover_comic_id == old_id)))
    if ids:
        db.execute(update(Series).where(Series.id.in_(ids)).values(cover_comic_id=new_id))
    return ids


def _move_own_place(db: Session, old_id: int, new_id: int) -> str | None:
    from .own_files import KIND_ITEM, rehome

    return rehome(db, KIND_ITEM, old_id, new_id)


def _follow_groups(db: Session, old_id: int, new_id: int) -> None:
    """"No duplicates" said of the book is said of its new row: the group is signed for that one (duplicates.detect
    looks for the signature)."""
    from .duplicates import _signature

    for group in db.scalars(select(DuplicateGroup).join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
                            .where(DuplicateMember.comic_id == old_id, DuplicateGroup.status == "ignored")).all():
        ids = [m.comic_id for m in group.members]
        if new_id in ids:
            continue  # the two are one book now: no question any more
        signed = _signature(group.reason, [new_id if i == old_id else i for i in ids])
        if db.scalar(select(DuplicateGroup.id).where(DuplicateGroup.signature == signed)) is not None:
            continue
        db.execute(update(DuplicateMember).where(DuplicateMember.group_id == group.id,
                                                 DuplicateMember.comic_id == old_id).values(comic_id=new_id))
        group.signature = signed
        db.flush()
        db.expire(group, ["members"])


FILE_KINDS = ("book_apart", "book_together")  # corrections of what the file is part of (book_link_corrections)


def _move_refused(db: Session, old_id: int, new_id: int) -> list[int]:
    """What the user refused for the book is not proposed for its new row."""
    ids = list(db.scalars(select(Correction.id).where(
        Correction.entity == "comic", Correction.entity_id == old_id, Correction.refused.is_(True),
        Correction.kind.not_in(FILE_KINDS))))
    if ids:
        db.execute(update(Correction).where(Correction.id.in_(ids)).values(entity_id=new_id))
    return ids


# --- facts: what the main row says about the book ---------------------------------------------------------------------

@dataclass(frozen=True)
class _Fact:
    """Columns that say one thing together, and the names the user's lock of them goes by. ``quiet``: a new file cannot
    be told from one that says nothing (every row has a reading direction), only a lock makes it the book's."""

    locks: tuple[str, ...]
    columns: tuple[str, ...]
    quiet: bool = False


CYCLE = _Fact(("series_name", "number", "volume"),
              ("series_name", "number", "number_value", "number_kind", "number_last", "volume"))
ASKED = _Fact((), ("meta_status", "meta_source", "web_sources_json"))  # what the AI and the catalogues answered
FACTS = (
    _Fact(("title",), ("title",)),
    _Fact(("creators",), ("creators_json",)),
    CYCLE,
    _Fact(("year", "month"), ("year", "month")),
    _Fact(("publisher_name",), ("publisher_name",)),
    _Fact(("summary",), ("summary",)),
    _Fact(("language",), ("language", "language_source")),
    _Fact(("isbn",), ("isbn", "isbn_source", "isbn_alternates", "isbn_lookup", "isbn_meta_json", "print_pages")),
    _Fact(("issn",), ("issn",)),
    _Fact(("edition",), ("edition",)),
    _Fact(("book_type",), ("book_type",)),
    _Fact(("special",), ("special",)),
    _Fact(("format",), ("format",), quiet=True),
    _Fact(("reading_direction",), ("reading_direction",), quiet=True),
    ASKED,
)
COLUMNS = tuple(name for fact in FACTS for name in fact.columns)
TAG_LOCKS = {"tags": None, "default_tags": "tag", "genres": "genre"}  # lock -> the kind of tags it holds (None: all)
FACT_LOCKS = frozenset(name for fact in FACTS for name in fact.locks) | set(TAG_LOCKS)
NOT_ASKED = ("pending", "error", "ai_wait", "skipped", None)


def _says(comic: Comic, fact: _Fact) -> bool:
    """The row has something to say about it."""
    if fact is CYCLE:
        from .book_cycles import has_cycle

        return has_cycle(comic) or bool(comic.number) or comic.volume is not None
    if fact is ASKED:
        return comic.meta_status not in NOT_ASKED
    value = getattr(comic, fact.columns[0])
    if fact.columns[0] == "creators_json":
        from .book_authors import book_names

        return bool(book_names(comic))
    return bool(value)


def _takes(old: Comic, new: Comic, fact: _Fact, *, whole: bool) -> bool:
    """The book keeps what ``old`` says about this."""
    if locked_fields(old) & set(fact.locks):
        return True
    if fact.quiet or not _says(old, fact):
        return whole and fact is CYCLE  # a book without a cycle stands under its own title
    return whole or not _says(new, fact) or bool(_guessed(new, fact) - unsure_fields(old))


def _guessed(comic: Comic, fact: _Fact) -> set[str]:
    """The fact is only a guess of the file's name."""
    return unsure_fields(comic) & set(fact.locks)


def hand_over(db: Session, old: Comic, new: Comic, *, whole: bool = False) -> dict:
    """``new`` becomes the book's own row in place of ``old``: the book's facts go along, in the row and in its tags.

    What the user locked always does. Of the rest a file says for itself what it can (a new file with better metadata, a
    file the user makes the main one); the book keeps what the new one has nothing to say about, or only a guess of its
    name. ``whole``: ``new`` stands in for a file that is gone, or is a copy of it: everything ``old`` says stays.

    Returns what ``new`` said itself and says now, for ``give_back``."""
    db.flush()
    own = {name: getattr(new, name) for name in COLUMNS}
    own_locks, own_tags = locked_fields(new), _tags(db, new.id)
    held = locked_fields(old)
    taken = [fact for fact in FACTS if _takes(old, new, fact, whole=whole)]
    if CYCLE not in taken and not _says(new, CYCLE) and any(fact.columns == ("title",) for fact in taken):
        taken.append(CYCLE)  # the series of a book without a cycle is its title
    guesses = unsure_fields(new) - {name for fact in taken for name in fact.locks}
    guesses |= {name for fact in taken for name in fact.locks} & unsure_fields(old)
    for fact in taken:
        _write(new, {name: getattr(old, name) for name in fact.columns})
    mark_unsure(new, guesses)
    if locks := held & {name for fact in taken for name in fact.locks}:
        lock(new, *sorted(locks))
    new.book_classified = bool(new.book_classified or old.book_classified)  # the AI was asked about the book
    _hand_over_tags(db, old, new, whole=whole)
    db.flush()
    return {"own": {k: v for k, v in own.items() if v != getattr(new, k)}, "given": {k: getattr(new, k) for k in COLUMNS},
            "locks": [sorted(own_locks), sorted(locked_fields(new))],
            "tags": [own_tags, _tags(db, new.id)], "cycle": CYCLE in taken}


def _write(comic: Comic, values: dict) -> None:
    for name in COLUMNS:  # in their order: a number set clears the range's end (models), which follows it
        if name in values and getattr(comic, name) != values[name]:
            setattr(comic, name, values[name])


def _tags(db: Session, comic_id: int) -> list[list]:
    return [[tag_id, source] for tag_id, source in db.execute(
        select(comic_tags.c.tag_id, comic_tags.c.source).where(comic_tags.c.comic_id == comic_id)
        .order_by(comic_tags.c.tag_id))]


def _set_tags(db: Session, comic: Comic, tags: list[list]) -> None:
    db.flush()
    alive = set(db.scalars(select(Tag.id).where(Tag.id.in_([t for t, _ in tags]))))
    db.execute(delete(comic_tags).where(comic_tags.c.comic_id == comic.id))
    if rows := [{"comic_id": comic.id, "tag_id": t, "source": s} for t, s in tags if t in alive]:
        db.execute(insert(comic_tags), rows)
    db.expire(comic, ["tags"])


def _hand_over_tags(db: Session, old: Comic, new: Comic, *, whole: bool) -> None:
    """Kind by kind: the tags the user reviewed are the book's; else as ``hand_over`` (the user's own tags of the old row
    always come along)."""
    held = locked_fields(old) & set(TAG_LOCKS)
    before = _tags(db, new.id)
    theirs = _tags(db, old.id)
    if not theirs and not held:
        return
    kinds = dict(db.execute(select(Tag.id, Tag.kind).where(Tag.id.in_([t for t, _ in (*before, *theirs)]))).all())
    after = []
    for kind in sorted(set(kinds.values())):
        mine = [t for t in before if kinds.get(t[0]) == kind]
        others = [t for t in theirs if kinds.get(t[0]) == kind]
        if any(TAG_LOCKS[name] in (None, kind) for name in held) or not mine or whole and others:
            after += others
        else:
            have = {tag_id for tag_id, _ in mine}
            after += mine + [t for t in others if kind == "tag" and t[1] == "manual" and t[0] not in have]
    if sorted(after) != sorted(before):
        _set_tags(db, new, after)
    if held:
        lock(new, *sorted(held))


def let_go(comic: Comic) -> None:
    """A file that is no longer the book: what the user locked there is locked on the book now (``hand_over``)."""
    if held := locked_fields(comic) & FACT_LOCKS:
        comic.locked_fields_json = json.dumps(sorted(locked_fields(comic) - held))


def give_back(db: Session, heir: Comic, kept: dict) -> dict:
    """``heir`` stops being the book it stood in for (``kept``: what ``hand_over`` returned): what it said itself is
    back, but for what was read or written there anew. Returns what was changed on the book since, for ``receive``."""
    db.flush()
    given, own = kept["given"], kept["own"]
    before, after = (set(names) for names in kept["locks"])
    now = locked_fields(heir)
    user = (now - after) & FACT_LOCKS  # what the user locked meanwhile
    since = {"values": {}, "unlocked": sorted((after - now) & FACT_LOCKS), "tags": None,
             "guesses": sorted(unsure_fields(heir))}
    back = {}
    for fact in FACTS:
        values = {name: getattr(heir, name) for name in fact.columns}
        if values != {name: given.get(name) for name in fact.columns}:
            since["values"] |= values
            user |= now & set(fact.locks)
            if not now & set(fact.locks):
                continue  # not the user's: its file or a catalogue said something new
        back |= {name: own[name] for name in fact.columns if name in own}
    tags = _tags(db, heir.id)
    if tags != kept["tags"][1]:
        since["tags"] = tags
    if tags != kept["tags"][0]:
        _set_tags(db, heir, kept["tags"][0])
    _write(heir, back)
    heir.locked_fields_json = json.dumps(sorted(before | (now - after - FACT_LOCKS)))
    db.flush()
    return since | {"locks": sorted(user)}


def receive(db: Session, comic: Comic, since: dict) -> None:
    """What the user changed on the book while ``comic`` was away, and what was found that it does not say itself."""
    values, locks, unlocked = since["values"], set(since["locks"]), set(since["unlocked"])
    for fact in FACTS:
        news = {name: values[name] for name in fact.columns if name in values}
        if news and ((locks | unlocked) & set(fact.locks) or not fact.quiet and (
                not _says(comic, fact) or _guessed(comic, fact) - set(since["guesses"]))):
            _write(comic, news)
    if since["tags"] is not None:
        _set_tags(db, comic, since["tags"])
    if locks:
        lock(comic, *sorted(locks))
    if unlocked & locked_fields(comic):
        comic.locked_fields_json = json.dumps(sorted(locked_fields(comic) - unlocked))
    db.flush()


# --- libraries of older versions --------------------------------------------------------------------------------------

def gather(db: Session) -> int:
    """In older versions the marks of a book stayed on the file that was its main one when they were made, where nothing
    shows them: they go to the book now, with the reading of its other formats (``move``: what the book has itself
    stays). What the user corrected on such a file is proposed by the corrections review (``book_side_corrections``).
    Idempotent. Returns how many files had marks."""
    from .own_files import KIND_ITEM

    parts = select(Comic.id).where(Comic.book_id.is_not(None), Comic.file_role == ROLE_FORMAT)
    named = {getattr(marks.model, marks.column) for marks in _MARKS.values()} | {
        Highlight.comic_id, Series.cover_comic_id, ReadProgress.comic_id}
    ids: set[int] = set()
    for column in named:
        ids |= set(db.scalars(select(column).where(column.in_(parts)).distinct()))
    ids |= set(db.scalars(select(OwnPlace.entity_id).where(OwnPlace.kind == KIND_ITEM, OwnPlace.entity_id.in_(parts))))
    moved = 0
    for comic_id in sorted(ids):
        comic = db.get(Comic, comic_id)
        book = db.get(Comic, comic.book_id)
        if book is not None and move(db, comic, book):
            moved += 1
    if moved:
        log.info("Books: marks of %d files went to the books these files are part of", moved)
    return moved
