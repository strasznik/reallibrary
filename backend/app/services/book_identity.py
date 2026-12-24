"""Are two book files one book? The rules that keep two files apart, in one place: for the Dump's frames
(``dump_book_frames``), a file that arrives for a book the library has (``dump_books``), the quality versions
(``book_versions``) and the duplicates (``book_duplicates``).

* **Another edition** (``other_edition``). Within one file type as ``book_duplicates`` says it: another edition label,
  two ISBNs, years more than one apart; only the very same ISBN beats a year (a file's year is often the day it was
  made). There a file that says it is a later edition is not the one that says nothing (``later_edition``). Between two
  file types an ISBN of its own says nothing: publishers number the EPUB, the MOBI, the PDF and the print of one book
  separately. There the label decides, then the year, unless the numbers are the same or ``neighbours``, or the files
  have the same name.
* **Another volume** (``other_volume``): volume 2 is never volume 1, not even with the same ISBN (a set's number in
  every volume), title or author. The stored numbers may be a cycle's order in one place and "part 1" in the other, so
  the numbers in the files' names are asked first, then the title: the title of a book in a cycle names one book.
  Two names equal but for their numbers ("Example Band 1" / "Example Band 2") are two books.
* **Another cycle of the same name** (``another_cycle``): two authors' books of one title, or two volumes 1.
* **An ISBN in common** (``meets_by_isbn``): the files' own numbers; a number only the copyright page of one lists
  (``Comic.isbn_alternates``: another edition, a set, other books) needs the title or the author to agree.

Nothing here reads a file or the database beyond the rows given.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from ..models import Comic, OrganizeItem
from .book_duplicates import YEARS_APART, family

NEIGHBOURS = 20  # a publisher numbers the formats of one release in one go: their ISBNs lie next to each other
LONG_TITLE = 4  # words two books never have in common as their whole title
SAME_NAME_WORDS = 3  # an equal file name of this many words ("Title - Author") is one release whatever the years


def neighbours(a: str | None, b: str | None) -> bool:
    """Two ISBN-13 at most ``NEIGHBOURS`` numbers apart (the check digit left out)."""
    if not (a and b and len(a) == len(b) == 13 and a.isdecimal() and b.isdecimal()):
        return False
    return abs(int(a[:12]) - int(b[:12])) <= NEIGHBOURS


def other_edition(a: Comic, b: Comic) -> bool:
    from . import book_duplicates

    if _labels_differ(a, b):
        return True
    if a.isbn and a.isbn == b.isbn:
        return False
    if family(a) == family(b):
        return later_edition(a) != later_edition(b) or book_duplicates.other_edition(a, b)
    if not (a.year and b.year and abs(a.year - b.year) > YEARS_APART) or neighbours(a.isbn, b.isbn):
        return False
    return bool(a.isbn and b.isbn) or not _one_file_name(a, b)


def _label(comic: Comic) -> tuple[str, tuple[int, ...]]:
    """(its edition label, the numbers in it: "Wydanie II, poprawione" 2)."""
    from .dump_book_frames import name_info

    label = (getattr(comic, "edition", None) or "").casefold()
    return label, name_info(label).numbers if label else ()


def later_edition(comic: Comic) -> bool:
    """Its label says an edition, and not the first."""
    label, numbers = _label(comic)
    return bool(label) and numbers != (1,)


def _labels_differ(a: Comic, b: Comic) -> bool:
    """Two labels of two editions: by their numbers when both have one ("Wydanie II" is "2nd edition, revised")."""
    (mine, my_numbers), (theirs, their_numbers) = _label(a), _label(b)
    if not mine or not theirs or mine == theirs:
        return False
    return my_numbers != their_numbers if my_numbers and their_numbers else True


def _one_file_name(a: Comic, b: Comic) -> bool:
    name = arrived_as(a)
    return len(name.words) >= SAME_NAME_WORDS and name.norm == arrived_as(b).norm


def arrived_as(comic):
    """``dump_book_frames.name_info`` of the name the file came with (the app may have renamed it since)."""
    from .dump_book_frames import name_info

    return name_info(getattr(comic, "original_name", None) or comic.file_name or "")


# --- the authors ----------------------------------------------------------------------------------------------------

def _name_words(key: str) -> frozenset[str]:
    return frozenset(w for w in re.split(r"[\W_]+", key) if len(w) > 1)


def authors_meet(mine, theirs) -> bool:
    """One author (``authors.author_key``) of each is the same person; two people a file gives as one name ("Jan Lampa
    Ewa Zorn") count as both of them."""
    if set(mine) & set(theirs):
        return True
    a, b = [_name_words(k) for k in mine], [_name_words(k) for k in theirs]
    return any(len(short) >= 2 and short <= long_ for x in a for y in b for short, long_ in ((x, y), (y, x)))


def strangers(mine, theirs, name_words=()) -> bool:
    """Both files name their authors, and no word of a name is common ("A. Zorvo" and "Adam Zorvo" share one).
    ``name_words``: the words of the name both files have; when it names an author of one of them, the other file's
    author is a mistake ("Title - Adam Zorvo" by "admin")."""
    a, b = ({w for key in keys for w in _name_words(key)} for keys in (mine, theirs))
    return bool(a and b and not a & b and not (a | b) & set(name_words))


def meets_by_isbn(a: Comic, b: Comic) -> bool:
    from .book_duplicates import same_isbn
    from .dump_books import _author_keys, titles_of_file

    if a.isbn and a.isbn == b.isbn:
        return True
    if not same_isbn(a, b) or a.year and b.year and abs(a.year - b.year) > YEARS_APART:
        return False
    (mine, my_full), (theirs, their_full) = titles_of_file(a), titles_of_file(b)
    if my_full & theirs or their_full & mine:
        return True
    ours, others = _title_words(a), _title_words(b)
    return bool(ours and others and len(ours & others) * 2 >= min(len(ours), len(others))
                and authors_meet(_author_keys(a), _author_keys(b)))


def _title_words(comic) -> set[str]:
    from .isbn_lookup import fold_title

    return set(fold_title(comic.title).split())


# --- the volume -----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Place:
    """Which volume of what a file is: its volume, its title and cycle (folded; no cycle: "") and its names."""

    volume: float | None
    title: str
    cycle: str
    names: tuple
    isbn: str | None = None


def place_of(comic: Comic, item: OrganizeItem | None = None, *, title: str | None = None, also: tuple = ()) -> Place:
    """The place the library (or a Dump file's proposal ``item``) gives a file. ``also``: other files of its book,
    whose names speak for it too."""
    from .dump_book_frames import name_info
    from .filename_parser import number_value
    from .isbn_lookup import fold_title

    names = tuple({name_info(n): None for c in (comic, *also) for n in (c.original_name, c.file_name) if n})
    number = item.number if item is not None and item.number is not None else comic.number
    volume = number_value(number)
    if volume is None:
        marked = {n.volume for n in names} - {None}
        volume = float(marked.pop()) if len(marked) == 1 else None
    title = title or (item.title if item is not None and item.title else comic.title)
    series = item.series if item is not None and item.series else \
        comic.series.name if comic.series is not None else comic.series_name
    folded, cycle = fold_title(title), fold_title(series)
    return Place(volume, folded, "" if cycle == folded else cycle, names, comic.isbn)


def other_volume(a: Place, b: Place) -> bool:
    agree = _numbers_agree(a, b)
    if agree is False and _names_count_volumes(a, b):
        return True
    if (a.volume is None or b.volume is None) and a.isbn and a.isbn == b.isbn:
        return False  # one of the two just does not say its volume
    if a.volume == b.volume:  # "Example 01 and the Stone" / "Example 02 and the Room", no volume read
        return a.volume is None and agree is False and a.title != b.title
    if agree is not None:
        return not agree
    # the title of a book in a cycle names one book; a book of several volumes gives them all its title
    in_cycles = all(p.cycle and p.cycle != p.title for p in (a, b) if p.volume is not None)
    return not (in_cycles and a.title and a.title == b.title)


def _names_count_volumes(a: Place, b: Place) -> bool:
    """Two names equal but for their numbers. Of two files of one title they say so only when they hold that title:
    "scan 1" and "scan 2" of one book count the files."""
    def words(name) -> list[str]:
        return [w for w in name.words if not w.isdigit()]

    title = {w for w in a.title.split() if not w.isdigit()} if a.title == b.title else set()
    return any(words(x) == words(y) and title <= set(x.words) for x in a.names for y in b.names)


def _numbers_agree(a: Place, b: Place) -> bool | None:
    """Whether the numbers in the files' names agree: one name may say more ("Cycle 03 - Title, part 1" and "Title,
    part 1"), but not the volume that only one of the files has. None: the names do not tell."""
    if any(x.norm == y.norm for x in a.names for y in b.names):
        return True
    volumes = {a.volume, b.volume}
    lone = max(volumes - {None}) if None in volumes and len(volumes) == 2 else None
    said = []
    for x, y in ((Counter(x.numbers), Counter(y.numbers)) for x in a.names for y in b.names):
        if x and y:
            more = (x - y) + (y - x)
            said.append(True if not more else None if lone in more else not (x - y) or not (y - x))
    return True if True in said else None if None in said or not said else False


def volumes_differ(a: Comic, b: Comic) -> bool:
    """``other_volume`` of two files as they are stored."""
    return other_volume(place_of(a), place_of(b))


# --- the cycle ------------------------------------------------------------------------------------------------------

def another_cycle(comic, books: list[Comic]) -> bool:
    """``books`` are a series with the name of ``comic``'s, but another one: they all are by one author, a stranger to
    the comic's, and either side is one book of that very title ("Sahara" by two people), or both have the volume
    ``comic`` has. A cycle that several people write, or that another author goes on with, stays one, and so does a
    title of ``LONG_TITLE`` words: no two books have it, the author of one of them is read wrong."""
    from .book_cycles import stand_in
    from .dump_books import _author_keys

    mine, theirs = _author_keys(comic), [keys for b in books if (keys := _author_keys(b))]
    if not mine or not theirs or not set(theirs[0]).intersection(*theirs[1:]):
        return False
    named = {*arrived_as(comic).words, *_title_words(comic)}  # the comic's name may tell their author
    if any(not strangers(mine, keys) or named & {w for key in keys for w in _name_words(key)} for keys in theirs):
        return False
    if stand_in(comic.series_name, comic.title) or all(stand_in(b.series_name, b.title) for b in books):
        return len(_title_words(comic)) < LONG_TITLE
    return comic.number_value is not None and any(b.number_value == comic.number_value for b in books)
