"""Fan-made collections: single issues somebody bound into one file and named like a book ("Example Hero Omnibus v01
(Fan-Made).cbz"). They go where an official collection would go, into the run they reprint, but they are no printed
book, so what is true of one does not hold for them:

* the year in their name is not a printing's: it says nothing about the run (``run_match``: the record has no year);
* no ISBN of theirs exists: one found on a page belongs to a book the pages came from (``isbn.apply``);
* ComicVine lists no such book: it is not asked on its own (the user can still pick a match);
* a volume number shared with an official book is no copy of it and no sign of two mixed runs (``duplicates``,
  ``series_match``, ``mixed_runs``);
* their pages keep the names of the issues they came from: the best list of what they hold (``page_contents``).

Known by the word in the file's name, its name on arrival or its title; nothing is stored."""

import re
from functools import lru_cache

from ..models import COLLECTED_FORMATS

_NAMED = re.compile(r"(?<![a-z])(?:fan[\s._-]*made|(?:fan|unofficial)[\s._-]+(?:edit(?:ion)?|omnibus|tpb|collections?|"
                    r"compilation))(?![a-z])", re.IGNORECASE)


@lru_cache(maxsize=65536)
def named(text: str | None) -> bool:
    return bool(text) and _NAMED.search(text) is not None


def fan_made(comic, fmt: str | None = None) -> bool:
    """``comic``: a ``Comic`` or any row with its names; ``fmt``: the format it is about to get (a Dump file)."""
    return (fmt or comic.format) in COLLECTED_FORMATS and any(
        named(getattr(comic, field, None)) for field in ("original_name", "file_name", "title", "edition_line"))
