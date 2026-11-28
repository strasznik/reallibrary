"""0.76 ("set this cover as the series cover"): a series cover chosen by hand.

A series shows the cover of its first item in series order (``common.series_order``) unless the user picked another
item: ``Series.cover_comic_id``. The chosen item's CURRENT cover is used (``common.cover_url``: page 1, or the page
the user set as that comic's cover), so its address carries that comic's own ``?v=`` and changes with the choice.

The choice is only a pointer. It counts while the item is a listed item of this series (``chosen``): a comic that
was trashed, went missing, was moved to another series or became another book's format falls back to the automatic
cover by itself, without anyone clearing the column; a deleted comic clears it in the database (``ON DELETE SET
NULL``: ids come back). Database only, no file is read or written.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar

from ..models import FMT_ATTACHMENT, KIND_ARTBOOK, KIND_BOOK, KIND_COMIC, KIND_MANGA, Comic, Series

# the library kinds whose items (rows of ``comics``) are grouped into series; audiobooks and videos have their own
# tables and covers
KINDS = frozenset({KIND_COMIC, KIND_MANGA, KIND_BOOK, KIND_ARTBOOK})

T = TypeVar("T")


def chosen(series: Series | None, comics: Iterable[T]) -> T | None:
    """The chosen item among ``comics`` (the series' listed items as the caller loaded them), or None: nothing
    chosen, or the chosen comic is not one of them any more (trashed, missing, moved, a book's other format)."""
    wanted = series.cover_comic_id if series is not None else None
    if not wanted:
        return None
    return next((c for c in comics if c.id == wanted), None)


def cover_item(series: Series | None, ordered: list[T]) -> T | None:
    """The item whose cover is the series cover: the chosen one, else the first in series order."""
    return chosen(series, ordered) or (ordered[0] if ordered else None)


def refusal(series: Series, comic: Comic) -> str | None:
    """Why ``comic`` cannot be this series' cover (None: it can): the rules of a listed item of the series."""
    if comic.series_id != series.id:
        return "The comic is not in this series"
    if comic.missing or comic.trashed:
        return "The comic is not in the library"
    if comic.book_id is not None or comic.format == FMT_ATTACHMENT:
        return "Another format or an attachment of a book: choose the book itself"
    library = series.library
    if library is None or library.is_dump or not library.enabled or library.kind not in KINDS:
        return "This library has no series covers"
    return None


def state(series: Series | None, comic: Comic, items: int | None = None) -> dict | None:
    """The comic page's part: may this item become its series' cover, and is it the chosen cover now. ``items``
    (0.77): how many listed items the series has (the page hides the action in a series of one)."""
    if series is None or refusal(series, comic) is not None:
        return None
    out = {"series_id": series.id, "chosen": series.cover_comic_id == comic.id}
    if items is not None:
        out["items"] = items
    return out
