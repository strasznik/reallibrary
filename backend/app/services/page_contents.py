"""The issues a collection holds, read from the names of its pages: "Example Hero 012-003.jpg" is a page of #12.

A collection made of single issues (a fan-made one, or a scan bound together from them) keeps those names or folders.
No page is opened. A printed book's pages are only counted, so nothing is found there."""

import re
from collections import Counter, OrderedDict

from .collected_text import IssueRange
from .filename_parser import number_value, series_key

_IMAGE = re.compile(r"\.(?:jpe?g|png|webp|gif|bmp|avif|jxl)$", re.IGNORECASE)
_PAGE = r"[\s_\-–.]*(?:p(?:age|g)?\.?\s*)?\d{1,4}[a-z]?"
_ONE_PAGE = re.compile(_PAGE + r"$|\s*\(\d+\)$", re.IGNORECASE)
_SPREAD = re.compile(_PAGE + r"[\s_\-–]+\d{1,4}[a-z]?$", re.IGNORECASE)  # "012-013": a double page
_ORDER = re.compile(r"^\d{1,3}(?:[,.]\d)?\s*[-_. ]*\s*(?=[A-Za-z])")  # "03 - Example Hero 012": the file's place
_VOLUME = re.compile(r"^.*?[A-Za-z)].*?[\s_\-]*\bv(?:ol(?:ume)?)?\.?[\s_\-]*\d{1,2}(?!\d)(?!\s*#?\s*\d)", re.IGNORECASE)
_ISSUE = re.compile(r"^(?P<title>[A-Za-z][A-Za-z\d'’&!.,:+\- ]*?)[\s_]*(?:\bv\d\b)?[\s_]*"
                    r"(?:[\[(](?:19|20)\d\d[^\])]*[\])])?[\s_]*#?\s*(?<!\d)(?P<number>\d{1,3}(?:\.\d+)?)(?!\d)")
# "Example Omnibus - c012-005.jpg", "Part 3 (07).jpg": a chapter of the book, not an issue of a title.
_PART = re.compile(r"(?:^|[\s\-–.])(?:c|ch|chap(?:ter)?s?|cap|pt|parts?|book|section|p|pg|pages?|rozdzia[łl]|cz)\.?$", re.IGNORECASE)
_LATER = re.compile(r"\bv(?:ol(?:ume)?)?[.\s]*0*(\d{1,2})(?!\d)", re.IGNORECASE)  # the book's own volume number
FEWEST = 40  # pages of a collection
PAGES = range(12, 91)  # one issue has
COVERED = 0.6  # of the pages that must belong to an issue


def _unit(stem: str, own: str) -> tuple[str, str, str] | None:
    """(title key, title, issue number) of a page's name without its page number. ``own``: the key of the book's name."""
    s = stem.replace("_", " ")
    if " " not in s.strip() and s.count("-") >= 3:
        s = s.replace("-", " ")
    s = _ORDER.sub("", s.strip())
    if _VOLUME.match(s) or (m := _ISSUE.match(s)) is None:
        return None
    title = m["title"].strip(" -.,")
    key = series_key(title)
    if _PART.search(title) or (len(key) < 4 and not own.startswith(key)):  # "GW05": the maker's own order
        return None
    return key, title, f"{number_value(m['number']):g}"


def _readings(names: list[str]):
    """The names without their page number, read in the ways such files are made."""
    paths = [_IMAGE.sub("", n).split("/") for n in names]
    yield [_ONE_PAGE.sub("", p[-1]) for p in paths]
    yield [_SPREAD.sub("", p[-1]) for p in paths]
    for depth in (2, 3):
        yield [p[-depth] if len(p) >= depth else "" for p in paths]


def from_names(names: list[str], own: str = "") -> list[IssueRange]:
    """The ranges in the order of the pages; none when the names do not tell at least two issues. ``own``: the names of
    the book."""
    later = any(int(n) > 1 for n in _LATER.findall(own))
    own = series_key(own)
    names = [n for n in names if _IMAGE.search(n)]
    if len(names) < FEWEST:
        return []
    best: tuple[int, OrderedDict] = (0, OrderedDict())
    for stems in _readings(names):
        issues: OrderedDict[tuple[str, str], Counter] = OrderedDict()
        for stem in stems:
            if stem and (unit := _unit(stem, own)) is not None:
                issues.setdefault((unit[0], unit[2]), Counter())[unit[1]] += 1
        issues = OrderedDict((k, c) for k, c in issues.items() if c.total() in PAGES)
        pages = sum(c.total() for c in issues.values())
        if len({number for _key, number in issues}) >= 2 and pages >= COVERED * len(names) and pages > best[0]:
            best = (pages, issues)
    found = _ranges(best[1])
    # The one title of a second volume counted from #1: the maker's order of the issues, not their numbers.
    return [] if later and len(found) == 1 and float(found[0].start) <= 1 else found


def _ranges(issues: OrderedDict) -> list[IssueRange]:
    spelled: dict[str, Counter] = {}
    held: OrderedDict[str, list[float]] = OrderedDict()
    for (key, number), titles in issues.items():
        spelled.setdefault(key, Counter()).update(titles)
        held.setdefault(key, []).append(float(number))
    out = []
    for key, numbers in held.items():
        title, runs = spelled[key].most_common(1)[0][0], []
        if any(n % 1 and round(n % 1, 2) != 0.1 for n in numbers):  # "012.5" between #12 and #13: the maker's order
            numbers = [n for n in numbers if not n % 1]
        for n in sorted(numbers):
            if runs and n - runs[-1][1] == 1:
                runs[-1][1] = n
            else:
                runs.append([n, n])
        out += [IssueRange(title, f"{a:g}", f"{b:g}" if b != a else None) for a, b in runs]
    return out


def sentence(ranges: list[IssueRange]) -> str:
    """What the names say, in words, for the place the comic page shows a list's source."""
    return ", ".join(r.label() for r in ranges)[:600]
