"""Orders of the browse lists: the library's Covers layout (``GET /comics``), the series grid (``GET /series``) and the
search results on Home, which ask the same two endpoints.

Every order here is built from database columns only (no file is read) and ends with the row id, so paging with
``offset`` over items that tie (the same year, no number) never repeats or skips a card.

- ``relevance``: the search's own order, the best match first (``services/search_index.py``; the caller sorts by it).
  Without a search text it is the series-and-number order.
- ``year_asc`` / ``year_desc``: by the year the series (the run) began; the items of one run stay together in their
  number order (``series_id`` keeps two runs of the same name and year apart). An item outside any series uses its
  own year.
- ``release_asc`` / ``release_desc``: by the item's own year and month (a TPB-only view lists the TPBs in the order
  they came out), then series and number.

Items without a year go to the end in both directions. Names stand in the reader's alphabet (``rl_sort``,
``services/sort_names.py``), with or without a leading "The", "A" or "An" as the ``sort_ignore_articles`` setting says.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import Comic, Series
from .sort_names import sort_key

COMIC_SORTS = ("relevance", "series", "year_desc", "year_asc", "release_desc", "release_asc", "added_desc",
               "added_asc", "read_desc", "title", "pages_desc")
SERIES_SORTS = ("relevance", "name", "year_desc", "year_asc", "release_desc", "release_asc", "added_desc",
                "read_desc")


def ignores_articles(db: Session) -> bool:
    """Whether "The Boys" stands under B (Admin -> Technical settings)."""
    from ..settings_store import get_setting

    return bool(get_setting(db, "sort_ignore_articles"))


def by_name(column, ignore_articles: bool):
    """ORDER BY term: a name in the reader's alphabet."""
    return func.rl_sort(column, int(ignore_articles))


def series_start():
    """The year the comic's series began (a comic outside any series, e.g. in the Dump: its own year)."""
    return func.coalesce(select(Series.year).where(Series.id == Comic.series_id).scalar_subquery(), Comic.year)


_FORMAT_RANK = case((Comic.format.in_(("tpb", "manga")), 1), (Comic.format == "omnibus", 2),
                    (Comic.format == "story_arc", 3), else_=0)


def _in_run(ignore_articles: bool):
    """Inside one run: the run's name, the run itself, then the number order (an issue before the TPB and the
    omnibus of the same number, as on the series page)."""
    return [by_name(Comic.series_name, ignore_articles), Comic.series_id, Comic.number_value.asc().nulls_last(),
            _FORMAT_RANK, Comic.year.asc().nulls_last()]


def comic_order(sort: str, ignore_articles: bool = False) -> list:
    """ORDER BY terms for ``GET /comics`` (``read_desc``, ``pages_desc`` and the ``relevance`` of a search are built by
    the endpoint)."""
    in_run = _in_run(ignore_articles)
    if sort == "year_desc":
        return [series_start().desc().nulls_last(), *in_run, Comic.id]
    if sort == "year_asc":
        return [series_start().asc().nulls_last(), *in_run, Comic.id]
    if sort == "release_asc":
        return [Comic.year.asc().nulls_last(), Comic.month.asc().nulls_last(), *in_run, Comic.id]
    if sort == "release_desc":
        return [Comic.year.desc().nulls_last(), Comic.month.desc().nulls_last(), *in_run, Comic.id]
    if sort == "added_desc":
        return [Comic.added_at.desc(), Comic.id.desc()]
    if sort == "added_asc":
        return [Comic.added_at.asc(), Comic.id]
    if sort == "title":
        return [by_name(func.coalesce(Comic.title, Comic.series_name), ignore_articles), Comic.number_value, Comic.id]
    # "series" and anything unknown: series name, then run by run in the order they began (two runs of one name are never
    # mixed: #1 of 2010, #1 of 2019, #2 of 2010), then number and year; comics of no series (the Dump) by number
    began = select(Series.year).where(Series.id == Comic.series_id).scalar_subquery()
    return [by_name(Comic.series_name, ignore_articles), began.asc().nulls_last(), Comic.series_id,
            Comic.number_value, Comic.year, Comic.id]


def sort_series(items: list[dict], sort: str, found: Sequence[int] | None = None,
                ignore_articles: bool = False) -> list[dict]:
    """Sort the series cards of ``GET /series`` in place and return them. ``found``: the ids a search found, the best
    match first. A series list has no release year of its own: "release" sorts by the run's start, as the year sorts
    do."""
    def name(s):
        return sort_key(s["name"], ignore_articles)

    def start(s, newest: bool):
        y = s.get("year")
        return (y is None, -(y or 0) if newest else (y or 0))

    if sort == "relevance" and found is not None:
        place = {series_id: i for i, series_id in enumerate(found)}
        items.sort(key=lambda s: place[s["id"]])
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
