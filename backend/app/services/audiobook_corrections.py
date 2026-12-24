"""Corrections of stored audiobook values (services/corrections.py), for audiobooks read by older rules.

* ``audiobook_letters``: names, track and chapter titles written in one code page and read as another ("Rozdzia³"),
  repaired together per audiobook (``code_pages.repair``: the texts of one book are evidence for each other);
* ``audiobook_names``: a title that still carries a note of the files ("(Unabridged)", "[MP3 128]", "read by ..."), an
  author that names nobody ("Unknown Artist");
* ``audiobook_notes``: a "description" that is only a note ("Czyta: ...", a ripper's signature, a web address); a
  reader it names becomes the narrator;
* ``audiobook_series``: a library audiobook without a series that its linked book or its title places in one; never
  ticked by itself (the parts of one novel are written like the volumes of a series).

Everything comes from the database. What only the files can tell (the order of the tracks by their tags, an author the
tags name) follows when the audiobook is read again.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..models import Audiobook, AudioLink, Comic, utcnow
from . import audio_names, audiobook_links, audiobook_series, audiobooks, book_cycles, code_pages, corrections

LETTERS = "Letters of another code page, read wrongly"
TITLE_NOTE = "The title carries a note about the files or the reader"
NOBODY = "The author names nobody"
READER_NOTE = "The description only says who reads"
SHORT_NOTE = "The description is only a note or a web address"
FROM_BOOK = "The linked book is in this series"
FROM_TITLE = "The title names a series and a volume"

_TEXTS = ("title", "author", "narrator", "description", "series")


def _audiobooks(db: Session, *options) -> Iterable[Audiobook]:
    return db.scalars(select(Audiobook).where(Audiobook.missing.is_(False), Audiobook.trashed.is_(False))
                      .options(joinedload(Audiobook.library), *options).order_by(Audiobook.title, Audiobook.id))


def _fix(a: Audiobook, new: dict, reason: str, sure: bool = True) -> corrections.Fix:
    """A correction of columns; one the user locked is never ticked by itself."""
    return corrections.Fix("audiobook", a.id, a.title, {k: getattr(a, k) for k in new}, new, reason,
                           sure and not set(new) & audiobooks.locked(a))


# --- letters --------------------------------------------------------------------------------------------------------

def _chapters(a: Audiobook) -> list[dict]:
    try:
        rows = json.loads(a.chapters_json or "[]")
    except ValueError:
        return []
    return rows if isinstance(rows, list) else []


def _own_chapters(a: Audiobook, chapters: list[dict]) -> dict[str, str]:
    """The titles of the chapters by their number, without those that repeat their track's title."""
    tracks = {t.idx: t.title for t in a.tracks}
    return {str(i): c.get("title") or "" for i, c in enumerate(chapters, 1) if c.get("title") != tracks.get(c.get("track"))}


def _letters(db: Session) -> Iterator[corrections.Fix]:
    for a in _audiobooks(db, selectinload(Audiobook.tracks)):
        names = {f: v for f in _TEXTS if (v := getattr(a, f))}
        tracks = {str(t.idx + 1): t.title for t in a.tracks}
        chapters = _own_chapters(a, _chapters(a))
        texts = [*names.values(), *tracks.values(), *chapters.values()]
        good = iter(code_pages.repair(texts))
        better = [{k: g for k, v in group.items() if (g := next(good)) != v} for group in (names, tracks, chapters)]
        if better[0]:
            yield _fix(a, better[0], LETTERS)
        new = {field: titles for field, titles in (("tracks", better[1]), ("chapters", better[2])) if titles}
        if new:
            stored = {"tracks": tracks, "chapters": chapters}
            yield corrections.Fix("audiobook", a.id, a.title,
                                  {field: {n: stored[field][n] for n in titles} for field, titles in new.items()}, new,
                                  LETTERS)


def _current(db: Session, fix: corrections.Fix) -> dict:
    a = db.get(Audiobook, fix.entity_id)
    stored = {"tracks": {str(t.idx + 1): t.title for t in a.tracks},
              "chapters": {str(i): c.get("title") for i, c in enumerate(_chapters(a), 1)}}
    return {field: {n: stored[field].get(n) for n in value} if field in stored else getattr(a, field)
            for field, value in fix.old.items()}


def _write(db: Session, fix: corrections.Fix, before: dict, after: dict) -> None:
    a = db.get(Audiobook, fix.entity_id)
    if "tracks" in after or "chapters" in after:
        tracks, own = after.get("tracks", {}), after.get("chapters", {})
        chapters = _chapters(a)
        for i, c in enumerate(chapters, 1):
            number = str((c.get("track") or 0) + 1)
            if str(i) in own:
                c["title"] = own[str(i)]
            elif number in tracks and c.get("title") == before["tracks"][number]:
                c["title"] = tracks[number]  # the chapter is the track
        a.chapters_json = json.dumps(chapters, ensure_ascii=False)
        for t in a.tracks:
            t.title = tracks.get(str(t.idx + 1), t.title)
    for name, value in after.items():
        if name not in ("tracks", "chapters"):
            setattr(a, name, value)
    a.updated_at = utcnow()
    if {"title", "author"} & set(after) and a.cover_source == "placeholder":
        audiobooks.store_cover(a, None)  # the placeholder shows the title and the author


def _kind(key: str, label: str, hint: str, propose, order: int) -> None:
    corrections.register(corrections.Kind(
        key=key, label=label, hint=hint, propose=propose, order=order, current=_current,
        apply=lambda db, fix: _write(db, fix, fix.old, fix.new),
        undo=lambda db, fix: _write(db, fix, fix.new, fix.old)))


# --- names and notes ------------------------------------------------------------------------------------------------

def _names(db: Session) -> Iterator[corrections.Fix]:
    for a in _audiobooks(db):
        new: dict[str, str | None] = {}
        title = audiobooks.clean_name(a.title)
        if title != audio_names.text_of(a.title).strip(" -–.") and audio_names.is_title(title):
            new["title"] = title
            if not a.narrator and (reader := audiobooks.narrator_in(a.title)):
                new["narrator"] = reader
        reason = TITLE_NOTE if new else NOBODY
        if a.author and not audio_names.is_person(a.author):
            new["author"] = None
        if new:
            yield _fix(a, new, reason)


def _notes(db: Session) -> Iterator[corrections.Fix]:
    for a in _audiobooks(db):
        if not a.description or audiobooks.real_description(a.description):
            continue
        reader = audio_names.narrator_in_comment(a.description)
        new = {"description": None}
        if reader and not a.narrator:
            new["narrator"] = reader
        yield _fix(a, new, READER_NOTE if reader else SHORT_NOTE, sure=bool(reader))


# --- series ---------------------------------------------------------------------------------------------------------

def _books(db: Session) -> dict[int, Comic]:
    """audiobook id -> the book the user linked to it that stands in a series (the first one of several)."""
    out: dict[int, Comic] = {}
    for audiobook_id, book in db.execute(
            select(AudioLink.audiobook_id, Comic).join(Comic, Comic.id == AudioLink.book_id)
            .where(AudioLink.status == audiobook_links.LINKED, Comic.missing.is_(False), Comic.trashed.is_(False))
            .order_by(AudioLink.id)):
        if book.series_name and (book.number or book_cycles.has_cycle(book)):
            out.setdefault(audiobook_id, book)
    return out


def _series(db: Session) -> Iterator[corrections.Fix]:
    books = _books(db)
    for a in _audiobooks(db):
        if a.library.is_dump or a.series or audiobooks.locked(a) & set(audiobook_series.FIELDS):
            continue  # the Dump has its own proposals; a series the user emptied stays empty
        if (book := books.get(a.id)) is not None:
            volumes = book_cycles.volumes_of(book.number)
            found, reason = (book.series_name, float(volumes[0]) if len(volumes) == 1 else None), FROM_BOOK
        else:
            found, reason = audiobook_series.from_title(a.title), FROM_TITLE
        if found is not None:
            series, number = found
            new = {"series": series} | ({"series_index": number} if number is not None else {})
            yield _fix(a, new, reason, sure=False)


_kind("audiobook_letters", "Audiobooks: broken letters",
      "Titles, authors, readers and chapter names whose tags were written in another code page. Files and folders keep "
      "their names.", _letters, 60)
_kind("audiobook_names", "Audiobooks: titles and authors",
      "Titles that carry a note about the files or the reader, and authors that name nobody. Files and folders keep "
      "their names.", _names, 61)
_kind("audiobook_notes", "Audiobooks: notes instead of a description",
      "Descriptions that only say who reads, who made the files or where they come from. The reader becomes the "
      "narrator.", _notes, 62)
_kind("audiobook_series", "Audiobooks: series",
      "A series and a volume for library audiobooks without one, from the linked book or the title. Check each one: the "
      "parts of one novel are written like the volumes of a series.", _series, 63)
