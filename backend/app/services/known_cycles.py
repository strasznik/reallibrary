"""A new book of a cycle the Books library already has.

A Dump book often names its cycle only inside its title or file name ("Night Lamps. The Third Winter", "Third Winter
(Night Lamps, #3)"), and the scan, which knows no cycles, files it as a book on its own. ``propose`` (called by
``organizer.propose`` with the automatic values, after the folder's cycle) looks for the names of the library's cycles
in both, and the book joins the one it names when

* one of its authors writes that cycle (``book_identity.authors_meet``). The name alone is not enough: a publisher's
  line ("... for Beginners") is in the titles of many people's books and is no cycle of theirs;
* the name stands at the beginning of the title or file name, or after a separator or a bracket, word for word.
  "The Winter of Night Lamps" does not name "Night Lamps";
* the series is a cycle, not one book that is its own series (``cycles_of``), and its name says something
  (``book_titles.distinctive_cycle``; not only the author's own name).

The longest name wins. The volume is the number right after the name ("Night Lamps 3 - ...", "Night Lamps III"), else the
one the file name marks or begins with ("Night Lamps - The Third Winter (III)", "03 - Night Lamps - ..."); without one the
book joins without a number. The title stays as it is.

Never over the user (an edited or locked series), a cycle the file or its folder names itself, or the library's own
copy of the book (``dump_books.adopt`` runs later). Database only.
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import FMT_BOOK, KIND_BOOK, ROLE_ATTACHMENT, Comic, OrganizeItem, Series

MIN_LETTERS = 4  # "Go", "Ona": too short to be sure
_TOKEN = re.compile(r"[^\W_]+|[^\w\s]+")
# right after the name: "3", "#3", "III"; "i" before another word is "and"
_VOLUME = re.compile(r"[\s,.:_–-]*#?0*(?:(\d{1,3})(?![\w])|([ivx]{1,5})(?=\s*(?:$|[-–:.,_]))|([vx][ivx]{0,4}|i[ivx]{1,4})(?=\s))")
_CLOSING = re.compile(r"[)\]}]")


@dataclass(frozen=True)
class Cycle:
    name: str
    authors: tuple[tuple[str, ...], ...]  # the author keys of each of its books


@dataclass
class _Cycles:
    stamp: tuple
    by_words: dict[tuple[str, ...], list[Cycle]]
    longest: int  # words of the longest name


_cache: dict[int, _Cycles] = {}
_cache_lock = threading.Lock()


def _words(text: str) -> list[tuple[str, int, bool]]:
    """(word, where it starts, whether it follows a separator or begins the text) of a folded text. A hyphen counts
    as a separator only next to a space: the words of "night-lamps-winter" are one name."""
    out, begins = [], True
    for m in _TOKEN.finditer(text):
        if m.group()[0].isalnum():
            out.append((m.group(), m.start(), begins))
            begins = False
        elif m.group().strip("'’`-–—") or text[max(m.start() - 1, 0)].isspace() or text[m.end():m.end() + 1].isspace():
            begins = True
    return out


def _folded(text: str | None) -> str:
    from .dump_book_frames import _fold
    from .filename_parser import letter_signs

    return _fold(letter_signs(text or ""))


def cycles_of(db: Session, library_id: int) -> _Cycles:
    """The library's cycles by the words of their names; kept until a book or a series of the library changes. A
    series is a cycle when a book in it has a number, when its number of volumes is known, or when it holds two
    different books: one book and its other editions are not."""
    from .book_titles import distinctive_cycle
    from .dump_book_folders import distinct_titles
    from .dump_books import _author_keys_of, _fingerprint, _folded as fold_title

    stamp = (*_fingerprint(db, library_id),
             *db.execute(select(func.count(Series.id), func.max(Series.id)).where(Series.library_id == library_id)).one())
    with _cache_lock:
        hit = _cache.get(library_id)
        if hit is not None and hit.stamp == stamp:
            return hit
    books = defaultdict(list)
    names = {}
    for series_id, name, total, number, title, creators in db.execute(
            select(Series.id, Series.name, Series.book_total, Comic.number, Comic.title, Comic.creators_json)
            .join(Comic, Comic.series_id == Series.id)
            .where(Series.library_id == library_id, Comic.format == FMT_BOOK, Comic.book_id.is_(None),
                   Comic.missing.is_(False), Comic.trashed.is_(False)).order_by(Series.id, Comic.id)):
        names[series_id] = (name, total)
        books[series_id].append((number, title, creators))
    out = _Cycles(stamp, {}, 0)
    for series_id, (name, total) in names.items():
        held = books[series_id]
        if not (total or any(number for number, _, _ in held)
                or distinct_titles([fold_title(title) for _, title, _ in held]) > 1):
            continue
        words = tuple(w for w, _, _ in _words(_folded(name)))
        authors = tuple(keys for _, _, creators in held if (keys := _author_keys_of(creators)))
        if not authors or sum(map(len, words)) < MIN_LETTERS or not distinctive_cycle(name):
            continue
        out.by_words.setdefault(words, []).append(Cycle(name, authors))
        out.longest = max(out.longest, len(words))
    with _cache_lock:
        _cache[library_id] = out
    return out


def forget() -> None:
    """Tests: drop the kept cycles."""
    with _cache_lock:
        _cache.clear()


def find(cycles: _Cycles, title: str | None, stem: str, authors: list[str]) -> tuple[Cycle, str | None] | None:
    """(the cycle the title or the file name names, the volume) for a book by ``authors`` (author keys)."""
    from .book_identity import authors_meet

    if not authors:
        return None
    people = {w for key in authors for w in re.split(r"[\W_]+", key)}
    best, size, volume = None, 0, None
    for text in map(_folded, (title, stem)):
        words = _words(text)
        for i, (_, _, begins) in enumerate(words):
            if not begins:
                continue
            for n in range(min(cycles.longest, len(words) - i), 0, -1):
                name = tuple(w for w, _, _ in words[i:i + n])
                letters = sum(map(len, name))
                if letters < size or best is not None and letters == size and volume:
                    break
                found = next((c for c in cycles.by_words.get(name, ())
                              if any(authors_meet(authors, theirs) for theirs in c.authors)), None)
                if found is None or people.issuperset(name) or best is not None and letters == size and found != best:
                    continue
                last, at, _ = words[i + n - 1]
                best, size, volume = found, letters, _volume(text[at + len(last):])
                break
    return None if best is None else (best, volume or _marked_volume(stem))


def _volume(after: str) -> str | None:
    """The volume the text after a cycle's name says: " 3 - Title", ", tom 3", " III", " #3)"."""
    from .books import roman_or_int
    from .dump_book_folders import volume_in_name

    after = _CLOSING.split(after, maxsplit=1)[0]  # "(Night Lamps, #3) 2nd printing"
    if m := _VOLUME.match(after):
        number = roman_or_int(m.group(1) or m.group(2) or m.group(3))
        return str(number) if number else None
    return volume_in_name(after.lstrip(" -–._:,"))[0]


def _marked_volume(stem: str) -> str | None:
    from .dump_book_folders import volume_in_name
    from .dump_book_frames import name_info

    volume = name_info(stem + ".epub").volume
    return str(volume) if volume else volume_in_name(stem)[0]


def propose(db: Session, item: OrganizeItem, comic: Comic, auto: dict, edited: set[str]) -> Cycle | None:
    """Writes the cycle a Dump book names into ``auto`` (series, and number when it has none); returns it."""
    from .book_cycles import stand_in
    from .books import file_stem
    from .dump_books import _author_keys
    from .library import locked_fields
    from .organizer import _library

    target = _library(db, item.library_id if "library_id" in edited else auto.get("library_id"))
    locked = locked_fields(comic)
    if target is None or target.kind != KIND_BOOK or target.is_dump or (auto.get("format") or comic.format) != FMT_BOOK \
            or comic.file_role == ROLE_ATTACHMENT or "series" in edited or "series_name" in locked:
        return None
    title = item.title if "title" in edited else auto.get("title") or comic.title
    if auto.get("series") and not stand_in(auto["series"], title) and not stand_in(auto["series"], comic.title):
        return None  # the file or its folder names a cycle
    stem = file_stem(comic.original_name or comic.file_name)
    hit = find(cycles_of(db, target.id), title, stem, _author_keys(comic))
    if hit is None:
        return None
    cycle, volume = hit
    auto["series"] = cycle.name
    if volume and not auto.get("number") and "number" not in locked:
        auto["number"] = volume
    return cycle
