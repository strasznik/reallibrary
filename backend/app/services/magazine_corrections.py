"""Corrections of stored values (services/corrections.py): magazine issues whose file name or folders today's reader
(services/magazines.py, services/magazine_facts.py) reads better than the reader of the day they came in.

One proposal per file, from the name it arrived with, else from its place in the library: the number, the cover date,
the volume, a special filed as an issue (or the reverse), a title that only repeats the file name, the magazine's own
folder as its publisher, and in a library that is the user's own tree the magazine itself. Only what a name says: a
number or a date no name has stays, except a year that a PDF's name lacks, which may be the day the PDF was made (offered,
never ticked). A name that reads as another magazine than the series corrects nothing: joining a special to its magazine
is the series page's offer. Fields the user locked are left alone. Database only."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FMT_ATTACHMENT, KIND_MAGAZINE, Comic, Library
from . import corrections, magazines
from .books import file_stem
from .library import locked_fields
from .magazine_facts import fold
from .magazine_order import numbers_of
from .magazines import Guess, Known, same_title

SPECIAL = "The file name says that this is a special of the magazine"
ISSUE = "The file name says that this is an issue of the magazine"
NUMBER = "The file name says the issue number"
DATE = "The file name says the cover date"
SERIES = "The folders name the magazine"
TOPIC = "The file name says the topic"
TITLE = "The title only repeats the file name or names a website"
PUBLISHER = "The publisher is the name of the magazine's folder"
MADE = "No name says this year: it may be the year the PDF was made"

_WORD = re.compile(r"[^\W_]+")


def _reading(comic: Comic, library: Library, own: tuple[Known, ...]) -> Guess | None:
    """What the name it arrived with says of this magazine, else its name and folders in the library."""
    if comic.original_name:
        guess = magazines.parse(file_stem(comic.original_name), generic=True, bare=True, known=comic.series_name, own=own)
        if guess is not None and same_title(guess.title, comic.series_name):
            return guess
    return magazines.scan_guess(library, Path(comic.path), None, None)


def _words(*texts: str | None) -> set[str]:
    return {w for text in texts if text for w in _WORD.findall(fold(text))}


def _title(comic: Comic, guess: Guess) -> str | None:
    """What a stored title should be: the topic the name says when the title is empty or no title at all, or when it was
    made of the name's own words and says the magazine again or less than the topic."""
    title = comic.title
    if magazines.no_topic(title):
        return guess.topic
    if _words(title) <= _words(comic.original_name, comic.file_name) and (
            guess.topic or magazines.says_nothing(title, comic.series_name)):
        return guess.topic if not same_title(guess.topic, title) else title
    return title


def _publisher(comic: Comic, library: Library) -> tuple[bool, bool]:
    """(whether the publisher is a folder's name and no known publisher, whether that folder is the magazine's)."""
    from .publisher_list import resolve

    name = comic.publisher_name
    if not name or resolve(name) is not None:
        return False, False
    try:
        folders = Path(comic.path).relative_to(library.path).parts[:-1]
    except ValueError:
        folders = ()
    own = same_title(name, comic.series_name)
    return own or bool(folders and same_title(name, folders[0])), own


def _fix(comic: Comic, library: Library, own: tuple[Known, ...]) -> corrections.Fix | None:
    guess, held = _reading(comic, library, own), locked_fields(comic)
    if guess is None:
        return None
    new: dict = {}
    reasons: list[str] = []
    sure = not (comic.meta_source or "").startswith("ai:")

    def say(reason: str, field: str, value) -> None:
        if (value or None) != (getattr(comic, field) or None) and field not in held:
            new[field] = value
            reasons.append(reason)

    if not same_title(guess.title, comic.series_name):
        if not library.in_place:
            return None  # the app named the folder: the series is what the issue was filed as
        say(SERIES, "series_name", guess.title)
        sure = False
    if guess.special != bool(comic.special) and (guess.special or guess.number) and "number" not in held:
        say(SPECIAL if guess.special else ISSUE, "special", guess.special)
        sure = sure and guess.known
    if new.get("special", bool(comic.special)):
        say(SPECIAL, "number", None)
    elif guess.number and (numbers_of(guess.number) or guess.number) != (numbers_of(comic.number) or comic.number):
        say(NUMBER, "number", guess.number)
    if guess.volume:
        say(NUMBER, "volume", guess.volume)
    for field in ("year", "month"):
        if getattr(guess, field):
            say(DATE, field, getattr(guess, field))
    title = _title(comic, guess)
    say(TOPIC if title else TITLE, "title", title)
    folder, magazine = _publisher(comic, library)
    if folder:
        say(PUBLISHER, "publisher_name", None)
        sure = sure and magazine
    if not new and comic.year and not guess.year and comic.meta_source == "pdf":
        say(MADE, "year", None)
        sure = False
    if not new:
        return None
    return corrections.Fix("comic", comic.id, comic.original_name or comic.file_name,
                           {field: getattr(comic, field) for field in new}, new, reasons[0], sure)


def _names(db: Session) -> Iterator[corrections.Fix]:
    rows = db.execute(select(Comic, Library).join(Library, Library.id == Comic.library_id).where(
        Library.kind == KIND_MAGAZINE, Library.enabled.is_(True), Library.is_dump.is_(False), Comic.missing.is_(False),
        Comic.trashed.is_(False), Comic.series_name.is_not(None), Comic.format != FMT_ATTACHMENT).order_by(Comic.id))
    own = magazines.library_titles(db)
    for comic, library in rows:
        if fix := _fix(comic, library, own):
            yield fix


corrections.register(corrections.Kind(
    "magazine_names", "Numbers, dates and titles of magazine issues",
    "What the file names and folders of your magazines say today: months by name, volumes with numbers, double issues, "
    "specials. Your own edits stay.", _names, order=80))
