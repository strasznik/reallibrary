"""Which way the pages of a file turn: what the file itself says (``Comic.file_direction``) against the default of its
library (a manga library: right to left; ``library.default_direction``).

Strongest first: the direction the user set (locked, never touched here); ComicInfo ``<Manga>`` ("YesAndRightToLeft",
or "No": printed the western way); a webtoon, which scrolls down and whose strips follow each other left to right: the
word in the file name or the ComicInfo, or pages that really are strips (``is_strip``) by the sampled page size
(``Comic.page_width`` / ``page_height``: read by the scan of a manga library or by the ``page_sizes`` job).
"""

import re

from ..models import Comic

STRIP = 3.0  # a page more than this many times as tall as wide is a strip of a webtoon, never a printed page
_WEBTOON = re.compile(r"(?<![a-z])web[\s-]?toons?(?![a-z])", re.I)


def is_strip(width: int | None, height: int | None) -> bool:
    """The median inside page: so most of the file's pages are that tall, not one fold-out."""
    return bool(width and height and height > STRIP * width)


def _says_webtoon(info, stem: str, series: str | None) -> bool:
    """"Tower Climber 014 [Webtoon]", or a ComicInfo with that genre, tag, format or publisher. The word in the
    series' own name says nothing about the pages ("My Webtoon Diary" can be a printed manga)."""
    if _WEBTOON.search(stem) and not _WEBTOON.search(series or ""):
        return True
    if info is None:
        return False
    said = [info.format, info.publisher, *info.tags.get("genre", []), *info.tags.get("tag", [])]
    return any(_WEBTOON.search(text) for text in said if text)


def of_file(info, stem: str, series: str | None, width: int | None, height: int | None) -> str | None:
    """"rtl" / "ltr" as the file says it, or None. ``info``: the parsed ComicInfo.xml or None; ``series``: the series
    name read from the file name; ``width`` / ``height``: the sampled page size when it is known."""
    if info is not None and info.rtl:
        return "rtl"
    if info is not None and info.manga is False:
        return "ltr"
    return "ltr" if _says_webtoon(info, stem, series) or is_strip(width, height) else None


def after_page_size(comic: Comic) -> None:
    """The page size came in after the scan (the ``page_sizes`` job): a manga of strips reads left to right."""
    from .library import locked_fields

    if comic.file_direction is None and is_strip(comic.page_width, comic.page_height):
        comic.file_direction = "ltr"
        if "reading_direction" not in locked_fields(comic):
            comic.reading_direction = "ltr"
