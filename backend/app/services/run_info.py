"""1.3: the 0.66 rule below is replaced: the collected editions of a run belong in the same series as the run's
issues, so a run the AI found starts in the AI's year whatever its formats (``start_and_info``). Before 1.3:
(so that TPBs Vol 1-8 of 2008-2010 that an AI split puts into a run "starting 1995" start in the year of
their first TPB, 2008). A run made only of collected editions (TPB, omnibus, story arc, manga volume) starts in
the year of its first edition: the earliest of its files' own years, never the year the AI gives for the original
issue series. Such a run is a series of its own, apart from the issues. A run that holds single issues keeps the
issue run's start. The run's information still says when the issues came out (the AI's start
year), the AI's name of the run and what it collects are kept as information (``Series.run_info_json``,
``OrganizeItem.run_info_json``), shown on the Dump frame and the series page; never used as a start year.

Used by the frame AI split (``ai_frames.split_changes``) and the series page's split (``run_split.apply_groups``)."""

from __future__ import annotations

import json

from ..models import VOLUME_FORMATS

SOURCE_AI_SPLIT = "ai_split"


def editions_only(formats) -> bool:
    """Every file of the run is a collected edition (and there is at least one)."""
    formats = list(formats)
    return bool(formats) and all(f in VOLUME_FORMATS for f in formats)


def start_and_info(ai_start: int | None, formats, years, *, name: str | None = None, collects: str | None = None,
                   joined: bool = False) -> tuple[int | None, dict | None]:
    """(start year, information) of a run the AI found. 1.3: the AI's start year for every run, collected editions
    only included: they belong with the issues of the run they reprint (``organizer.own_series`` joins the series
    of single issues of that start year). The earliest edition year is used only when the AI gives no start."""
    if joined or not editions_only(formats) or ai_start:
        return ai_start, None
    known = [y for y in years if isinstance(y, int) and y > 0]
    if not known:
        return ai_start, None
    first = min(known)
    if not ai_start or ai_start >= first:
        return first, None
    info = {"issues_from": ai_start, "name": name or None, "collects": collects or None, "source": SOURCE_AI_SPLIT}
    return first, {k: v for k, v in info.items() if v is not None}


def dumps(info: dict | None) -> str | None:
    return json.dumps(info, ensure_ascii=False, sort_keys=True) if info else None


def loads(text: str | None) -> dict | None:
    """The stored information, or None (also for an unreadable value)."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) and value.get("issues_from") else None
