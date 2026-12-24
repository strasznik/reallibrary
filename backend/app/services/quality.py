"""The best version of a comic (0.43, user): when the collection holds several files of one book, which one to keep.

Versions: files that are the same book (``version_key``), the rule the series runs use for a volume that is
"taken" (library._pick_run ``taken()``) and the duplicate detection for "same issue":

* the same number (``number_value``; a file with a range of numbers: the same range), or, without a number, the same
  title (casefold; two unnumbered files with no title are the same book: a Dump frame of one collected edition,
  "Star Wardens - Night Courier" three times);
* the same language (unknown only with unknown: a Polish copy is never a worse English one);
* the same format (0.70: the omnibus is another format, not a better version of the TPB; was the format
  family before; an issue and a TPB, a TPB and an omnibus are never versions of each other; a file whose name says
  "Omnibus" counts as an omnibus, ``formats.own_format``) and the same "special" flag (an Annual #1 is not issue #1);
* never a book's other format or attachment, nor an e-book or artbook ("book" format): formats of one book are
  not versions.

Where: the members of a Dump frame (by their proposals: number, title, format), the comics of a series page, the
members of a duplicates group (ordered best first; the default pick keeps the best).

The score (``score``), compared rule by rule in this order (``compare``), each rule deciding only when the
difference is clear (0.45: each against one reference, so the order is the same whatever the input order):

1. completeness: more pages; counts within ``PAGES_EQUAL`` (3%) of the most pages are equal (covers and ads
   differ), the rest are lower (and layered the same way among themselves). 3% of a single issue is less than one
   page, so from ``PAGES_SLACK_FROM`` pages on a difference of up to ``PAGES_SLACK`` is always equal: one variant
   cover or a scanner's own page must not beat a scan of twice the resolution;
2. page resolution: median width x height of up to 5 sampled inside pages (``Comic.page_width``/``page_height``,
   read by the ``page_sizes`` job from the image headers), else the cover size (``cover_width``/``cover_height``,
   the ``cover_sizes`` job) when every version has that one only; within ``RESOLUTION_EQUAL`` (3%) of the
   sharpest of the equally complete ones equal;
3. source, from the file name (``SOURCES``, one ordered table): Digital > web-rip > scan (c2c) > unknown; a fix
   mark "(F)", "(F2)" wins inside the same source;
4. the exact page count: more pages wins (what rule 1 took as equal; never an e-book's estimate);
5. file size: bigger wins (the last tie-break only).

A reflowable e-book in such a set (EPUB, MOBI, FB2: copies with the same bytes, or of one series number) has no
pages and no page resolution: its ``page_count`` is a chapter count (or 1) and its cover's pixels say nothing about
the text. Rule 1 then compares the estimated pages (the text length, ``book_pages.comparable_pages``, reason "Most
text") and only when every version has them; real pages never compare with estimates (both sides count as equal);
rule 2 is skipped.

Everything comes from stored columns: no file is read on a request.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..models import FMT_ATTACHMENT, FMT_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, VOLUME_FORMATS, Comic
from . import book_pages
from .formats import own_format
from .number_range import last_value

PAGES_EQUAL = 0.03
PAGES_SLACK = 2  # pages: a cover, an ad or a scanner's page more is no more complete copy ...
PAGES_SLACK_FROM = 16  # ... unless the file is so short that two pages are a real part of it
RESOLUTION_EQUAL = 0.03
# (label, pattern, rank): the first match decides; higher rank is better
SOURCES: list[tuple[str, re.Pattern, int]] = [
    ("Digital", re.compile(r"digital", re.IGNORECASE), 3),
    ("Web-rip", re.compile(r"web[\s_.-]*(rip|dl)|hd[\s_.-]*web", re.IGNORECASE), 2),
    ("Paper scan", re.compile(r"\bc2c\b|\bscan(s|ned)?\b|\bscn\b", re.IGNORECASE), 1),
]
FIX = re.compile(r"\((f\d*)\)", re.IGNORECASE)
# the parts of ``reason`` (the UI translates them)
MOST_PAGES = "Most pages"
MOST_TEXT = "Most text"
SHARPEST = "Sharpest pages"
LARGEST = "Largest file"


@dataclass
class Score:
    pages: int
    resolution: tuple[int, int] | None  # page (or cover) width, height
    from_pages: bool  # resolution from sampled inside pages (else the cover)
    source: str | None
    source_rank: int
    fix: bool
    size: int
    parts: list[str] = field(default_factory=list)
    # what ``pages`` counts: "pages" (real ones), "text" (an e-book's estimated pages), "" (an e-book without them)
    unit: str = "pages"


def source_of(name: str) -> tuple[str | None, int, bool]:
    """(label, rank, fix mark) of a file name."""
    for label, pattern, rank in SOURCES:
        if pattern.search(name or ""):
            return label, rank, bool(FIX.search(name or ""))
    return None, 0, bool(FIX.search(name or ""))


def score(comic: Comic) -> Score:
    label, rank, fix = source_of(comic.file_name or "")
    page = (comic.page_width or 0, comic.page_height or 0)
    cover = (comic.cover_width or 0, comic.cover_height or 0)
    if page[0] and page[1]:
        res, from_pages = page, True
    elif cover[0] and cover[1]:
        res, from_pages = cover, False
    else:
        res, from_pages = None, False
    pages, unit = comic.page_count or 0, "pages"
    if book_pages.kind_of(comic) != book_pages.PAGES:  # an e-book: no fake pages, no cover pixels as its quality
        known = book_pages.comparable_pages(comic)
        pages, unit = (known[1], "text") if known else (0, "")
        res, from_pages = None, False
    return Score(pages=pages, resolution=res, from_pages=from_pages, source=label,
                 source_rank=rank, fix=fix, size=comic.file_size or 0, unit=unit)


def is_version_candidate(comic: Comic, fmt: str | None = None) -> bool:
    fmt = fmt or comic.format
    return not comic.book_id and comic.file_role not in (ROLE_FORMAT, ROLE_ATTACHMENT) \
        and fmt not in (FMT_BOOK, FMT_ATTACHMENT)


def version_key(comic: Comic, *, number_value: float | None = None, title: str | None = None,
                fmt: str | None = None, use_own: bool = True) -> tuple | None:
    """Which book this file is (None: never a version of anything). The Dump passes its proposal's number, title
    and format (``use_own=False``)."""
    fmt = fmt if fmt is not None else comic.format
    if not is_version_candidate(comic, fmt):
        return None
    if use_own:
        number_value, title = comic.number_value, comic.title
    if number_value is None:
        book = ("t", (title or "").strip().casefold())
    else:  # "c001-010" is no version of chapter 1 (nor of "c001-005")
        book = ("n", float(number_value), last_value(comic) if number_value == comic.number_value else None)
    # a volume year set for a creative run (services/creative_runs.py): "2014 #1" is no version of "2015 #1"
    volume = comic.volume if comic.volume and 1930 <= comic.volume <= 2100 \
        and '"volume"' in (comic.locked_fields_json or "") else None
    return ((comic.language or "").lower(), own_format(fmt, comic.file_name) or "other", book, bool(comic.special),
            volume)


def book_version_key(comic: Comic, book: int | None) -> tuple | None:
    """One Dump frame = one book: the quality versions of a Dump e-book are the files of one book
    (``book``: ``dump_book_frames``' book of the file, whatever their titles say) of one format family (EPUB, PDF,
    Kindle, ...: ``book_duplicates.family``) and one language; never an attachment or another format."""
    from .book_duplicates import family

    if book is None or comic.book_id or comic.format == FMT_ATTACHMENT \
            or comic.file_role in (ROLE_FORMAT, ROLE_ATTACHMENT):
        return None
    return ("book", book, family(comic), (comic.language or "").lower())


def _close(a: float, b: float, allowed: Callable[[float], float]) -> bool:
    """Whether two values differ by no more than ``allowed(the larger one)``."""
    top = max(a, b)
    return top == 0 or abs(a - b) <= allowed(top)


def _pages_allowed(top: float) -> float:
    return max(PAGES_EQUAL * top, PAGES_SLACK) if top >= PAGES_SLACK_FROM else PAGES_EQUAL * top


def _pixels_allowed(top: float) -> float:
    return RESOLUTION_EQUAL * top


def _exact(s: Score) -> int:
    """The page count as a tie-break; an estimate from the text length is too rough to be one."""
    return s.pages if s.unit == "pages" else 0


def _pixels(s: Score) -> int:
    return s.resolution[0] * s.resolution[1] if s.resolution else 0


def compare(a: Score, b: Score, *, use_resolution: bool = True) -> tuple[int, int]:
    """(sign, rule): sign > 0 when ``a`` is better, the rule (1-5) that decided it, (0, 0) when equal."""
    if not _close(a.pages, b.pages, _pages_allowed):
        return (1 if a.pages > b.pages else -1), 1
    if use_resolution and a.resolution and b.resolution and not _close(_pixels(a), _pixels(b), _pixels_allowed):
        return (1 if _pixels(a) > _pixels(b) else -1), 2
    if (a.source_rank, a.fix) != (b.source_rank, b.fix):
        return (1 if (a.source_rank, a.fix) > (b.source_rank, b.fix) else -1), 3
    if _exact(a) != _exact(b):
        return (1 if _exact(a) > _exact(b) else -1), 4
    if a.size != b.size:
        return (1 if a.size > b.size else -1), 5
    return 0, 0


def _resolution_comparable(scores: list[Score]) -> list[Score]:
    """Rule 2 compares like with like: inside pages when every version has them, else covers when every version
    has a cover size, else it is skipped."""
    if all(s.from_pages for s in scores):
        return scores
    covers = [s for s in scores if s.resolution]
    if len(covers) == len(scores):
        return scores
    return []


def _layers(values: list[float], allowed: Callable[[float], float]) -> list[int]:
    """0.45: per value its layer against one reference: layer 0 = within ``allowed(largest)`` of the largest value,
    layer 1 = within it of the largest of the rest, ... Unlike pairwise "close" (non-transitive: 100 ~ 102 ~ 104 but not
    100 ~ 104), every value gets one layer whatever the order of the input."""
    out = [-1] * len(values)
    left = sorted(range(len(values)), key=lambda i: -values[i])
    layer = 0
    while left:
        top = values[left[0]]
        same = [i for i in left if _close(values[i], top, allowed)]
        for i in same:
            out[i] = layer
        left = [i for i in left if out[i] < 0]
        layer += 1
    return out


def _keys(scores: list[Score], use_resolution: bool) -> list[tuple]:
    """A sortable key per score (bigger = better), rule by rule: the pages layer against the most pages, inside the
    complete ones the resolution layer against the sharpest, then source and fix mark, the exact pages, the size."""
    pages = _layers([s.pages for s in scores], _pages_allowed)
    res = [0] * len(scores)
    if use_resolution:
        for layer in set(pages):  # sharpest among the versions equally complete
            members = [i for i, p in enumerate(pages) if p == layer]
            for i, r in zip(members, _layers([_pixels(scores[i]) for i in members], _pixels_allowed)):
                res[i] = r
    return [(-pages[i], -res[i], s.source_rank, s.fix, _exact(s), s.size) for i, s in enumerate(scores)]


_RULE_OF = (1, 2, 3, 3, 4, 5)  # which rule each part of a key is


def _rule(better: tuple, worse: tuple) -> int:
    """The rule (1-5) by which ``better`` beats ``worse`` (0: equal)."""
    for n, (a, b) in enumerate(zip(better, worse)):
        if a != b:
            return _RULE_OF[n] if a > b else 0
    return 0


def _prepared(comics: list[Comic]) -> tuple[list[tuple[Comic, Score]], bool]:
    scores = [(c, score(c)) for c in comics]
    if len({s.unit for _, s in scores}) > 1 or any(not s.unit for _, s in scores):
        for _, s in scores:  # pages against estimates, or an e-book without an estimate: completeness is unknown
            s.pages = 0
    if scores and not all(s.from_pages for _, s in scores):
        # mixed: the cover size of a file with sampled pages stands in for them
        for c, s in scores:
            if s.from_pages and c.cover_width and c.cover_height:
                s.resolution, s.from_pages = (c.cover_width, c.cover_height), False
    return scores, bool(_resolution_comparable([s for _, s in scores]))


def _ranked_keys(comics: list[Comic]) -> tuple[list[tuple[Comic, Score, tuple]], bool]:
    scores, use_res = _prepared(comics)
    keys = _keys([s for _, s in scores], use_res)
    order = sorted(zip(scores, keys), key=lambda x: x[1], reverse=True)  # stable: ties keep the input order
    return [(c, s, k) for (c, s), k in order], use_res


def ranked(comics: list[Comic]) -> list[tuple[Comic, Score]]:
    """Best first (rules 1-5, each against one reference so the order never depends on the input order)."""
    return [(c, s) for c, s, _ in _ranked_keys(comics)[0]]


def reason(best: Score, others: list[Score], use_resolution: bool, rules: set[int] | None = None) -> list[str]:
    """Why the best one wins, for the badge's tooltip: the rules it wins by over the others, then its facts."""
    if rules is None:
        rules = {compare(best, o, use_resolution=use_resolution)[1] for o in others}
    parts: list[str] = []
    if 1 in rules:
        parts.append(MOST_TEXT if best.unit == "text" else MOST_PAGES)
    if best.resolution and (2 in rules or (use_resolution and best.from_pages)):
        parts.append(f"{best.resolution[0]}×{best.resolution[1]}")
    if best.source:
        parts.append(best.source + (" (F)" if best.fix else ""))
    if not rules & {1, 2, 3}:  # decided by a tie-break
        if 4 in rules:
            parts.append(MOST_PAGES)
        if 5 in rules:
            parts.append(LARGEST)
    return parts


def best_of(comics: list[Comic], *, by_size: bool = False) -> dict[int, dict]:
    """For one set of versions: per comic id {"best": bool, "lower_quality": bool, "quality_reason": [...]}.
    The best one only when it beats at least one other (a full tie names none); "lower_quality" only for a version
    that loses by rule 1-3 (pages, resolution, source), not by a page or two or file size alone. ``by_size`` (e-book
    versions of one book: the 0.59 size labels' rule): a clearly smaller file (more than
    ``book_versions.SIZE_SAME``) is a lower quality too."""
    out: dict[int, dict] = {c.id: {"best": False, "lower_quality": False, "quality_reason": None} for c in comics}
    if len(comics) < 2:
        return out
    order, use_res = _ranked_keys(comics)
    best, top, top_key = order[0]
    beaten = [(c, s, _rule(top_key, k)) for c, s, k in order[1:] if _rule(top_key, k)]
    if not beaten:
        return out
    out[best.id] = {"best": True, "lower_quality": False,
                    "quality_reason": reason(top, [s for _, s, _ in beaten], use_res, {r for _, _, r in beaten})}
    for c, s, rule in beaten:
        out[c.id]["lower_quality"] = rule in (1, 2, 3) or (by_size and rule in (4, 5) and _smaller(s, top))
    return out


def _smaller(score_: Score, top: Score) -> bool:
    from .book_versions import SIZE_SAME

    return score_.size < top.size * (1 - SIZE_SAME)


def _year_of(comic: Comic) -> int | None:
    return comic.year


def by_years(members: list[Comic], year=_year_of) -> list[list[Comic]]:
    """1.3: one single issue number in years far apart is two books, never two versions of one (an annual of 1995
    and of 1996, an issue of a relaunch): members split where sorted years differ by more than ``library.EARLY_SLACK`` (a
    cover date may run a year ahead), like the duplicates' "same issue" by year. A member without a year joins the
    only group there is; beside several groups it is a version of none."""
    from .library import EARLY_SLACK

    dated = sorted((m for m in members if year(m)), key=lambda m: year(m))
    groups: list[list[Comic]] = []
    for m in dated:
        if groups and year(m) - year(groups[-1][-1]) <= EARLY_SLACK:
            groups[-1].append(m)
        else:
            groups.append([m])
    undated = [m for m in members if not year(m)]
    if len(groups) <= 1:
        return [(groups[0] if groups else []) + undated]
    return groups


def mark_versions(comics: list[Comic], key=version_key, year=_year_of) -> dict[int, dict]:
    """Groups ``comics`` by ``key`` (None: no version) and, within a key, by years (``by_years``: the Dump passes
    the proposal's year), and marks the best of each group of two or more. A lower-quality version also gets
    ``better_id``, the best one's id (the Dump lists the better file right above the worse one, also when their
    names differ, so the two can be compared). An e-book's versions are one book whatever their years."""
    groups: dict[tuple, list[Comic]] = {}
    for c in comics:
        k = key(c)
        if k is not None:
            groups.setdefault(k, []).append(c)
    out: dict[int, dict] = {}
    for k, keyed in groups.items():
        book = bool(k) and k[0] == "book"
        # collected editions keep one group: their year is the printing's (a reprint of a TPB is the same book)
        volumes = len(k) > 1 and k[1] in VOLUME_FORMATS
        for members in ([keyed] if book or volumes else by_years(keyed, year)):
            if len(members) < 2:
                continue
            marks = best_of(members, by_size=book)
            best = next((cid for cid, m in marks.items() if m["best"]), None)
            for m in marks.values():
                if m["lower_quality"] and best is not None:
                    m["better_id"] = best
            out.update(marks)
    return out
