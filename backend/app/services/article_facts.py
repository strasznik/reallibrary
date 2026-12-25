"""Who wrote a page and when, read from what the page shows: for pages whose metadata (JSON-LD, meta tags) do not say.

``author`` takes the element a page marks as its author's name (``itemprop``, ``rel="author"``, a byline); a byline
that is a sentence is no name. ``published`` takes the date a page marks as its own, then one that stands above the
text: a date inside a paragraph belongs to the story, one in a news ticker, a comment or a list of other articles to
something else. ``written_date`` reads dates as people write them ("12 marca 2026", "March 4, 2026", "2022/07/01")."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from datetime import datetime
from itertools import islice

from .highlight_parsers import MONTHS

LONGEST_DATE = 80  # characters around a written date
MOST = 50  # elements of one kind that are looked at
LONG = 200  # characters of a paragraph where the text of a page has begun
_MONTHS = MONTHS | {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10,
                    "nov": 11, "dec": 12}
_YEAR = r"((?:19|20)\d\d)"
_YEAR_FIRST = re.compile(rf"\b{_YEAR}([/.-])(\d{{1,2}})\2(\d{{1,2}})\b")
_DOTTED = re.compile(rf"\b(\d{{1,2}})\.\s?(\d{{1,2}})\.\s?{_YEAR}\b")  # "4.03.2026"; "03/04/2026" is told apart by nobody
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th|\.)?\s+(?:de\s+)?([^\W\d_]{{3,12}})\.?,?\s+(?:de\s+)?{_YEAR}\b")
_MONTH_DAY = re.compile(rf"\b([^\W\d_]{{3,12}})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+{_YEAR}\b")

# "Von", "Par", "Di" and "Por" are names as well ("Di Liu"): with a capital they go only before two words of a name
_BY = re.compile(r"^(?:(?:written|posted|words|text|story)\s+)?(?:(?:by|autor(?:ka|zy)?|tekst|author)\b|(?-i:von|par|di|por)\b"
                 r"|(?:von|par|di|por)(?=\s*:|\s+[^\W\d_][^\s,]*\s+[^\W\d_]))\s*:?\s*", re.I)
_AFTER_NAME = re.compile(r"\s+[|·•–—]\s+|,?\s+\d|\s*[|·•]\s*$")
_ELSEWHERE = re.compile(r"comment|related|sidebar|ticker|widget", re.I)
_OWN_DATE = {"published", "date-published", "publish-date", "published-date", "entry-date", "post-date", "posted-on",
             "article-date", "article__date", "date", "data", "data-publikacji"}
_AUTHOR_PATHS = (".//*[@itemprop='author']//*[@itemprop='name']", ".//*[@itemprop='author'][not(*)]",
                 ".//a[contains(concat(' ', normalize-space(@rel), ' '), ' author ')]")
_AUTHOR_CLASSES = ("author-name", "author__name", "post-author", "entry-author", "article-author", "article__author",
                   "autor", "byline")


def written_date(text: str) -> datetime | None:
    """The date in a short text, None without one."""
    text = " ".join(text.split())
    if len(text) > LONGEST_DATE:
        return None
    if m := _YEAR_FIRST.search(text):
        year, month, day = m[1], int(m[3]), m[4]
    elif m := _DOTTED.search(text):
        year, month, day = m[3], int(m[2]), m[1]
    elif (m := _DAY_MONTH.search(text)) and m[2].lower() in _MONTHS:
        year, month, day = m[3], _MONTHS[m[2].lower()], m[1]
    elif (m := _MONTH_DAY.search(text)) and m[1].lower() in _MONTHS:
        year, month, day = m[3], _MONTHS[m[1].lower()], m[2]
    else:
        return None
    try:
        return datetime(int(year), month, int(day))
    except ValueError:
        return None


def _of_the_page(doc) -> list:
    """The parts that hold the page's own title: its article or main part; the whole page without one."""
    return doc.xpath("//article[.//h1]|//main[.//h1]")[:1] or [doc]


def _elsewhere(el) -> bool:
    return any(up.tag == "aside" or _ELSEWHERE.search(f"{up.get('class') or ''} {up.get('id') or ''}")
               for up in (el, *el.iterancestors()) if up.tag not in ("body", "html"))


def _classes(el) -> set[str]:
    return set((el.get("class") or "").lower().split())


def _name(el) -> str | None:
    """The person's name in an element: without "By", a date or the reading time after it. None for a sentence."""
    own = copy.deepcopy(el)
    own.tail = None
    for x in own.xpath(".//time|.//button|.//svg|.//img"):
        x.drop_tree()
    name = _BY.sub("", " ".join(own.text_content().split()))
    name = _AFTER_NAME.split(name)[0].strip(" ,·|")
    words = name.split()
    if not 3 <= len(name) <= 60 or len(words) > 6 or not any(w[0].isupper() for w in words):
        return None
    return name


def author(doc) -> str | None:
    """The names (four at most) the page itself marks as its author's."""
    page = _of_the_page(doc)[0]
    for root in dict.fromkeys((page, doc)):
        for path in _AUTHOR_PATHS:
            if names := _names(root.xpath(path)):
                return names
        by_class: dict[str, list] = {}
        for el in root.xpath(".//*[@class]"):
            for name in _classes(el).intersection(_AUTHOR_CLASSES):
                by_class.setdefault(name, []).append(el)
        for name in _AUTHOR_CLASSES:
            if names := _names(by_class.get(name, ())):
                return names
    return None


def _names(elements) -> str | None:
    names = [n for el in elements[:MOST] if not _elsewhere(el) and (n := _name(el))]
    return ", ".join(list(dict.fromkeys(names))[:4]) or None


def published(doc, parse: Callable[[str], datetime | None]) -> datetime | None:
    """The date the page shows as its own (``parse`` reads a machine's or a written date)."""
    def value(el) -> datetime | None:
        return parse(el.get("datetime") or el.get("content") or el.text_content())

    for el in doc.xpath("//*[@itemprop='datePublished']"):
        if (when := value(el)) is not None:
            return when
    page = _of_the_page(doc)[0]
    times = [el for el in islice(page.iter("time"), MOST) if not _elsewhere(el)]
    marked = [el for el in times if el.get("pubdate") is not None or _classes(el) & _OWN_DATE]
    above = []
    for el in page.iter("time", "p", "span", "div", "li", "small"):
        if el.tag == "p" and len(" ".join(el.text_content().split())) >= LONG:
            break  # the text begins
        if len(above) < MOST and (el.tag == "time" or _classes(el) & _OWN_DATE) and not _elsewhere(el):
            above.append(el)
    below = [el for el in times if not el.xpath("ancestor::p")]
    for el in (*marked, *above, *below):
        if (when := value(el)) is not None:
            return when
    return None
