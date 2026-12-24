"""Copies of one comic filed under two series (reason ``other_series`` of services/duplicates.py): one run stored under
two names, a special filed on its own and in the main series, a file waiting in the Dump beside its library copy.

Every other rule compares the files of one series only, because a number and a format say nothing across series. Here
the cover decides, so the rule is narrow: nearly the same cover (``duplicates.COVER_NEAR`` of 64 bits), the same format
and about the same length, real pages on both sides (``MIN_PAGES`` or more), and nothing that says two books
(``duplicates.look_alike``: another number, language, special or fan-made mark). A plain cover (one colour, a black
page) shows nothing and is left out.

The groups are shown and never ticked (``REASON_TEXT``, like other editions): a reprint or a translation without a
language can look the same. Often the real repair is joining the two series, which the page says.

Finding the pairs reads the stored hashes only. Two hashes that differ in at most ``COVER_NEAR`` bits agree in at least
one of ``COVER_NEAR + 1`` parts, so only files that share a part, a format and about the length are compared."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator

from ..models import Comic

REASON = "other_series"
REASON_TEXT = "Filed under another series: compare the two first"
MIN_PAGES = 8
HASH_BITS = 64
PLAIN_BITS = 6  # fewer bits set (or unset) than this: a cover without a picture


def _candidates(comics: list[Comic]) -> list[tuple[Comic, int]]:
    from . import book_pages

    out = []
    for c in comics:
        if not c.cover_hash or book_pages.kind_of(c) != book_pages.PAGES or (c.page_count or 0) < MIN_PAGES:
            continue
        try:
            value = int(c.cover_hash, 16)
        except ValueError:
            continue
        if PLAIN_BITS <= value.bit_count() <= HASH_BITS - PLAIN_BITS:
            out.append((c, value))
    return out


def pairs(comics: list[Comic]) -> Iterator[tuple[int, Comic, Comic]]:
    """(distance, a, b) for every two files of different series that look like one comic."""
    from .duplicates import COVER_NEAR, look_alike, pages_allowed

    parts = COVER_NEAR + 1
    width = HASH_BITS // parts + 1
    buckets: dict[tuple, list[tuple[Comic, int]]] = defaultdict(list)
    for c, value in _candidates(comics):
        for part in range(parts):
            buckets[(c.format, part, (value >> (part * width)) & ((1 << width) - 1))].append((c, value))
    seen: set[tuple[int, int]] = set()
    for bucket in buckets.values():
        bucket.sort(key=lambda x: x[0].page_count)
        for i, (a, ha) in enumerate(bucket):
            for b, hb in bucket[i + 1:]:
                if b.page_count - a.page_count > pages_allowed(b.page_count):
                    break
                distance = (ha ^ hb).bit_count()
                if distance > COVER_NEAR or a.series_id == b.series_id:
                    continue
                key = (min(a.id, b.id), max(a.id, b.id))
                if key not in seen and look_alike(a, b):
                    seen.add(key)
                    yield distance, a, b


def find(comics: list[Comic], grouped_pairs: set[frozenset[int]]) -> list[tuple[str, list[int]]]:
    """The groups, pairs already in another group left out (``grouped_pairs``, updated). A third copy joins a group
    only when nothing says it is another book than any of its files."""
    from .duplicates import look_alike

    of: dict[int, list[Comic]] = {}  # comic id -> its group
    for _distance, a, b in sorted(pairs(comics), key=lambda p: (p[0], p[1].id, p[2].id)):
        if frozenset((a.id, b.id)) in grouped_pairs:
            continue
        ga, gb = of.get(a.id, [a]), of.get(b.id, [b])
        if ga is gb or not all(look_alike(x, y) for x in ga for y in gb):
            continue
        joined = ga + gb
        of.update({c.id: joined for c in joined})
    out = []
    for ids in sorted({tuple(sorted(c.id for c in group)) for group in of.values()}):
        grouped_pairs.update(frozenset((x, y)) for x in ids for y in ids if x != y)
        out.append((REASON, list(ids)))
    return out


def still_two_series(comics: list[Comic]) -> bool:
    """Whether a group made here still says what it said: files of more than one series, alike in everything stored."""
    from .duplicates import look_alike

    return len({c.series_id for c in comics}) > 1 and all(
        look_alike(a, b) for i, a in enumerate(comics) for b in comics[i + 1:])
