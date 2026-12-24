"""Word forms for the search: "Wyprawy różane" finds the book "Wyprawa różana" and the series "Kroniki wypraw różanych".

Inflected languages (Polish above all) change the ending of a word with its case and number, so a title typed in
another form is missed by the letters alone. Two words are forms of one word when both are the same after folding
(case, diacritics) or when they share a beginning of at least ``MIN_STEM`` letters and each differs from it by at most
``MAX_ENDING`` letters (an ending: "wyprawy"/"wyprawa"). The beginning is most of the word (two thirds of the longer
one), or what follows it is a grammatical ending (``app/data/word_endings.json``: "różane"/"różanych"), so "Deathlok"
is no form of "death". Where the search uses it: ``services/search_index.py``."""

from __future__ import annotations

import unicodedata
from functools import lru_cache

MIN_STEM = 4
MAX_ENDING = 3
_EXTRA = str.maketrans({"ł": "l", "Ł": "l", "ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "đ": "d"})


def fold(text: str) -> str:
    """Lower case without diacritics ("Różana Łąka" -> "rozana laka")."""
    if text.isascii():
        return text.casefold()
    text = text.translate(_EXTRA)
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()


@lru_cache(maxsize=1)
def _endings() -> frozenset[str]:
    from .data_lists import merged

    return frozenset(merged("word_endings"))


def word_match(a: str, b: str) -> bool:
    """Two folded words are forms of one word: equal, or a common beginning of MIN_STEM+ letters and short endings."""
    if a == b:
        return True
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    if n < MIN_STEM or len(a) - n > MAX_ENDING or len(b) - n > MAX_ENDING:
        return False
    return 3 * n >= 2 * max(len(a), len(b)) or all(len(end) < MAX_ENDING or end in _endings() for end in (a[n:], b[n:]))
