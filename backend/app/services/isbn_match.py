"""Does a catalogue's record speak of this item? An ISBN read from a file may be another book's (an advert the page rule did
not see, a reprinted book's back cover, a wrong record in the catalogue): its description, year or page count must not be
filled in.

``other_book`` says no only in a clear case, comparing words without the common ones (``app/data/isbn_words.json``
``title_words``), case, diacritics, inflected endings and small misreadings ignored:

* ``TITLE``  - no word of the record's title is in any name of the item (title, series, file name) and no author is shared
  (a comic in the language of its ISBN's country: whoever its authors are, publishers advertise a writer's other books);
* ``AUTHOR`` - both name authors, none is shared, and less than half of the record's title is in the item's names, which
  are not in it either;
* ``VOLUME`` - the title is the item's, but it names only other volumes; or the record's series, or its title without the
  number at its end, is the item's series with another number.

Titles in two scripts are not compared. An ISBN the user typed is never judged (``isbn_lookup.ask``)."""

import difflib
import json
import re
from functools import lru_cache

from ..models import Comic
from . import data_lists
from .isbn import area
from .isbn_pages import volume_numbers

TITLE, AUTHOR, VOLUME = "title", "author", "volume"
MAX_WORDS = 60  # words of one name compared: titles, not blurbs
_LAST_NUMBER = re.compile(r"(.{1,300}\D)([0-9]{1,3})")
SAME_NAME = 0.7  # this much of the item's name in the record's title: the same book, whoever the catalogue credits


def _fold(text: str | None) -> str:
    from .isbn_lookup import fold_title

    return fold_title((text or "")[:600])


@lru_cache(maxsize=1)
def _common_words() -> tuple[frozenset[str], frozenset[str]]:
    """Words that tell no title from another, and no series."""
    lists = data_lists.shipped("isbn_words")
    return (frozenset(_fold(w) for w in (*lists["title_words"], *lists["volume_marks"])),
            frozenset(_fold(w) for w in lists["series_words"]))


def words(text: str | None) -> list[str]:
    """The words of a name that tell it from others."""
    common = _common_words()[0]
    found = [w for w in _fold(text).split() if w not in common and not (w.isdecimal() and len(w) < 3)]
    return list(dict.fromkeys(found))[:MAX_WORDS]


def _close(a: str, b: str) -> bool:
    """The same word, its ending inflected or one letter misread."""
    if a == b:
        return True
    shorter = min(len(a), len(b))
    if shorter < 5:
        return False
    return a[:shorter - 1] == b[:shorter - 1] or (
        abs(len(a) - len(b)) <= 1 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def _shared(a: list[str], b: list[str]) -> int:
    """How many words of ``a`` are in ``b``."""
    known = set(b)
    return sum(1 for w in a if w in known or any(_close(w, x) for x in b))


def _latin(found: list[str]) -> bool:
    return any("a" <= ch <= "z" for w in found for ch in w)


def _joined(text: str | None) -> str:
    return re.sub(r"[\W\d_]", "", _fold(text))


def _same_author(record: list[str], authors: list[str], known: list[str]) -> bool:
    """One of the record's authors is the item's, or stands in one of its names ("Berg - The Lamp.epub")."""
    own = [words(a) for a in authors]
    for name in record:
        parts = words(name)
        need = min(2, len(parts))
        if parts and (any(_shared(parts, o) >= need for o in own) or _shared(parts, known) >= need):
            return True
    return False


def against(comic: Comic, record: dict) -> str | None:
    """``other_book`` for a stored item."""
    from .books import file_stem
    from .isbn_lookup import item_kind

    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        creators = {}
    names = creators.values() if isinstance(creators, dict) else ()
    # a translation has another title than the record of the original, or the other way round
    retold = item_kind(comic) == "book" or comic.language != "en" or area(comic.isbn or "") != "en"
    return other_book([comic.title, comic.series_name, file_stem(comic.file_name or "")],
                      [n for role in names if isinstance(role, list) for n in role if isinstance(n, str)],
                      comic.number, record, retold=retold)


def own_records(comic: Comic, records: list[dict]) -> list[dict]:
    """``records`` of the item's stored ISBN without the ones of another book; an ISBN the user typed keeps them all."""
    return records if comic.isbn_source == "manual" else [r for r in records if not against(comic, r)]


def other_book(names: list[str | None], authors: list[str], number: str | None, record: dict, *,
               retold: bool = True) -> str | None:
    """Why ``record`` (``isbn_lookup.record``) is of another book than the item with these ``names`` (its title first),
    ``authors`` and ``number`` in its series; None when it may well be the item's, or nothing can be compared. ``retold``:
    the same book may have another title, a shared author is enough."""
    title = words(" ".join(str(record[k]) for k in ("title", "part") if record.get(k)))
    each = [w for w in (words(n) for n in names) if w]
    known = list(dict.fromkeys(w for name in each for w in name))
    if not title or not known or _latin(title) != _latin(known):
        return None
    glued = _joined(record.get("title"))  # "moonkeeper.epub" is "The Moon Keeper"
    same_name = len(glued) >= 6 and any(
        len(n) >= 6 and (n in glued or glued in n) for n in (_joined(name) for name in names))
    shared = _shared(title, known)
    credited = [a for a in record.get("authors") or [] if isinstance(a, str)]
    if not same_name:
        same_author = _same_author(credited, authors, known)
        if not shared and not (retold and same_author):
            return TITLE
        if shared and not same_author and authors and credited and shared * 2 < len(title) \
                and max(_shared(name, title) / len(name) for name in each) < SAME_NAME:
            return AUTHOR
    own = int(number) if (number or "").isdecimal() else None
    theirs = volume_numbers(f"{record.get('title') or ''} {record.get('part') or ''}")
    mine = set().union(*(volume_numbers(n) for n in names)) | ({own} if own is not None else set())
    if shared and theirs and mine and not theirs & mine:
        return VOLUME
    if own is None or len(names) < 2:
        return None
    # "Case Files 19" of the series "Case Files"; not "Area 51" of the series "Area 51"
    last = _LAST_NUMBER.fullmatch(str(record.get("title") or ""))
    for series, volume in ((record.get("series"), str(record.get("volume") or "")), last.groups() if last else (None, "")):
        if volume.isdecimal() and int(volume) not in mine and volume not in (names[1] or "").split() \
                and _same_series(series, names[1]):
            return VOLUME
    return None


def _same_series(a: str | None, b: str | None) -> bool:
    ignored = _common_words()[1]
    first, second = ([w for w in words(name) if w not in ignored] for name in (a, b))
    return bool(first and second) and _shared(first, second) == len(first) and _shared(second, first) == len(second)
