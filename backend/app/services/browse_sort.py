"""Orders of the browse lists: the library's Covers layout (``GET /comics``), the series grid (``GET /series``) and the
search results on Home, which ask the same two endpoints.

Every order here is built from database columns only (no file is read) and ends with the row id, so paging with
``offset`` over items that tie (the same year, no number) never repeats or skips a card.

- ``relevance``: what was typed matches the series name exactly, then a series name that starts with it, then a
  title that starts with it, then the rest; inside each step the oldest run first. Without a search text it is the
  series-and-number order.
- ``year_asc`` / ``year_desc``: by the year the series (the run) began; the items of one run stay together in their
  number order (``series_id`` keeps two runs of the same name and year apart). An item outside any series uses its
  own year.
- ``release_asc`` / ``release_desc``: by the item's own year and month (a TPB-only view lists the TPBs in the order
  they came out), then series and number.

Items without a year go to the end in both directions.
"""

from __future__ import annotations

from sqlalchemy import case, func, select

from ..models import Comic, Series

COMIC_SORTS = ("relevance", "series", "year_desc", "year_asc", "release_desc", "release_asc", "added_desc",
               "added_asc", "read_desc", "title", "pages_desc")
SERIES_SORTS = ("relevance", "name", "year_desc", "year_asc", "release_desc", "release_asc", "added_desc",
                "read_desc")


def series_start():
    """The year the comic's series began (a comic outside any series, e.g. in the Dump: its own year)."""
    return func.coalesce(select(Series.year).where(Series.id == Comic.series_id).scalar_subquery(), Comic.year)


_FORMAT_RANK = case((Comic.format.in_(("tpb", "manga")), 1), (Comic.format == "omnibus", 2),
                    (Comic.format == "story_arc", 3), else_=0)


def _in_run():
    """Inside one run: the run's name, the run itself, then the number order (an issue before the TPB and the
    omnibus of the same number, as on the series page)."""
    return [func.lower(Comic.series_name), Comic.series_id, Comic.number_value.asc().nulls_last(), _FORMAT_RANK,
            Comic.year.asc().nulls_last()]


def _relevance(q: str):
    text = " ".join(q.split()).lower()
    name, title = func.lower(Comic.series_name), func.lower(func.coalesce(Comic.title, ""))
    return case(
        (name == text, 0),
        (name.startswith(text, autoescape=True), 1),
        (title.startswith(text, autoescape=True), 2),
        else_=3,
    )


def comic_order(sort: str, q: str | None = None) -> list:
    """ORDER BY terms for ``GET /comics`` (``read_desc`` and ``pages_desc`` are built by the endpoint)."""
    if sort == "relevance" and q and q.strip():
        return [_relevance(q), series_start().asc().nulls_last(), *_in_run(), Comic.id]
    if sort == "year_desc":
        return [series_start().desc().nulls_last(), *_in_run(), Comic.id]
    if sort == "year_asc":
        return [series_start().asc().nulls_last(), *_in_run(), Comic.id]
    if sort == "release_asc":
        return [Comic.year.asc().nulls_last(), Comic.month.asc().nulls_last(), *_in_run(), Comic.id]
    if sort == "release_desc":
        return [Comic.year.desc().nulls_last(), Comic.month.desc().nulls_last(), *_in_run(), Comic.id]
    if sort == "added_desc":
        return [Comic.added_at.desc(), Comic.id.desc()]
    if sort == "added_asc":
        return [Comic.added_at.asc(), Comic.id]
    if sort == "title":
        return [func.lower(func.coalesce(Comic.title, Comic.series_name)), Comic.number_value, Comic.id]
    # "series" and anything unknown: series name, number, year
    return [func.lower(Comic.series_name), Comic.number_value, Comic.year, Comic.id]


def _rank(name: str, text: str) -> int:
    name = name.lower()
    if name == text:
        return 0
    if name.startswith(text):
        return 1
    return 2


def sort_series(items: list[dict], sort: str, q: str | None = None) -> list[dict]:
    """Sort the series cards of ``GET /series`` in place and return them. A series list has no release year of its
    own: "release" sorts by the run's start, as the year sorts do."""
    def name(s):
        return (s["name"] or "").lower()

    def start(s, newest: bool):
        y = s.get("year")
        return (y is None, -(y or 0) if newest else (y or 0))

    text = " ".join((q or "").split()).lower()
    if sort == "relevance" and text:
        items.sort(key=lambda s: (_rank(s["name"] or "", text), *start(s, False), name(s), s["id"]))
    elif sort in ("year_desc", "release_desc"):
        items.sort(key=lambda s: (*start(s, True), name(s), s["id"]))
    elif sort in ("year_asc", "release_asc"):
        items.sort(key=lambda s: (*start(s, False), name(s), s["id"]))
    elif sort == "added_desc":
        items.sort(key=lambda s: s["last_added"] or "", reverse=True)
    elif sort == "read_desc":
        items.sort(key=lambda s: s["last_read"] or "", reverse=True)
    else:
        items.sort(key=lambda s: (name(s), s["id"]))
    return items
