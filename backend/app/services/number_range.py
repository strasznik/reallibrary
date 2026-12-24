"""One file with a range of numbers: "Example c001-010.cbz" holds chapters 1 to 10, "Example v01-03.cbz" volumes 1 to 3.

``Comic.number`` (and ``number_value``) is the first number: it sorts the file and names it. ``Comic.number_last`` is
the last one, only when the file holds more than one (``filename_parser.ParsedName.last``, a range typed by the user,
the sidecar). Every rule that asks which numbers the collection has reads the whole range (``whole_numbers``: missing
numbers, coverage, new volumes); every rule that asks whether two files are the same book compares both ends
(``last_value``: versions, duplicates, replacing), so a file of ten chapters is never a copy of its first chapter.

A new ``number`` takes the old range away (attribute event in models.py), whatever sets it.

The numbers a series misses are always kept as stretches (``gaps``), never as a set of every number: one file called
"Example Daily #20230115.cbz" next to "#1" would make a list of twenty million. A number above ``LAST_COUNTED`` is no
place in a numbering (the number of an event, a date): it is held, and nothing is missing below it.
"""

import math
import re

# "1-10", "1 – 10", "10.5-12": at most four digits each, like the numbers of a file name
LAST_COUNTED = 9999  # the oldest weeklies are in their thousands; four digits are also all a bare number in a name has

_RANGE = re.compile(r"^\s*(\d{1,4}(?:\.\d+)?)\s*[-–—]\s*(\d{1,4}(?:\.\d+)?)\s*$")


def parse(text: str | None) -> tuple[str, str] | None:
    """The two ends of a typed "1-10", or None: any other text, also a range that does not grow ("12-1")."""
    from .filename_parser import normalize_number

    m = _RANGE.match(text or "")
    if m is None or float(m.group(2)) <= float(m.group(1)):
        return None
    return normalize_number(m.group(1)), normalize_number(m.group(2))


def last_value(comic) -> float | None:
    """The last number of a file that holds a range, None for every other file."""
    from .filename_parser import number_value

    first, last = comic.number_value, number_value(getattr(comic, "number_last", None))
    return last if first is not None and last is not None and last > first else None


def whole_numbers(comic) -> list[int]:
    """The whole numbers from 1 a file holds: its own, or every one of its range."""
    first = comic.number_value
    if first is None:
        return []
    last = last_value(comic)
    if last is None:
        return [int(first)] if first >= 1 and float(first).is_integer() else []
    return list(range(max(1, math.ceil(first)), math.floor(last) + 1))


def values(comic) -> list[float]:
    """The numbers a file holds: its own number (also "10.5" or 0) and the whole numbers of its range."""
    if comic.number_value is None:
        return []
    return sorted({float(comic.number_value), *map(float, whole_numbers(comic))} if last_value(comic) is not None
                  else {float(comic.number_value)})


def gaps(held, first: int | None = None) -> list[tuple[int, int]]:
    """The stretches of whole numbers between the held ones: {1, 2, 6} -> [(3, 5)]; ``first``: also the ones from it up
    to the lowest number held."""
    out: list[tuple[int, int]] = []
    before = None if first is None else first - 1
    for n in sorted(held):
        if before is not None and n > before + 1:
            out.append((before + 1, n - 1))
        before = n if before is None else max(n, before)
    return out
