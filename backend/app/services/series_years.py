"""1.3: a series shows the years it ran: "1995–2001", or "2019–ongoing" (series cards and the series page).

The start year is the series' own (``Series.year``: the run's first volume, ComicVine's start year, the user's or a
rule's lock; never changed here). The end is the year of the latest item the library holds of it (database only:
ComicVine's volume data holds no end year, and no new request is made for one). A run whose latest item came out this
year or last year is shown as ongoing. Comic and manga libraries only (a book cycle and a magazine show no span).
"""

from __future__ import annotations

from datetime import date

ONGOING_YEARS = 1  # the latest item at most this many years ago: still running


def span(start: int | None, years, kind: str | None, this_year: int | None = None) -> dict:
    """{"end_year": int | None, "ongoing": bool} for a series starting in ``start`` whose items carry ``years``."""
    if kind not in ("comic", "manga"):
        return {"end_year": None, "ongoing": False}
    known = [y for y in years if isinstance(y, int) and y >= 1800]
    if not known:
        return {"end_year": None, "ongoing": False}
    last = max(known)
    this_year = this_year or date.today().year
    if last >= this_year - ONGOING_YEARS:
        return {"end_year": None, "ongoing": True}
    if start and last <= start:
        return {"end_year": None, "ongoing": False}
    return {"end_year": last, "ongoing": False}
