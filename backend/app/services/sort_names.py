"""The place of a name in an alphabetical list ("rl_sort" in SQL).

The database orders text by character codes: "Łódź" stands after "Zebra", a name in quotes before everything and
"Tom 10" before "Tom 2". ``sort_key`` makes a text that compares the way a reader looks a name up:

- capitals and accents do not matter, the letters of the Polish alphabet stand after their base letter ("Lord",
  "Łowca", "Moon"), every other accented letter with its base letter ("Émile" among E);
- punctuation is skipped ("«Dune»", "#Zero", "...and more" by their first letter or digit);
- a number compares by its value, before the letters;
- a leading "The", "A" or "An" is skipped when the ``sort_ignore_articles`` setting says so.

A name without any letter or digit ("???") comes first, by itself."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# after every word that goes on with the base letter: "~" is above all Latin letters, "}" just below it
_POLISH = str.maketrans({"ą": "a~", "ć": "c~", "ę": "e~", "ł": "l~", "ń": "n~", "ó": "o~", "ś": "s~", "ź": "z}", "ż": "z~"})
_LETTERS = str.maketrans({"ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i", "þ": "th"})
_APOSTROPHE = re.compile(r"['’`´]")
_GAP = re.compile(r"[^\w~}]+|_+")
_NUMBER = re.compile(r"\d+")
_ARTICLE = re.compile(r"^(?:the|an?) (?=.)")


def _number(match: re.Match) -> str:
    digits = match.group().lstrip("0") or "0"
    return f"0{len(digits):04d}{digits}"


@lru_cache(maxsize=65536)
def sort_key(name: str | None, ignore_articles: bool = False) -> str:
    text = unicodedata.normalize("NFC", name or "").casefold()
    folded = unicodedata.normalize("NFKD", text.replace("~", " ").replace("}", " ").translate(_POLISH).translate(_LETTERS))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    folded = _GAP.sub(" ", _APOSTROPHE.sub("", folded)).strip()
    if not folded:
        return " " + text.strip()
    if ignore_articles:
        folded = _ARTICLE.sub("", folded)
    return _NUMBER.sub(_number, folded)


def sql_sort_key(name: str | None, ignore_articles: int) -> str:
    """``rl_sort(name, ignore_articles)`` in SQLite."""
    return sort_key(name, bool(ignore_articles))
