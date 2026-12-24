"""The library page's filters by tag and language, one rule for every layout: the covers (``GET /comics``), the series and
titles (``GET /series``, ``GET /titles``) and "Mark as read" of ticked series, which marks what the cards count."""

from __future__ import annotations

from sqlalchemy import Select, func, or_, select

from ..models import Comic, Series, Tag, comic_tags
from .filename_parser import series_key


def narrowed(query: Select, tag: str | None = None, language: str | None = None, tag_kind: str | None = None) -> Select:
    """``query`` over ``Comic`` with only the items of ``tag`` and ``language`` ("unknown": without one). ``tag_kind``:
    only tags of that kind ("tag": the user's tags and universes; without it characters, teams, ... count too)."""
    if tag and tag.strip():
        # tagged comics + the series of the same name ("Deadpool" tag also shows "Deadpool" #1)
        tagged = select(comic_tags.c.comic_id).join(Tag).where(func.lower(Tag.name) == tag.strip().lower())
        if tag_kind:
            tagged = tagged.where(Tag.kind == tag_kind)
        k = series_key(tag)
        same_series = select(Series.id).where(or_(Series.key == k, Series.key.like(k + "@%")))  # every run
        query = query.where(or_(Comic.id.in_(tagged), Comic.series_id.in_(same_series)))
    if language:
        query = query.where(Comic.language.is_(None) if language == "unknown" else Comic.language == language)
    return query
